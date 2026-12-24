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


# Country -> suggested currency and timezone for a new site. Suggestions
# only: every value can be changed, and TZS is one choice among several.
SITE_COUNTRIES = (
    ("TZ", "Tanzania", "TZS", "Africa/Dar_es_Salaam"),
    ("KE", "Kenya", "KES", "Africa/Nairobi"),
    ("UG", "Uganda", "UGX", "Africa/Kampala"),
    ("RW", "Rwanda", "RWF", "Africa/Kigali"),
    ("ZM", "Zambia", "ZMW", "Africa/Lusaka"),
    ("ZA", "South Africa", "ZAR", "Africa/Johannesburg"),
    ("AE", "United Arab Emirates", "AED", "Asia/Dubai"),
    ("OTHER", "Other", "USD", "UTC"),
)
SITE_CURRENCIES = ("TZS", "KES", "UGX", "RWF", "ZMW", "ZAR", "AED", "USD", "EUR")
ZERO_DECIMAL_CURRENCIES = {"TZS", "KES", "UGX", "RWF"}


class _SetupPagesMixin:
    def _database_already_chosen(self) -> bool:
        """Whether this computer's database was chosen before this wizard run."""
        return bool(self.current.configured) or self.current.state in {CONFIGURING, RECOVERY_REQUIRED}

    def _review_page(self):
        page = QWizardPage()
        page.setTitle("Review and apply")
        page.setSubTitle("Apply only after the displayed role and server address are correct.")
        self.summary = _label("")
        body = _page_body(page)
        body.addWidget(self.summary)
        body.addStretch()
        return page

    def _welcome_page(self):
        page = QWizardPage()
        page.setTitle(f"{PRODUCT_NAME} Deployment Configuration")
        page.setSubTitle(f"Configure this computer for a real {PRODUCT_NAME} site.")
        body = _page_body(page)
        body.addWidget(_label(
            f"Version {_release_version()}\nComputer: {socket.gethostname()}\n\n"
            "The Site Server owns the site database (PostgreSQL) and the API. Processing / Edge Nodes run cameras "
            "and recognition against the Site Server's database. Operator Workstations and Windows Payment Kiosks "
            "connect to the Site Server and keep no local parking data."
        ))
        body.addWidget(_label("A configuration is marked operational only after its database, schema and required identity checks pass."))
        if self.current.state in {CONFIGURING, RECOVERY_REQUIRED}:
            self.interrupted_notice = _label(
                "A previous setup on this computer did not finish "
                f"(state {self.current.state}). Running setup again is safe: the database choice is kept, "
                "existing site data and administrators are never deleted, and an existing database is backed up "
                "before it is upgraded."
            )
            self.interrupted_notice.setStyleSheet("color:#a35a00")
            body.addWidget(self.interrupted_notice)
        body.addStretch()
        return page

    def _network_page(self):
        page = _ValidationPage(self._validate_network_page)
        page.setTitle("Server network")
        page.setSubTitle("Choose the network adapter on the site LAN. Other Zirp computers reach this Site Server at its address.")
        body = _page_body(page)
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
        self.ports_label = _label("")
        body.addWidget(self.ports_label)
        body.addStretch()
        return page

    def _site_page(self):
        page = _ValidationPage(self._validate_site_page)
        page.setTitle("Site")
        page.setSubTitle("Who and where this site is. Receipts, tariffs, plates and reports use these settings.")
        form = _page_body(page, QFormLayout)
        self.site_name = QLineEdit(self.current.site_name or settings.site_name)
        self._initial_site_name = self.site_name.text()
        form.addRow("Site name", self.site_name)
        self.site_code = QLineEdit()
        self.site_code.setPlaceholderText("e.g. DAR-01 (letters, digits, dashes)")
        self._initial_site_code = ""
        form.addRow("Site code", self.site_code)
        form.addRow(_label("A short code that is unique among your sites. It appears in reports and backups."))
        self.site_country = QComboBox()
        for code, label, _currency, _zone in SITE_COUNTRIES:
            self.site_country.addItem(label, code)
        initial_country = str(getattr(settings, "plate_validation", "") or "TZ").upper()
        index = self.site_country.findData(initial_country)
        self.site_country.setCurrentIndex(index if index >= 0 else 0)
        self._initial_site_country = self.site_country.currentData()
        self.site_country.currentIndexChanged.connect(self._site_country_changed)
        form.addRow("Country", self.site_country)
        self.site_currency = QComboBox()
        self.site_currency.setEditable(True)
        self.site_currency.addItems(SITE_CURRENCIES)
        self._initial_site_currency = str(getattr(settings, "fee_currency", "") or "TZS").upper()
        self.site_currency.setEditText(self._initial_site_currency)
        form.addRow("Currency", self.site_currency)
        self.site_language = QComboBox()
        for code, label in (("en", "English"), ("sw", "Kiswahili")):
            self.site_language.addItem(label, code)
        initial_language = str(getattr(settings, "site_language", "") or "en").lower()
        index = self.site_language.findData(initial_language)
        self.site_language.setCurrentIndex(index if index >= 0 else 0)
        self._initial_site_language = self.site_language.currentData()
        form.addRow("Language", self.site_language)
        # Tariff day/night boundaries and every time an operator sees are
        # site-local. A wrong zone shifts the 05:05/23:05 boundaries.
        self.site_timezone = QComboBox()
        self.site_timezone.setEditable(True)
        self.site_timezone.addItems(SITE_TIMEZONE_CHOICES)
        self._initial_site_timezone = str(getattr(settings, "site_timezone", "") or "Africa/Dar_es_Salaam")
        self.site_timezone.setEditText(self._initial_site_timezone)
        self.timezone_status = _label("Tariff day/night times and receipts use this timezone.")
        form.addRow("Timezone (IANA name)", self.site_timezone)
        form.addRow(self.timezone_status)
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
        form.addRow("Number plates", self.site_plate_country)
        self.site_identity_authorized = QCheckBox(
            "I am authorized to change this site's stored name, code, country or currency."
        )
        self.site_identity_authorized.setVisible(bool(self.current.configured))
        form.addRow(self.site_identity_authorized)
        self.site_status = _label(
            "Reconfiguring keeps the values stored in the site database unless you change a field here."
            if self.current.configured else ""
        )
        form.addRow(self.site_status)
        return page

    def _connection_page(self):
        page = _ValidationPage(self._test_connection)
        page.setTitle("Site Server connection")
        page.setSubTitle("Processing / Edge Nodes, Operator Workstations and Windows Payment Kiosks must verify an existing Site Server before setup can finish.")
        form = _page_body(page, QFormLayout)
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
        form = _page_body(page, QFormLayout)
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
        body = _page_body(page)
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
        body = _page_body(page)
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
        self.postgres_description = _label(f"The site database every computer on the site shares. {PRODUCT_NAME} uses the PostgreSQL its installer set up on this computer, or one you already have, with a dedicated {PRODUCT_NAME} login (see docs/database.md).")
        body.addWidget(self.postgres_description)
        links = self.postgres_links = QLabel(
            'Technician resources: '
            '<a href="https://www.postgresql.org/download/windows/">download PostgreSQL for Windows</a> · '
            '<a href="https://www.postgresql.org/docs/current/">official PostgreSQL documentation</a>'
        )
        links.setOpenExternalLinks(True)
        links.setWordWrap(True)
        body.addWidget(links)
        self.database_network_hint = _label(f"The Site Server owns this database. A Processing / Edge Node must point to the Site Server's PostgreSQL host; it must not use SQLite or create a local database.")
        body.addWidget(self.database_network_hint)
        self.pg_bundled_status = _label("")
        self.pg_bundled_status.hide()
        body.addWidget(self.pg_bundled_status)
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
        body.addWidget(self.sqlite_radio)
        self.sqlite_description = _label(SQLITE_CONSEQUENCES)
        body.addWidget(self.sqlite_description)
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
        body = _page_body(page)
        self.server_radio = QRadioButton(role_profile("COMBINED").label)
        self.node_radio = QRadioButton(role_profile("EDGE").label)
        self.client_radio = QRadioButton(f'{role_profile("OPERATOR").label} / {role_profile("KIOSK").label}')
        self.server_radio.setChecked(self.current.role == SITE_SERVER)
        self.node_radio.setChecked(self.current.role == EDGE_NODE)
        self.client_radio.setChecked(self.current.role == OPERATOR_CLIENT)
        # Each button sits in its own group box, so Qt's per-parent exclusivity
        # does not apply: without this group, locking to one role left another
        # one checked as well.
        from PySide6.QtWidgets import QButtonGroup

        self.role_group = QButtonGroup(page)
        self.role_group.setExclusive(True)
        for radio in (self.server_radio, self.node_radio, self.client_radio):
            self.role_group.addButton(radio)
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
