from __future__ import annotations

SITE_TIMEZONE_CHOICES = (
    "Africa/Dar_es_Salaam",
    "Africa/Nairobi",
    "Africa/Kampala",
    "Africa/Kigali",
    "Africa/Lusaka",
    "Africa/Johannesburg",
    "UTC",
)


SITE_DATABASE_SUBTITLE = (
    "A Site Server uses PostgreSQL. Choose SQLite only for development, a demo or an evaluation on one computer."
)
SQLITE_CONSEQUENCES = (
    "SQLite keeps the whole site in one file on this computer. Processing / Edge Nodes, Operator Workstations "
    "and kiosks cannot share it, it cannot be moved to PostgreSQL later without a manual migration, and it is "
    "not supported for a real parking site."
)
SQLITE_ACKNOWLEDGEMENT = (
    "I understand: SQLite is for development, demo or evaluation only. This computer will not be a "
    "production Site Server, and no other computer can join it."
)


class _SetupPagesMixin:
    def _database_already_chosen(self) -> bool:
        """Whether this computer's database was chosen before this wizard run."""
        return bool(self.current.configured) or self.current.state in {CONFIGURING, RECOVERY_REQUIRED}

    def _review_page(self):
        page = QWizardPage()
        page.setTitle("Review and apply")
        page.setSubTitle("Apply only after the displayed role and server address are correct.")
        self.summary = _label("")
        body = QVBoxLayout(page)
        body.addWidget(self.summary)
        body.addStretch()
        return page

    def _welcome_page(self):
        page = QWizardPage()
        page.setTitle(f"{PRODUCT_NAME} Deployment Configuration")
        page.setSubTitle(f"Configure this computer for a real {PRODUCT_NAME} site.")
        body = QVBoxLayout(page)
        body.addWidget(_label(
            f"Version {settings.app_version}\nComputer: {socket.gethostname()}\n\n"
            "The Site Server owns the site database (PostgreSQL) and the API. Processing / Edge Nodes run cameras "
            "and recognition against the Site Server's database. Operator Workstations and Windows Payment Kiosks "
            "connect to the Site Server and keep no local parking data."
        ))
        body.addWidget(_label("A configuration is marked operational only after its database, schema and required identity checks pass."))
        body.addStretch()
        return page

    def _network_page(self):
        page = _ValidationPage(self._validate_network_page)
        page.setTitle("Server network")
        page.setSubTitle("Choose the network adapter on the site LAN. Other Zirp computers reach this Site Server at its address.")
        body = QVBoxLayout(page)
        body.addWidget(_label(
            f"Computer name: {socket.gethostname()}. {PRODUCT_NAME} only reads the network settings; it never changes "
            "adapters, addresses, gateways, DNS or the firewall's on/off state."
        ))
        adapter_row = QHBoxLayout()
        self.lan_adapter = QComboBox()
        self.lan_adapter.currentIndexChanged.connect(self._lan_adapter_changed)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self._load_adapters)
        adapter_row.addWidget(self.lan_adapter, 1)
        adapter_row.addWidget(refresh)
        body.addWidget(_label("Site LAN adapter"))
        body.addLayout(adapter_row)
        self.lan_adapter_status = _label("Adapters are listed when this page opens.")
        body.addWidget(self.lan_adapter_status)
        self.adapters = []
        self.site_name = QLineEdit(self.current.site_name or settings.site_name)
        body.addWidget(_label("Site name"))
        body.addWidget(self.site_name)
        # Tariff day/night boundaries and every time an operator sees are
        # site-local. A wrong zone shifts the 05:05/23:05 boundaries.
        self.site_timezone = QComboBox()
        self.site_timezone.setEditable(True)
        self.site_timezone.addItems(SITE_TIMEZONE_CHOICES)
        self._initial_site_timezone = str(getattr(settings, "site_timezone", "") or "Africa/Dar_es_Salaam")
        self.site_timezone.setEditText(self._initial_site_timezone)
        self.timezone_status = _label("Tariff day/night times and receipts use this timezone.")
        body.addWidget(_label("Site timezone (IANA name)"))
        body.addWidget(self.site_timezone)
        body.addWidget(self.timezone_status)
        # Which country's plates the lanes read. Drives plate validation and
        # the recognition country profile (no SMARTPARK_ALPR_COUNTRY needed).
        self.site_plate_country = QComboBox()
        for code, label in (("TZ", "Tanzania"), ("KE", "Kenya"), ("ZA", "South Africa"),
                            ("AE", "United Arab Emirates"), ("NONE", "Any (no plate format check)")):
            self.site_plate_country.addItem(label, code)
        initial_country = str(getattr(settings, "plate_validation", "") or "TZ").upper()
        index = self.site_plate_country.findData(initial_country)
        self.site_plate_country.setCurrentIndex(index if index >= 0 else 0)
        self._initial_plate_country = self.site_plate_country.currentData()
        body.addWidget(_label("Number plates on this site"))
        body.addWidget(self.site_plate_country)
        self.ports_label = _label("")
        body.addWidget(self.ports_label)
        body.addStretch()
        return page

    def _connection_page(self):
        page = _ValidationPage(self._test_connection)
        page.setTitle("Site Server connection")
        page.setSubTitle("Processing / Edge Nodes, Operator Workstations and Windows Payment Kiosks must verify an existing Site Server before setup can finish.")
        form = QFormLayout(page)
        configured_url = self.current.server_base_url or ""
        if self.current.role == EDGE_NODE and configured_url.lower().rstrip("/") in {
            "http://127.0.0.1:8760", "http://localhost:8760", "http://[::1]:8760",
        }:
            configured_url = "http://smartpark-server:8760"
        self.server_url = QLineEdit(configured_url or "http://smartpark-server:8760")
        self.server_url.setPlaceholderText("http://smartpark-server:8760")
        self.server_url.editingFinished.connect(self._sync_node_database_host)
        self.client_site_name = QLineEdit(self.current.site_name or settings.site_name)
        self.test_status = _label("Not tested")
        test = QPushButton("Test Connection")
        test.clicked.connect(self._test_connection)
        form.addRow("Server address", self.server_url)
        form.addRow("Site label", self.client_site_name)
        self.node_credentials_box = QGroupBox("Edge Node credential")
        node_form = QFormLayout(self.node_credentials_box)
        self.node_username = QLineEdit(self.current.node_username or self._default_node_username())
        self.node_password = QLineEdit()
        self.node_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.node_password_confirm = QLineEdit()
        self.node_password_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        self.node_credentials_hint = _label(
            "This credential belongs only to this physical Edge Node. It is not a human or Site Administrator account."
        )
        self.node_credentials_status = _label("")
        node_form.addRow("Node username", self.node_username)
        node_form.addRow("Node password", self.node_password)
        node_form.addRow("Confirm password", self.node_password_confirm)
        node_form.addRow(self.node_credentials_hint)
        node_form.addRow(self.node_credentials_status)
        form.addRow(self.node_credentials_box)
        form.addRow(test, self.test_status)
        self.node_radio.toggled.connect(self._node_credentials_visibility)
        self._node_credentials_visibility()
        return page

    def _admin_page(self):
        page = _ValidationPage(self._validate_admin_page)
        page.setTitle("Administrator")
        page.setSubTitle("Create the first production administrator. This replaces the bootstrap credential as the normal login.")
        form = QFormLayout(page)
        self.admin_username = QLineEdit("admin")
        self.admin_full_name = QLineEdit("Site Administrator")
        self.admin_password = QLineEdit()
        self.admin_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.admin_confirm = QLineEdit()
        self.admin_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Username", self.admin_username)
        form.addRow("Full name", self.admin_full_name)
        form.addRow("Password", self.admin_password)
        form.addRow("Confirm password", self.admin_confirm)
        form.addRow(_label("Use at least 12 characters. Keep the password in your site’s password manager."))
        self.admin_status = _label("Administrator details are required for a new Site Server.")
        form.addRow(self.admin_status)
        return page

    def _requirements_page(self):
        page = QWizardPage()
        page.setTitle("Processing requirements")
        page.setSubTitle("Checked on this computer now. Items marked NOT CHECKED are verified later, as stated.")
        body = QVBoxLayout(page)
        self.requirement_status = _label("Checking local runtime…")
        body.addWidget(self.requirement_status)
        body.addWidget(_label("HVX/NetSDK, FastALPR and camera checks are conditional on the hardware configured for this site. They are not required on Operator Workstations."))
        body.addStretch()
        return page

    def _database_page(self):
        page = _ValidationPage(self._validate_database_page)
        # Set early because role-dependent presentation is initialized before
        # this page is returned to __init__.
        self.database_page = page
        page.setTitle("Database")
        page.setSubTitle(SITE_DATABASE_SUBTITLE)
        body = QVBoxLayout(page)
        self.postgres_radio = QRadioButton("PostgreSQL (production site database)")
        self.sqlite_radio = QRadioButton("SQLite (development, demo or evaluation only)")
        # A real site runs on PostgreSQL, so a fresh installation starts with
        # PostgreSQL selected. SQLite is an explicit development/demo choice.
        # A database already chosen for this computer (a saved deployment, a
        # setup that was interrupted, or a legacy SQLite installation) is kept:
        # reconfiguring a working site must not switch its database.
        use_postgres = self.current.database.engine == POSTGRESQL or not self._database_already_chosen()
        self.postgres_radio.setChecked(use_postgres)
        self.sqlite_radio.setChecked(not use_postgres)
        body.addWidget(self.postgres_radio)
        self.postgres_description = _label(f"The site database every computer on the site shares. {PRODUCT_NAME} expects an existing PostgreSQL installation with a dedicated {PRODUCT_NAME} login; this package does not bundle PostgreSQL (see docs/database.md).")
        body.addWidget(self.postgres_description)
        links = QLabel(
            'Technician resources: '
            '<a href="https://www.postgresql.org/download/windows/">download PostgreSQL for Windows</a> · '
            '<a href="https://www.postgresql.org/docs/current/">official PostgreSQL documentation</a>'
        )
        links.setOpenExternalLinks(True)
        links.setWordWrap(True)
        body.addWidget(links)
        self.database_network_hint = _label(f"Install PostgreSQL as a Windows service before testing. The Site Server owns this database. A Processing / Edge Node must point to the Site Server's PostgreSQL host; it must not use SQLite or create a local database.")
        body.addWidget(self.database_network_hint)
        # Site Server only: find PostgreSQL here and prepare the Zirp login
        # and database with the administrator password, used once.
        self.pg_assistant_box = QGroupBox("Prepare PostgreSQL on this computer")
        assistant = QFormLayout(self.pg_assistant_box)
        self.pg_detect_status = _label("Not detected yet.")
        detect = QPushButton("Detect PostgreSQL")
        detect.clicked.connect(self._detect_postgres)
        assistant.addRow(detect, self.pg_detect_status)
        self.pg_admin_user = QLineEdit("postgres")
        self.pg_admin_password = QLineEdit()
        self.pg_admin_password.setEchoMode(QLineEdit.EchoMode.Password)
        assistant.addRow("Administrator login", self.pg_admin_user)
        assistant.addRow("Administrator password", self.pg_admin_password)
        assistant.addRow(_label(
            "Used once to create the Zirp login and database below, then forgotten: it is not saved or logged. "
            "Existing logins and databases are kept as they are; nothing is dropped or reset."
        ))
        provision = QPushButton("Create Zirp login and database")
        provision.clicked.connect(self._provision_postgres)
        self.pg_provision_status = _label("")
        assistant.addRow(provision, self.pg_provision_status)
        body.addWidget(self.pg_assistant_box)
        body.addWidget(self.sqlite_radio)
        self.sqlite_description = _label(SQLITE_CONSEQUENCES)
        body.addWidget(self.sqlite_description)
        self.pg_form = QFormLayout()
        self.pg_host = QLineEdit(self.current.database.postgres_host)
        self.pg_port = QLineEdit(str(self.current.database.postgres_port))
        self.pg_name = QLineEdit(self.current.database.postgres_database)
        self.pg_user = QLineEdit(self.current.database.postgres_username)
        self.pg_password = QLineEdit()
        self.pg_password.setEchoMode(QLineEdit.EchoMode.Password)
        for name, widget in (("Database server", self.pg_host), ("Port", self.pg_port), ("Database name", self.pg_name), ("Username", self.pg_user), ("Password", self.pg_password)):
            self.pg_form.addRow(name, widget)
        body.addLayout(self.pg_form)
        self.sqlite_warning = QCheckBox(SQLITE_ACKNOWLEDGEMENT)
        self.sqlite_warning.setVisible(self.sqlite_radio.isChecked())
        body.addWidget(self.sqlite_warning)
        self.db_status = _label("Database not tested")
        body.addWidget(self.db_status)
        test = QPushButton("Test Database")
        test.clicked.connect(self._test_database)
        body.addWidget(test)
        self.sqlite_radio.toggled.connect(self._database_mode_changed)
        self.node_radio.toggled.connect(self._database_role_changed)
        self._database_mode_changed(self.sqlite_radio.isChecked())
        self._database_role_changed()
        return page

    def _role_page(self):
        page = QWizardPage()
        page.setTitle("Deployment role")
        page.setSubTitle("Choose the role for this computer.")
        body = QVBoxLayout(page)
        self.server_radio = QRadioButton(role_profile("COMBINED").label)
        self.node_radio = QRadioButton(role_profile("EDGE").label)
        self.client_radio = QRadioButton(f'{role_profile("OPERATOR").label} / {role_profile("KIOSK").label}')
        self.server_radio.setChecked(self.current.role == SITE_SERVER)
        self.node_radio.setChecked(self.current.role == EDGE_NODE)
        self.client_radio.setChecked(self.current.role == OPERATOR_CLIENT)
        for radio, description in (
            (self.server_radio, role_profile("COMBINED").responsibility
             + " The installer decided whether cameras run here (Site Server or Site Server (software only))."),
            (self.node_radio, role_profile("EDGE").responsibility + " It starts fail-closed until a gate is assigned."),
            (self.client_radio, role_profile("OPERATOR").responsibility
             + " A Windows Payment Kiosk uses this role too, set up by the installer to run full screen."),
        ):
            group = QGroupBox()
            layout = QVBoxLayout(group)
            layout.addWidget(radio)
            layout.addWidget(_label(description))
            body.addWidget(group)
        body.addStretch()
        return page
