from __future__ import annotations


def _wizard_engine(url: str):
    """A short-lived engine for one setup step.

    No pool (the wizard opens it once and disposes it) and a bounded connect
    timeout for PostgreSQL, so a wrong address or a switched-off Site Server
    fails in seconds with a clear message instead of hanging the wizard.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    kwargs = {"future": True, "poolclass": NullPool}
    if url.lower().startswith(("postgresql", "postgres")):
        kwargs["connect_args"] = {"connect_timeout": 5}
    return create_engine(url, **kwargs)


SITE_IDENTITY_KEYS = {"name", "site_code", "country", "currency"}
SITE_CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9-]{1,31}$")


class _SetupValidationMixin:
    def _test_connection(self) -> bool:
        url = self.server_url.text().strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            url = f"http://{url}"
            self.server_url.setText(url)
        if self.node_radio.isChecked():
            try:
                server_host = urlsplit(url).hostname or ""
                if server_host and self.pg_host.text().strip().lower() in {"", "smartpark-server", "localhost", "127.0.0.1", "::1"}:
                    self.pg_host.setText(server_host)
            except ValueError:
                pass
        try:
            parsed = urlsplit(url)
            server_host = parsed.hostname or ""
            server_port = int(parsed.port or (443 if parsed.scheme == "https" else 80))
            if not server_host:
                raise RuntimeError("Enter a valid Site Server host.")
            with socket.create_connection((server_host, server_port), timeout=3.0):
                pass
            live = httpx.get(f"{url}/health/live", timeout=3.0, trust_env=False)
            live.raise_for_status()
            identity = httpx.get(f"{url}/deployment/info", timeout=3.0, trust_env=False)
            identity.raise_for_status()
            self.server_identity = identity.json()
            accepted_roles = {SITE_SERVER} if self.node_radio.isChecked() else {SITE_SERVER, "EDGE_NODE"}
            if self.server_identity.get("application") not in {PRODUCT_NAME, "SmartPark"} or self.server_identity.get("role") not in accepted_roles:
                raise RuntimeError(f"The endpoint is not a {PRODUCT_NAME} Site Server")
            if self.current.paired_server_id and self.server_identity.get("server_installation_id", self.server_identity.get("installation_id")) != self.current.paired_server_id:
                raise RuntimeError("Server identity changed. Verify the selected Site Server before pairing.")
            if self.current.paired_site_id and self.server_identity.get("site_id", self.server_identity.get("server_id")) != self.current.paired_site_id:
                raise RuntimeError("Site identity changed. Verify the selected Site Server before pairing.")
            if not self._validate_node_credentials():
                self.test_status.setText("Server found, but the Edge Node account is not ready")
                self.test_status.setStyleSheet("color:#a33a2b")
                return False
            status = f"Server found PASS · API PASS · identity VERIFIED · {self.server_identity.get('site_name') or PRODUCT_NAME}"
            if self.node_radio.isChecked():
                # Informational here; the database page runs the full test.
                from app.network_discovery import check_tcp

                try:
                    pg_port = int(self.pg_port.text().strip() or 5432)
                except ValueError:
                    pg_port = 5432
                pg_host = self.pg_host.text().strip() or server_host
                probe = check_tcp(pg_host, pg_port)
                status += f"\nPostgreSQL {pg_host}:{pg_port}: {probe['status']} - {probe['detail']}"
            self.test_status.setText(status)
            self.test_status.setStyleSheet("color:#147a4b")
            return True
        except Exception as exc:
            self.test_status.setText(f"Server unavailable: {exc}")
            self.test_status.setStyleSheet("color:#a33a2b")
            return False

    def _provision_node_account(self, db_config: DatabaseConfig) -> None:
        """Create/update the node identity in the central registry.

        Node credentials are machine credentials, not a restricted human
        User. The plaintext is used only to create an Argon2 hash and to save
        a protected local secret reference for the future node client.
        """
        from sqlalchemy import create_engine, func, select
        from sqlalchemy.orm import Session

        from app.database_config import database_url
        from app.models import Node, Role, Site, User, UserRole
        from app.lane_login import is_lane_login
        from app.services.node_authorization import hash_node_credential, verify_node_credential

        engine = _wizard_engine(database_url(db_config, password=self.pg_password.text() or None))
        try:
            with Session(engine) as db:
                site = db.scalar(select(Site).order_by(Site.id))
                if site is None:
                    raise RuntimeError("The Site Server has no site to pair this node with.")
                identity = str(settings.node_id).strip()
                node = db.scalar(select(Node).where(Node.node_id == identity))
                if is_lane_login(db):
                    # This computer's own login cannot change accounts, and does not have to: it was paired before.
                    if node is None or not verify_node_credential(node.credential_hash, self.node_password.text()):
                        raise RuntimeError("Pairing needs the site's own database login. With this computer's own login, "
                                           "enter the node name and password it was paired with.")
                    return
                if node is None:
                    node = Node(node_id=identity, site_id=site.id, node_type="EDGE_NODE")
                    db.add(node)
                node.name = f"Edge Node ({socket.gethostname()})"
                node.site_id = site.id
                node.status = "ACTIVE"
                node.revoked_at = None
                node.credential_hash = hash_node_credential(self.node_password.text())
                # The machine credential remains in ``nodes``.  The desktop
                # login also needs a scoped RBAC session, so maintain one
                # idempotent Processing Node user with the same credential.
                # Never overwrite a human account that happens to use the
                # requested username.
                role = db.scalar(select(Role).where(Role.name == "Processing Node"))
                if role is None:
                    raise RuntimeError("The Processing Node role is missing from the Site Server database.")
                node_username = self.node_username.text().strip()
                ui_user = db.scalar(select(User).where(func.lower(User.username) == node_username.casefold()))
                if ui_user is not None:
                    existing_roles = {link.role.name for link in ui_user.roles if link.role is not None}
                    if existing_roles and "Processing Node" not in existing_roles:
                        raise RuntimeError(
                            f"Node username '{node_username}' already belongs to a human account. Choose a different node username."
                        )
                    ui_user.password_hash = hash_node_credential(self.node_password.text())
                    ui_user.status = "ACTIVE"
                else:
                    ui_user = User(
                        username=node_username,
                        full_name=f"Processing Node ({socket.gethostname()})",
                        password_hash=hash_node_credential(self.node_password.text()),
                        status="ACTIVE",
                    )
                    db.add(ui_user)
                    db.flush()
                if not any(link.role_id == role.id for link in ui_user.roles):
                    db.add(UserRole(user_id=ui_user.id, role_id=role.id))
                db.commit()
        finally:
            engine.dispose()

    def _test_database(self) -> bool:
        try:
            config = self._database_config()
            if config.is_sqlite and not self.sqlite_warning.isChecked():
                self.db_status.setText("SQLite is for development, demo or evaluation only. Tick the acknowledgement to use it, or choose PostgreSQL.")
                return False
            self.db_result = preflight(
                config,
                initialize=False,
                password=(self.pg_password.text() or None) if not config.is_sqlite else None,
                required_tables=NODE_SCHEMA_TABLES if self.node_radio.isChecked() else (),
            )
            if self.node_radio.isChecked() and self.db_result.get("ok") and not self.db_result.get("migration", {}).get("up_to_date"):
                self.db_result["ok"] = False
                self.db_result["error"] = "The Site Server database schema is not current. Run the upgrade on the Site Server first."
            if not self.db_result.get("ok"):
                log.warning(
                    "Deployment database preflight failed role=%s engine=%s error=%s technical=%s checks=%s",
                    "EDGE_NODE" if self.node_radio.isChecked() else "SITE_SERVER",
                    config.engine,
                    self.db_result.get("error", "unknown database preflight failure"),
                    self.db_result.get("technical", ""),
                    self.db_result.get("checks", []),
                )
            self.db_status.setText(self._format_preflight(self.db_result))
            return bool(self.db_result.get("ok"))
        except Exception as exc:
            log.exception("Deployment database test failed role=%s engine=%s", "EDGE_NODE" if self.node_radio.isChecked() else "SITE_SERVER", getattr(locals().get("config"), "engine", "unknown"))
            self.db_status.setText(f"Database configuration error: {exc}")
            return False

    def _database_role_changed(self):
        node = self.node_radio.isChecked()
        self._show_bundled_database()
        # An Edge Node joins the Site Server's PostgreSQL: installing PostgreSQL
        # here is not its job, so the install text and download links are hidden.
        self.postgres_description.setVisible(not node)
        self.postgres_links.setVisible(not node and not self._bundled_database())
        self.sqlite_radio.setVisible(not node)
        self.sqlite_description.setVisible(not node)
        self.sqlite_warning.setVisible(False if node else self.sqlite_radio.isChecked())
        if node:
            self.sqlite_radio.setChecked(False)
            self.postgres_radio.setChecked(True)
            self.postgres_radio.setEnabled(False)
            self.database_page.setTitle("Shared Site Server database")
            self.database_page.setSubTitle("A Processing / Edge Node joins the Site Server's PostgreSQL database. It cannot use SQLite or create a local site database.")
            self.database_network_hint.setText(
                "Enter the PostgreSQL host used by the Site Server, usually the same LAN address as the Site Server connection. "
                "The Site Server HTTP port and PostgreSQL port are separate: PostgreSQL must listen on the LAN address, allow this node in pg_hba.conf, and allow TCP 5432 through Windows Firewall."
            )
            try:
                parsed = urlsplit(self.server_url.text().strip() if self.server_url.text().strip() else "")
                server_host = parsed.hostname or ""
                if server_host and server_host.lower() not in {"localhost", "127.0.0.1", "::1"} and self.pg_host.text().strip().lower() in {"", "localhost", "127.0.0.1", "::1"}:
                    self.pg_host.setText(server_host)
                    self._auto_database_host = server_host
            except ValueError:
                pass
        else:
            self.postgres_radio.setEnabled(True)
            self.database_page.setTitle("Database")
            self.database_page.setSubTitle(SITE_DATABASE_SUBTITLE)
            self.database_network_hint.setText(
                "PostgreSQL runs on the Site Server. Processing / Edge Nodes need PostgreSQL to listen on the LAN and "
                "Windows Firewall access on TCP 5432; 127.0.0.1 only works on this computer. After setup, open "
                "Start menu > Zirp > \"Allow Edge Nodes to reach the database\" to do all of this in one step."
            )
        self._database_mode_changed(self.sqlite_radio.isChecked())

    def _create_admin(self, db_config: DatabaseConfig) -> bool:
        from sqlalchemy import create_engine, func, select
        from sqlalchemy.orm import Session

        from app.database_config import database_url
        from app.database_config import apply_runtime_database_config
        from app.models import Role, User, UserRole
        from app.security import hash_password

        # Keep the import-time ORM engine aligned with the database selected in
        # the wizard. The service subprocess repeats this before importing the
        # API; this also makes setup diagnostics deterministic when the wizard
        # is launched from a process that has not imported app.db yet.
        if "app.db" not in sys.modules:
            apply_runtime_database_config(db_config)
        engine = _wizard_engine(database_url(db_config, password=self.pg_password.text() or None))
        try:
            with Session(engine) as db:
                if db.scalar(select(User.id)) is not None:
                    return False
                role = db.scalar(select(Role).where(Role.name == "Admin"))
                if role is None:
                    role = Role(name="Admin", permissions_csv="*", system_role=True)
                    db.add(role)
                    db.flush()
                user = User(
                    username=self.admin_username.text().strip(),
                    full_name=self.admin_full_name.text().strip(),
                    password_hash=hash_password(self.admin_password.text()),
                )
                db.add(user)
                db.flush()
                db.add(UserRole(user_id=user.id, role_id=role.id))
                db.commit()
                return True
        finally:
            engine.dispose()

    def _validate_timezone(self) -> bool:
        from app.services.site_policy import validate_timezone

        name = self.site_timezone.currentText().strip()
        try:
            validate_timezone(name)
        except ValueError as exc:
            self.timezone_status.setText(f"Invalid timezone: {exc}")
            return False
        self.timezone_status.setText(f"Tariff day/night times and receipts use {name}.")
        return True

    # Site fields: (policy key, widget value, value the picker started with).
    def _site_choices(self) -> list[tuple[str, str, str]]:
        rows = [
            ("name", self.site_name.text().strip(), getattr(self, "_initial_site_name", "")),
            ("site_code", self.site_code.text().strip().upper(), getattr(self, "_initial_site_code", "")),
            ("country", str(self.site_country.currentData() or ""), getattr(self, "_initial_site_country", "")),
            ("currency", self.site_currency.currentText().strip().upper(), getattr(self, "_initial_site_currency", "")),
            ("language", str(self.site_language.currentData() or ""), getattr(self, "_initial_site_language", "")),
            ("timezone", self.site_timezone.currentText().strip(), self._initial_site_timezone),
            ("plate_validation", str(self.site_plate_country.currentData() or ""), getattr(self, "_initial_plate_country", "")),
        ]
        return rows

    def _stored_site_values(self, db_config: DatabaseConfig) -> dict:
        """The site policy row as stored, or {} for a new/empty database. Read-only."""
        from sqlalchemy import inspect, select

        from app.database_config import database_url
        from app.models import SiteSetting

        engine = _wizard_engine(database_url(db_config, password=(self.pg_password.text() or None) if not db_config.is_sqlite else None))
        try:
            if "site_settings" not in inspect(engine).get_table_names():
                return {}
            from sqlalchemy.orm import Session

            with Session(engine) as db:
                row = db.scalar(select(SiteSetting).where(SiteSetting.key == "site"))
                return dict(row.value) if row is not None and isinstance(row.value, dict) else {}
        finally:
            engine.dispose()

    def _site_changes(self, stored: dict) -> tuple[dict, list[str]]:
        """What Apply writes, and which stored identity values it would replace.

        A stored value is kept unless the technician changed that field in this
        run. An empty field never clears a stored value.
        """
        changes: dict = {}
        replaced: list[str] = []
        for key, chosen, initial in self._site_choices():
            if not chosen:
                continue
            current = stored.get(key)
            if current not in (None, "") and chosen == initial:
                continue  # untouched picker: keep what the site saved
            if current == chosen:
                continue
            changes[key] = chosen
            if key in SITE_IDENTITY_KEYS and current not in (None, ""):
                replaced.append(f"{key}: {current} -> {chosen}")
        if "currency" in changes:
            changes["currency_precision"] = 0 if changes["currency"] in ZERO_DECIMAL_CURRENCIES else 2
        return changes, replaced

    def _site_identity_conflicts(self, db_config: DatabaseConfig) -> list[str]:
        _changes, replaced = self._site_changes(self._stored_site_values(db_config))
        return replaced

    def _save_site_timezone(self, db_config: DatabaseConfig) -> dict:
        """Store the site page in the site policy of the selected database.

        Returns the effective policy. Name kept for older callers; it now saves
        every site field, not only the timezone.
        """
        from sqlalchemy.orm import Session

        from app.database_config import database_url
        from app.models import SiteSetting
        from app.services.site_policy import save_site_policy, site_policy

        engine = _wizard_engine(database_url(db_config, password=self.pg_password.text() or None))
        try:
            with Session(engine) as db:
                row = db.get(SiteSetting, "site")
                stored = row.value if row is not None and isinstance(row.value, dict) else {}
                changes, replaced = self._site_changes(stored)
                if replaced and not self.site_identity_authorized.isChecked():
                    # Checked before anything was written; kept here as a guard.
                    raise PermissionError("Changing the stored site identity needs authorization: " + "; ".join(replaced))
                if changes:
                    return save_site_policy(db, changes)
                return site_policy(db)
        finally:
            engine.dispose()

    def _site_country_changed(self, *_):
        """On a new site, suggest the country's currency and timezone."""
        if self._database_already_chosen():
            return
        code = self.site_country.currentData()
        for country, _label_text, currency, zone in SITE_COUNTRIES:
            if country == code:
                if self.site_currency.currentText().strip().upper() == self._initial_site_currency:
                    self.site_currency.setEditText(currency)
                    self._initial_site_currency = currency
                if self.site_timezone.currentText().strip() == self._initial_site_timezone:
                    self.site_timezone.setEditText(zone)
                    self._initial_site_timezone = zone
                if country in {"TZ", "KE", "ZA", "AE"}:
                    index = self.site_plate_country.findData(country)
                    if index >= 0 and self.site_plate_country.currentData() == self._initial_plate_country:
                        self.site_plate_country.setCurrentIndex(index)
                        self._initial_plate_country = country

    def _validate_site_page(self) -> bool:
        name = self.site_name.text().strip()
        code = self.site_code.text().strip().upper()
        currency = self.site_currency.currentText().strip().upper()
        if not name:
            self.site_status.setText("Enter the site name.")
            return False
        if not code and not self.current.configured:
            self.site_status.setText("Enter a site code, unique among your sites (for example DAR-01).")
            return False
        if code and not SITE_CODE_PATTERN.match(code):
            self.site_status.setText("Site code: 2 to 32 letters, digits or dashes, starting with a letter or digit.")
            return False
        if not re.fullmatch(r"[A-Z]{3}", currency):
            self.site_status.setText("Currency must be a three-letter ISO code such as TZS or USD.")
            return False
        if not self._validate_timezone():
            self.site_status.setText(self.timezone_status.text())
            return False
        self.site_code.setText(code)
        self.site_status.setText("Site details validated.")
        return True

    def _validate_database_page(self) -> bool:
        """Validate the local Site Server DB or the shared node DB."""
        if self.node_radio.isChecked() and self.sqlite_radio.isChecked():
            self.db_status.setText("A Processing / Edge Node must connect to the Site Server's PostgreSQL database. SQLite is not available on Edge Nodes.")
            return False
        if self.sqlite_radio.isChecked():
            if not self.sqlite_warning.isChecked():
                self.db_status.setText("SQLite is for development, demo or evaluation only. Tick the acknowledgement to use it, or choose PostgreSQL.")
                return False
            return self._test_database()

        missing = []
        for label, widget in (
            ("server", self.pg_host),
            ("database name", self.pg_name),
            ("username", self.pg_user),
            ("port", self.pg_port),
        ):
            if not widget.text().strip():
                missing.append(label)
        if missing:
            self.db_status.setText("Enter the required PostgreSQL field(s): " + ", ".join(missing) + ".")
            return False
        if not self.pg_password.text() and self._bundled_database():
            return self._provision_bundled()
        if not self.pg_password.text() and not self.current.database.postgres_secret_reference:
            self.db_status.setText("Enter the PostgreSQL password before continuing.")
            return False
        return self._test_database()

    def _database_config(self) -> DatabaseConfig:
        if self.sqlite_radio.isChecked():
            if self.node_radio.isChecked():
                raise ValueError("A Processing / Edge Node must use the Site Server's PostgreSQL database; SQLite is not available on Edge Nodes")
            return DatabaseConfig(engine=SQLITE, sqlite_path=str(self.current.database.sqlite_file()))
        try:
            port = int(self.pg_port.text().strip() or "5432")
        except ValueError as exc:
            raise ValueError("PostgreSQL port must be a number") from exc
        host = self.pg_host.text().strip()
        database = self.pg_name.text().strip()
        username = self.pg_user.text().strip()
        if not database or not username:
            raise ValueError("PostgreSQL database name and username are required")
        if not host:
            raise ValueError("PostgreSQL server is required")
        if username.casefold() in {"postgres", "root"}:
            raise ValueError(f"Use a dedicated {PRODUCT_NAME} PostgreSQL login, not the postgres/root superuser")
        return DatabaseConfig(
            engine=POSTGRESQL,
            postgres_host=host,
            postgres_port=port,
            postgres_database=database,
            postgres_username=username,
            postgres_secret_reference=self.current.database.postgres_secret_reference,
        )

    def _database_mode_changed(self, checked: bool):
        if self.node_radio.isChecked() and checked:
            # Auto-exclusive radio buttons ignore setChecked(False); select
            # PostgreSQL instead, which clears SQLite.
            self.sqlite_radio.blockSignals(True)
            self.postgres_radio.setChecked(True)
            self.sqlite_radio.blockSignals(False)
            checked = False
        self.sqlite_warning.setVisible(bool(checked))
        self.pg_assistant_box.setEnabled(not checked)
        for widget in (self.pg_host, self.pg_port, self.pg_name, self.pg_user, self.pg_password):
            widget.setEnabled(not checked)

    @staticmethod
    def _format_preflight(result: dict) -> str:
        lines = [f"{result.get('display_name', 'Database')}: {'PASS' if result.get('ok') else 'FAIL'}"]
        for row in result.get("checks") or []:
            lines.append(f"{row.get('name')}: {'PASS' if row.get('ok') else 'FAIL'}")
        if result.get("error"):
            lines.append(str(result["error"]))
        if result.get("remediation"):
            lines.append(f"What to do: {result['remediation']}")
        for warning in result.get("warnings") or []:
            lines.append(f"Warning: {warning}")
        migration = result.get("migration") or {}
        if result.get("ok") and migration:
            if not migration.get("revision"):
                lines.append("Schema: empty database; Apply creates the Zirp tables.")
            elif migration.get("up_to_date"):
                lines.append("Schema: existing Zirp database, already current; Apply keeps all its data.")
            else:
                lines.append(
                    f"Schema: existing Zirp database at {migration.get('revision')}, newer is {migration.get('head')}. "
                    "Apply takes a full backup first, then upgrades it. Nothing is dropped."
                )
        if result.get("backup"):
            lines.append(f"Backup: {result['backup']}")
        if result.get("technical"):
            lines.append(f"Technical: {result['technical']}")
        return "\n".join(lines)

    def _validate_admin_page(self) -> bool:
        # A Processing Node joins the already-initialized Site Server
        # database. It must never create, replace, or validate a local
        # administrator. The node workflow intentionally skips this page, so
        # keep this guard here as well: accept() can still call the shared
        # validation path and must not turn a hidden Site Server-only field
        # into a node installation failure.
        if self.node_radio.isChecked():
            self.admin_status.setText(
                "Processing / Edge Nodes do not create an administrator. "
                "Sign in after setup with the existing Site Server or Edge Node account."
            )
            return True
        if self.current.configured:
            self.admin_status.setText("Existing administrator accounts and passwords are preserved during reconfiguration.")
            return True
        username = self.admin_username.text().strip()
        full_name = self.admin_full_name.text().strip()
        password = self.admin_password.text()
        confirmation = self.admin_confirm.text()
        if not username:
            self.admin_status.setText("Administrator username is required.")
            return False
        if not full_name:
            self.admin_status.setText("Administrator full name is required.")
            return False
        if len(password) < 12:
            self.admin_status.setText("Administrator password must be at least 12 characters.")
            return False
        from app.services.passwords import problem

        reason = problem(password, username=username)
        if reason:
            self.admin_status.setText(reason)
            return False
        if password != confirmation:
            self.admin_status.setText("Administrator password and confirmation do not match.")
            return False
        self.admin_status.setText("Administrator details validated.")
        return True


class _SetupAssistantMixin:
    """Network adapter choice and the PostgreSQL assistant (Site Server)."""

    # ---------------------------------------------------------- network
    def _load_adapters(self):
        from app.network_discovery import list_adapters, preferred_adapter

        self.adapters = list_adapters()
        self.lan_adapter.blockSignals(True)
        self.lan_adapter.clear()
        for adapter in self.adapters:
            marker = "" if adapter.suitable else "  [not usable]"
            self.lan_adapter.addItem(adapter.summary() + marker, adapter.ipv4)
        self.lan_adapter.blockSignals(False)
        chosen = preferred_adapter(self.adapters, getattr(self.current, "lan_address", ""))
        if chosen is not None:
            self.lan_adapter.setCurrentIndex(self.adapters.index(chosen))
        self._lan_adapter_changed()

    def _selected_adapter(self):
        index = self.lan_adapter.currentIndex()
        adapters = getattr(self, "adapters", []) or []
        return adapters[index] if 0 <= index < len(adapters) else None

    def _lan_adapter_changed(self, *_):
        from app.network_discovery import required_ports

        adapter = self._selected_adapter()
        if adapter is None:
            self.lan_adapter_status.setText("No network adapter with an IPv4 address was found. Connect this computer to the site LAN.")
        else:
            lines = [f"Problem: {issue}" for issue in adapter.issues]
            lines += [f"Warning: {warning}" for warning in adapter.warnings]
            if not lines:
                lines.append("Suitable for the site LAN.")
            if adapter.ipv4 and adapter.suitable:
                lines.append(
                    f"Operator Workstations, kiosks and Edge Nodes will use http://{adapter.ipv4}:{int(settings.api_port)}"
                )
            self.lan_adapter_status.setText("\n".join(lines))
        cameras = str(os.environ.get("SMARTPARK_INSTALLER_ROLE") or "").upper() != "SERVER"
        rules = required_ports(SITE_SERVER, cameras=cameras, api_port=int(settings.api_port),
                               pg_port=int(self.pg_port.text() or 5432) if hasattr(self, "pg_port") else 5432)
        self.ports_label.setText(
            "Ports other computers need on this Site Server (the installer adds the Windows Firewall rules for Zirp; "
            "allow PostgreSQL only from the site subnet):\n"
            + "\n".join(f"  {r.protocol} {r.port}: {r.purpose}" for r in rules)
        )

    def _validate_network_page(self) -> bool:
        adapter = self._selected_adapter()
        if adapter is not None and not adapter.suitable:
            self.lan_adapter_status.setText(
                "This adapter cannot serve the site LAN: " + "; ".join(adapter.issues) + ". Choose another adapter."
            )
            return False
        return True

    # -------------------------------------------------------- PostgreSQL
    def _detect_postgres(self):
        from app.postgres_assistant import TESTED_MAJOR_VERSIONS, detect_installations, version_assessment

        try:
            found = detect_installations()
        except Exception as exc:  # detection is advisory
            log.warning("PostgreSQL detection failed: %s", exc)
            found = []
        self.pg_installations = found
        tested = ", ".join(str(v) for v in TESTED_MAJOR_VERSIONS)
        if not found:
            self.pg_detect_status.setText(
                f"No PostgreSQL found on this computer. Run the {PRODUCT_NAME} installer again and choose Repair: it brings "
                f"its own. Or install PostgreSQL {tested} for Windows from postgresql.org as a Windows service, keep its "
                "superuser password, and click Detect again."
            )
            return found
        lines = []
        for item in found:
            assessment = version_assessment(item.major)
            lines.append(f"{item.summary()}: {assessment['status']} - {assessment['detail']}")
            if item.service_status and item.service_status != "RUNNING":
                lines.append(f"  The service {item.service} is {item.service_status.lower()}: start it in services.msc.")
            lines += [f"  {note}" for note in item.notes]
        running = [i for i in found if i.service_status == "RUNNING"]
        if not self._database_already_chosen():
            running = [i for i in running if i.source == "zirp"] or running
        if len(running) == 1 and self.pg_host.text().strip().lower() in {"", "localhost", "127.0.0.1", "::1"}:
            self.pg_port.setText(str(running[0].port))
        if len(found) > 1:
            lines.append("Several PostgreSQL installations: check that the port above belongs to the one you want.")
        self.pg_detect_status.setText("\n".join(lines))
        return found

    def _bundled_database(self) -> dict:
        """The database server that came with Zirp, when a new Site Server is about to use it. Otherwise {}."""
        from app.database_config import is_this_computer
        from app.postgres_bundle import managed

        if self.node_radio.isChecked() or self._database_already_chosen() and self.current.database.postgres_secret_reference:
            return {}
        own = managed()
        same = own and is_this_computer(self.pg_host.text().strip()) and self.pg_port.text().strip() == str(own["port"])
        return own if same else {}

    def _show_bundled_database(self):
        """With Zirp's own server there is nothing to type: Next creates the login and the database."""
        node = self.node_radio.isChecked()
        own = self._bundled_database()
        self.pg_assistant_box.setVisible(not node and not own)
        self.pg_bundled_status.setVisible(bool(own))
        if own:
            self.pg_bundled_status.setText(
                f"PostgreSQL {own['version']} is ready on this computer; it came with {PRODUCT_NAME}. Leave the password "
                "below empty and press Next: the database and its login are created for you."
            )

    def _provision_bundled(self) -> bool:
        """The Zirp login and database on Zirp's own server, with the password kept in the secret store.

        The login's password is saved before the login is made, so a setup that
        was interrupted finds it again.
        """
        from app.infrastructure.secrets import resolve_secret, store_secret
        from app.postgres_assistant import generate_password, provision
        from app.postgres_bundle import SUPERUSER, SUPERUSER_REF, ZIRP_LOGIN_REF

        try:
            config = self._database_config()
            admin_password = resolve_secret(SUPERUSER_REF)
            if not admin_password:
                raise RuntimeError("The database password kept on this computer cannot be read. Close the wizard and open it as administrator.")
            known = resolve_secret(ZIRP_LOGIN_REF)
            password = known or generate_password()
            if not known:
                store_secret(password, kind="database", ref=ZIRP_LOGIN_REF)
            adapter = self._selected_adapter() if hasattr(self, "lan_adapter") else None
            result = provision(config, admin_username=SUPERUSER, admin_password=admin_password, app_password=password,
                               lan_subnet=adapter.subnet if adapter is not None else "")
        except Exception as exc:
            log.warning("The bundled database could not be prepared: %s", type(exc).__name__)
            self.db_status.setText(f"The database could not be prepared: {str(exc)[:400]}")
            return False
        self.pg_password.setText(password)
        if result.created_login:
            self._show_database_password(config.postgres_username, password)
        return self._test_database()

    def _show_database_password(self, login: str, password: str):
        QMessageBox.information(
            self,
            "Zirp database login created",
            f"Login: {login}\nPassword: {password}\n\n"
            "Store this password in the site's password manager now. Edge Nodes need it to join this "
            "database. On this computer it is saved encrypted when you finish setup; it is not shown again.",
        )

    def _provision_postgres(self) -> bool:
        from app.database_config import is_this_computer
        from app.postgres_assistant import provision

        try:
            config = self._database_config()
            if config.is_sqlite:
                raise ValueError("Choose PostgreSQL first.")
            if not is_this_computer(config.postgres_host):
                raise ValueError(
                    "The Zirp login and database are prepared on the Site Server itself. Run this wizard there, "
                    "or enter the details of an existing login."
                )
            app_password = self.pg_password.text()
            if app_password and not app_password.isascii():
                raise ValueError("Use only ASCII characters in the Zirp login password.")
            adapter = self._selected_adapter() if hasattr(self, "lan_adapter") else None
            result = provision(
                config,
                admin_username=self.pg_admin_user.text().strip(),
                admin_password=self.pg_admin_password.text(),
                app_password=app_password,
                lan_subnet=adapter.subnet if adapter is not None else "",
            )
        except Exception as exc:
            # psycopg messages do not contain the password; never echo inputs.
            self.pg_provision_status.setText(f"Not done: {str(exc)[:400]}")
            self.pg_provision_status.setStyleSheet("color:#a33a2b")
            return False
        finally:
            self.pg_admin_password.clear()
        if result.generated_password:
            self.pg_password.setText(result.generated_password)
            self._show_database_password(config.postgres_username, result.generated_password)
        self.pg_provision_status.setText(result.report())
        self.pg_provision_status.setStyleSheet("")
        self._test_database()
        return True
