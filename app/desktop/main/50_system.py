from __future__ import annotations

class SystemHealth(QWidget):
    def __init__(self):
        super().__init__()
        l=QVBoxLayout(self)
        title=QLabel("System Health"); title.setStyleSheet("font-size:24px;font-weight:700"); l.addWidget(title)
        note=QLabel("Parking stays up when one camera or the HVX host is degraded. The summary is in plain language.")
        note.setWordWrap(True); l.addWidget(note)
        self.fresh=FreshnessLabel(amber=15, red=60); self._last_words=""            # read every 4 s
        body=QWidget(); inner=QVBoxLayout(body); inner.setContentsMargins(0, 0, 0, 0)
        self.panel=StatePanel(body, what="System Health", freshness=self.fresh); l.addWidget(self.panel, 1)
        self.state=QLabel("…"); self.state.setStyleSheet("font-size:18px;font-weight:700"); inner.addWidget(self.state)
        self.summary=QLabel("…"); self.summary.setWordWrap(True); inner.addWidget(self.summary)
        self.clock=QLabel(""); self.clock.setWordWrap(True); self.clock.setAccessibleName("Clock synchronisation"); inner.addWidget(self.clock)
        self.info=QPlainTextEdit(); self.info.setReadOnly(True); self.info.setVisible(False); inner.addWidget(self.info, 1)
        # Takes the spare height while the details are hidden, so the summary
        # stays together at the top instead of spreading down the page.
        inner.addStretch(0)
        row=QHBoxLayout(); refresh=QPushButton("Refresh"); refresh.clicked.connect(self.refresh); self.refresh_btn=refresh
        self.details_btn=QPushButton("Show technical details"); self.details_btn.clicked.connect(self._toggle_details)
        row.addWidget(refresh); row.addWidget(self.details_btn); row.addWidget(self.fresh); row.addStretch(); l.addLayout(row)
        self._timer=PageTimer(self, 4000, self.refresh)
    def showEvent(self, event):
        super().showEvent(event)
        if not self._timer.isActive():
            self._timer.start()
        self.refresh()
    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)
    def shutdown(self):
        self._timer.stop()
    def refresh(self):
        if getattr(self, "_busy", False):
            return
        self._busy=True
        def fetch():
            live=api.get("/health/live")
            try:
                data=api.get("/health/details")
            except Exception:
                try:
                    data=api.get("/health/ready")
                except Exception as e:
                    data={"error": friendly_error(e), "live": live}
            return live, data, self._workstation_clock()
        self.panel.show_loading()
        def failed(message, exc):
            self._busy=False
            self.state.setText("OFFLINE")           # the last words below stay, greyed, and are called old
            if self._last_words:
                self.summary.setText(f"{screen_language.tr('Last heard before that:')}\n{self._last_words}")
            self.panel.show_error(exc or message, self.refresh)
        def done(result):
            self._busy=False
            self._show(*result)
        run_task(self, fetch, done, on_error=failed)
    def _show(self, live, data, workstation):
        state=(live.get("state") or live.get("process", {}).get("state") or "UNKNOWN")
        data=dict(data or {})
        if workstation is not None:
            data["workstation_clock"]=workstation
        self.state.setText(str(data.get("state") or state))
        self._last_words=health_sentences(data, live)
        self.summary.setText(self._last_words)
        self.clock.setText(clock_summary(data.get("clock"), workstation))
        self.info.setPlainText(json.dumps(data, indent=2, default=str))
        self.panel.show_ready()
    def _workstation_clock(self):
        """This computer's clock against the Site Server (half round trip removed)."""
        import time as _time
        from app.services.clock_skew import skew_from_server_time
        try:
            started=_time.time()
            clock=api.get("/settings/clock")
            return skew_from_server_time(clock.get("server_time_utc") or "", round_trip_seconds=_time.time()-started)
        except Exception as exc:
            logging.getLogger("smartpark.desktop").info("The clocks could not be compared (%s)", type(exc).__name__)
            return None         # the page says that it is not known
    def _toggle_details(self):
        show=not self.info.isVisible()
        self.info.setVisible(show)
        self.details_btn.setText("Hide technical details" if show else "Show technical details")

def hardware_summary(data, *, limit=60):
    """Readable rows (item, value) from a technician check's JSON answer.

    Yes/no answers in words, lists as counts, a list of records (cameras,
    connections) as one row each with its main values, one level of nesting
    as "parent › key". The raw JSON stays one click away.
    """
    rows=[]
    def word(value):
        if isinstance(value, bool):
            return "Yes" if value else "No"
        if value is None or value == "":
            return "—"
        return str(value)
    def record(item):
        if not isinstance(item, dict):
            return word(item)
        bits=[f"{k}: {word(v)}" for k, v in item.items() if not isinstance(v, (dict, list))][:5]
        return ", ".join(bits) or f"{len(item)} values"
    def add(name, value, depth):
        if len(rows) >= limit:
            return
        if isinstance(value, dict):
            if depth >= 1:
                rows.append((name, f"{len(value)} values"))
                return
            for key, inner in value.items():
                add(f"{name} › {key}" if name else str(key), inner, depth + 1)
            return
        if isinstance(value, list):
            if value and all(isinstance(item, dict) for item in value) and len(value) <= 12:
                for index, item in enumerate(value, 1):
                    rows.append((f"{name} {index}", record(item)))
            else:
                rows.append((name, f"{len(value)} items" if value else "none"))
            return
        rows.append((name, word(value)))
    if isinstance(data, dict):
        for key, value in data.items():
            add(str(key), value, 0)
    else:
        rows.append(("Answer", word(data)))
    def label(name):
        # "python_bits" -> "Python bits"; file names like "NetSDK.dll" stay as they are.
        parts=[part if "." in part else part.replace("_", " ") for part in name.split(" › ")]
        text=" › ".join(parts)
        return text[:1].upper() + text[1:]
    return [(label(name), value) for name, value in rows]


class Hardware(QWidget):
    def __init__(self):
        super().__init__(); l=QVBoxLayout(self)
        title=QLabel("Hardware Lab"); title.setStyleSheet("font-size:24px;font-weight:700"); l.addWidget(title)
        # Checks on top, a readable summary below, and the raw JSON (all the
        # page used to show) behind "Show raw data".
        row=QHBoxLayout()
        b=QPushButton("Check HVX SDK Host"); b.clicked.connect(self.check)
        a=QPushButton("Check recognition"); a.clicked.connect(self.check_alpr)
        m=QPushButton("Check media gateway"); m.clicked.connect(self.check_media)
        d=QPushButton("Check decode path"); d.clicked.connect(self.check_decode)
        self._buttons={"/hardware/hvx/info": b, "/alpr/status": a, "/media/gateway": m, "/hardware/decode": d}
        self.raw_toggle=QPushButton("Show raw data"); self.raw_toggle.setObjectName("secondary"); self.raw_toggle.setCheckable(True)
        row.addWidget(b); row.addWidget(a); row.addWidget(m); row.addWidget(d); row.addStretch(); row.addWidget(self.raw_toggle)
        l.addLayout(row)
        self.heading=QLabel("Technician tools: camera connection, media streaming, recognition, gate I/O, and logs.")
        self.heading.setWordWrap(True); self.heading.setObjectName("muted")
        l.addWidget(self.heading)
        self.refusal=ErrorBox(self); l.addWidget(self.refusal)
        self.summary=QTableWidget(0, 2); self.summary.setHorizontalHeaderLabels(["Item", "Value"])
        configure_table(self.summary)
        self.summary.horizontalHeader().setDefaultSectionSize(320)
        l.addWidget(self.summary, 1)
        self.info=QPlainTextEdit(); self.info.setReadOnly(True); self.info.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.info.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.info.setVisible(False)
        l.addWidget(self.info, 1)
        self.raw_toggle.toggled.connect(self.info.setVisible)
        self.raw_toggle.toggled.connect(lambda on: self.raw_toggle.setText("Hide raw data" if on else "Show raw data"))
    def _show(self, path, data):
        self.info.setPlainText(json.dumps(data, indent=2, default=str))
        names={"/hardware/hvx/info": "Camera SDK host", "/alpr/status": "Recognition",
               "/media/gateway": "Media gateway", "/hardware/decode": "Decode path"}
        self.heading.setText(names.get(path, path))
        rows=hardware_summary(data)
        self.summary.setRowCount(len(rows))
        for r, (item, value) in enumerate(rows):
            cell=QTableWidgetItem(value)
            if value=="Yes":
                cell.setForeground(QColor(state_colour("good")))
            elif value=="No":
                cell.setForeground(QColor(state_colour("bad")))
            self.summary.setItem(r, 0, QTableWidgetItem(item))
            self.summary.setItem(r, 1, cell)
    def _check(self, path):
        self.info.setPlainText("Checking…")
        self.summary.setRowCount(0); self.refusal.clear()
        def failed(message, exc):
            self.info.setPlainText(message)
            self.refusal.show_message(message, exc=exc, retry=lambda: self._check(path))
        run_task(self, lambda: api.get(path, timeout=15),
                 lambda data: self._show(path, data),
                 buttons=getattr(self, "_buttons", {}).get(path), busy_text="Checking…",
                 on_error=failed)
    def check_alpr(self): self._check("/alpr/status")
    def check_media(self): self._check("/media/gateway")
    def check_decode(self): self._check("/hardware/decode")
    def check(self): self._check("/hardware/hvx/info")
    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_ready", False):
            self._ready=True
            self.check()

class OnboardingWizard(QWidget):
    """Full 8-step deployment setup (prompt §9), driven by /onboarding/*."""
    def __init__(self):
        super().__init__()
        self._status = {}
        self._step = 1
        root = QVBoxLayout(self)
        title = QLabel("Setup Wizard")
        title.setStyleSheet("font-size:24px;font-weight:700")
        root.addWidget(title)
        self.subtitle = QLabel("Configure this deployment in eight steps.")
        self.subtitle.setWordWrap(True)
        self.subtitle.setObjectName("muted")
        root.addWidget(self.subtitle)
        self.step_label = QLabel("Step 1 of 8")
        self.step_label.setStyleSheet("font-weight:700")
        root.addWidget(self.step_label)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # 1 purpose
        p1 = QWidget(); l1 = QVBoxLayout(p1)
        l1.addWidget(QLabel("What do you want to use this site for?"))
        self.use_case = QComboBox()
        for cid, label in [
            ("LPR", "License Plate Recognition"),
            ("SECURITY", "Security Monitoring"),
            ("ACCESS", "Vehicle Access Control"),
            ("PARKING", "Parking Management"),
            ("CUSTOM", "Custom"),
        ]:
            self.use_case.addItem(label, cid)
        l1.addWidget(self.use_case)
        l1.addStretch(1)
        self.stack.addWidget(p1)

        # 2 topology
        p2 = QWidget(); l2 = QVBoxLayout(p2)
        l2.addWidget(QLabel("How is this site laid out?"))
        self.topo_preset = QComboBox()
        self.topo_preset.addItem("1 entry / 1 exit", "1in1out")
        self.topo_preset.addItem("One bidirectional lane", "bidirectional")
        self.topo_preset.addItem("No gates", "lpr_only")
        self.topo_preset.addItem("Multiple lanes — keep current", "keep")
        l2.addWidget(self.topo_preset)
        form2 = QFormLayout()
        self.site_name = QLineEdit("Default Site")
        self.site_tz = QLineEdit("UTC")
        self.site_cur = QComboBox()
        for code, label in (
            ("USD", "US Dollar (USD)"),
            ("EUR", "Euro (EUR)"),
            ("GBP", "British Pound (GBP)"),
            ("KES", "Kenyan Shilling (KES)"),
            ("TZS", "Tanzanian Shilling (TZS)"),
            ("AED", "UAE Dirham (AED)"),
        ):
            self.site_cur.addItem(label, code)
        self.site_lang = QComboBox()
        for code, label in DRIVER_LANGUAGES:
            self.site_lang.addItem(label, code)
        form2.addRow("Site name", self.site_name)
        form2.addRow("Timezone", self.site_tz)
        form2.addRow("Currency", self.site_cur)
        form2.addRow("Language", self.site_lang)
        l2.addLayout(form2)
        l2.addStretch(1)
        self.stack.addWidget(p2)

        # 3 hardware
        p3 = QWidget(); l3 = QVBoxLayout(p3)
        l3.addWidget(QLabel("Add cameras now, or skip and add them later under Devices."))
        self.hw_info = QPlainTextEdit(); self.hw_info.setReadOnly(True)
        l3.addWidget(self.hw_info)
        disc = QPushButton("Discover cameras on LAN")
        disc.clicked.connect(self._discover); self.disc_btn = disc
        l3.addWidget(disc)
        l3.addStretch(1)
        self.stack.addWidget(p3)

        # 4 recognition
        p4 = QWidget(); l4 = QVBoxLayout(p4)
        l4.addWidget(QLabel("How should plates be read?"))
        self.rec_mode = QComboBox()
        for mid, label in [
            ("NATIVE_ONLY", "Use camera recognition"),
            ("FASTALPR_ONLY", f"Use {PRODUCT_NAME} AI recognition"),
            ("HYBRID", "Use both"),
            ("VIDEO_ONLY", "Video only"),
        ]:
            self.rec_mode.addItem(label, mid)
        self.rec_mode.setCurrentIndex(2)
        l4.addWidget(self.rec_mode)
        l4.addStretch(1)
        self.stack.addWidget(p4)

        # 5 modules
        p5 = QWidget(); l5 = QVBoxLayout(p5)
        l5.addWidget(QLabel("Optional features. Disabled features disappear from navigation."))
        self.mod_list = QListWidget()
        self.mod_list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        l5.addWidget(self.mod_list)
        l5.addStretch(1)
        self.stack.addWidget(p5)

        # 6 users
        p6 = QWidget(); l6 = QVBoxLayout(p6)
        l6.addWidget(QLabel("Optional: create an operator account (leave blank to skip)"))
        form6 = QFormLayout()
        self.new_user = QLineEdit(); self.new_full = QLineEdit()
        self.new_pass = QLineEdit(); self.new_pass.setEchoMode(QLineEdit.Password)
        self.new_role = QComboBox(); self.new_role.addItems(["Operator", "Admin", "Cashier", "Technician"])
        form6.addRow("Username", self.new_user)
        form6.addRow("Full name", self.new_full)
        form6.addRow("Password", self.new_pass)
        form6.addRow("Role", self.new_role)
        l6.addLayout(form6)
        l6.addStretch(1)
        self.stack.addWidget(p6)

        # 7 health
        p7 = QWidget(); l7 = QVBoxLayout(p7)
        l7.addWidget(QLabel("Module health — Disabled is neutral, not an error."))
        self.health_view = QPlainTextEdit(); self.health_view.setReadOnly(True)
        l7.addWidget(self.health_view)
        refresh = QPushButton("Refresh health")
        refresh.clicked.connect(self._load)
        l7.addWidget(refresh)
        l7.addStretch(1)
        self.stack.addWidget(p7)

        # 8 activate
        p8 = QWidget(); l8 = QVBoxLayout(p8)
        self.ready = QLabel("Ready to activate this deployment.")
        self.ready.setWordWrap(True)
        self.ready.setStyleSheet("font-size:16px;font-weight:600")
        l8.addWidget(self.ready)
        l8.addStretch(1)
        self.stack.addWidget(p8)

        nav = QHBoxLayout()
        self.back_btn = QPushButton("Back"); self.back_btn.clicked.connect(self._back)
        self.skip_btn = QPushButton("Skip step"); self.skip_btn.setObjectName("secondary"); self.skip_btn.clicked.connect(lambda: self._next(skip=True))
        self.next_btn = QPushButton("Continue"); self.next_btn.clicked.connect(lambda: self._next(skip=False))
        self.act_btn = QPushButton("Activate deployment"); self.act_btn.clicked.connect(self._activate)
        nav.addWidget(self.back_btn); nav.addStretch(); nav.addWidget(self.skip_btn); nav.addWidget(self.next_btn); nav.addWidget(self.act_btn)
        root.addLayout(nav)
        self.err = QLabel(""); self.err.setStyleSheet(f"color:{state_colour('bad')}"); self.err.setWordWrap(True)
        root.addWidget(self.err)
        QTimer.singleShot(0, self._load)

    def _discover(self):
        self.hw_info.setPlainText("Searching the LAN for cameras… (up to 45 s)")
        def done(data):
            cams = data.get("cameras") if isinstance(data, dict) else data
            n = len(cams) if isinstance(cams, list) else 0
            self.hw_info.setPlainText(f"{n} camera(s) found.\nOpen Devices to add and connect them.")
        run_task(self, lambda: api.runtime_client().get("/cameras/discover?scan_lan=true", timeout=45), done,
                 buttons=self.disc_btn, busy_text="Searching…", on_error=lambda message, _e: self.hw_info.setPlainText(message))

    def _load(self):
        self.err.setText("")
        run_task(self, lambda: api.get("/onboarding/status"), self._apply_status,
                 on_error=lambda message, _e: self.err.setText(message))

    def _apply_status(self, status):
        try:
            self._status = status or {}
            self._step = max(1, min(int(self._status.get("step") or 1), 8))
            uc = self._status.get("use_case")
            if uc:
                idx = self.use_case.findData(uc)
                if idx >= 0:
                    self.use_case.setCurrentIndex(idx)
            # The saved site settings are the truth; the topology row only
            # fills what they lack (it never carried the language).
            site = {**((self._status.get("topology") or {}).get("site") or {}),
                    **(self._status.get("site_policy") or {})}
            if site.get("name"):
                self.site_name.setText(site["name"])
            if site.get("timezone"):
                self.site_tz.setText(site["timezone"])
            if site.get("currency"):
                idx = self.site_cur.findData(site["currency"])
                if idx < 0:
                    self.site_cur.addItem(str(site["currency"]), site["currency"])
                    idx = self.site_cur.findData(site["currency"])
                if idx >= 0:
                    self.site_cur.setCurrentIndex(idx)
            if site.get("language"):
                idx = self.site_lang.findData(site["language"])
                if idx >= 0:
                    self.site_lang.setCurrentIndex(idx)
            self.mod_list.clear()
            for row in self._status.get("optional_module_choices") or []:
                item = QListWidgetItem(f"{row.get('label')} — {row.get('description', '')}")
                item.setData(Qt.ItemDataRole.UserRole, row.get("id"))
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if row.get("enabled") else Qt.CheckState.Unchecked)
                self.mod_list.addItem(item)
            comps = ((self._status.get("health") or {}).get("components") or {})
            lines = [f"{k}: {v.get('state', '—')}" for k, v in comps.items()]
            self.health_view.setPlainText("\n".join(lines) or "No health data.")
            enabled = self._status.get("enabled_modules") or []
            self.ready.setText(
                f"Profile {self._status.get('profile') or '—'} · {len(enabled)} modules enabled.\n"
                + ", ".join(enabled)
            )
            counts = self._status.get("counts") or {}
            self.hw_info.setPlainText(
                f"Cameras: {counts.get('cameras', 0)} · Gates: {counts.get('gates', 0)} · Lanes: {counts.get('lanes', 0)}"
            )
            self._show_step()
        except Exception as e:
            self.err.setText(str(e))

    def _show_step(self):
        self.stack.setCurrentIndex(self._step - 1)
        self.step_label.setText(f"Step {self._step} of 8")
        self.back_btn.setEnabled(self._step > 1)
        self.skip_btn.setVisible(self._step not in (1, 8))
        self.next_btn.setVisible(self._step < 8)
        self.act_btn.setVisible(self._step >= 8)

    def _payload(self, next_step, *, activate=False, skip=False):
        body = {
            "step": next_step,
            "use_case": self.use_case.currentData(),
            "activate": activate,
            "skip": skip,
        }
        if self._step == 2 and not skip:
            body["site"] = {
                "name": self.site_name.text().strip(),
                "timezone": self.site_tz.text().strip() or "UTC",
                "currency": self.site_cur.currentData() or "USD",
                "language": self.site_lang.currentData() or "en",
                "locale": self.site_lang.currentData() or "en",
            }
            preset = self.topo_preset.currentData()
            if preset != "keep":
                body["topology"] = {"preset": preset}
        if self._step == 3 and not skip:
            body["hardware"] = {"reviewed": True}
        if self._step == 4 and not skip:
            body["recognition_mode"] = self.rec_mode.currentData()
        if self._step == 5 and not skip:
            selected = []
            for i in range(self.mod_list.count()):
                item = self.mod_list.item(i)
                if item.checkState() == Qt.CheckState.Checked:
                    selected.append(item.data(Qt.ItemDataRole.UserRole))
            body["optional_modules"] = selected
        if self._step == 6 and not skip:
            u = self.new_user.text().strip()
            p = self.new_pass.text()
            if u and p:
                body["user"] = {
                    "username": u,
                    "password": p,
                    "full_name": self.new_full.text().strip() or u,
                    "role": self.new_role.currentText(),
                }
        if self._step == 7:
            body["health_ok"] = True
        return body

    def _back(self):
        self._step = max(1, self._step - 1)
        self._show_step()

    def _next(self, skip=False):
        self.err.setText("")
        nxt = min(8, self._step + 1)
        payload = self._payload(nxt, skip=skip)
        def done(_r):
            self._step = nxt
            self._load()
        run_task(self, lambda: api.post("/onboarding/step", payload), done,
                 buttons=(self.next_btn, self.skip_btn, self.back_btn), busy_text=None,
                 on_error=lambda message, _e: self.err.setText(message))

    def _activate(self):
        self.err.setText("")
        payload = self._payload(8, activate=True)
        def done(_r):
            say(self, "Activated", "Deployment activated. Restart navigation by signing out and back in if needed.")
            self._load()
        run_task(self, lambda: api.post("/onboarding/step", payload), done, buttons=self.act_btn, busy_text="Activating…",
                 on_error=lambda message, _e: self.err.setText(message))

NETWORK_PRINTER = "::network"      # not a possible Windows printer name


def ai_opinion(review) -> str:
    """What the AI said about one car, in a few words."""
    if not isinstance(review, dict) or not review:
        return ""
    if review.get("error"):
        return f"No answer: {review['error']}"
    if review.get("verdict") == "unreadable" or not review.get("plate_candidate"):
        return "Could not read it"
    return f"{review['plate_candidate']} · {'agrees' if review.get('verdict') == 'supporting' else 'reads it differently'}"


class PlateEnginePage(QWidget):
    """Recent plate reads. Engine files stay in the technician view."""
    PAGE, MOST = 50, 100            # the server answers with 100 at most

    def __init__(self):
        super().__init__()
        root = QVBoxLayout(self)
        title = QLabel("Detections")
        title.setStyleSheet("font-size:24px;font-weight:700")
        root.addWidget(title)
        intro = QLabel("Recent plate reads from this site. Camera and model details stay in Hardware Lab.")
        intro.setWordWrap(True)
        intro.setObjectName("muted")
        root.addWidget(intro)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Time", "Plate", "Camera", "Lane", "Confidence", "AI second opinion"])
        configure_table(self.table)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemSelectionChanged.connect(self._ai_button)
        self._rows = []
        self.limit = self.PAGE
        self.fresh = FreshnessLabel(amber=300, red=3600)
        self.panel = StatePanel(self.table, what="Detections", freshness=self.fresh)
        root.addWidget(self.panel, 1)
        self.more_btn = QPushButton("Load older reads"); self.more_btn.setObjectName("secondary"); self.more_btn.clicked.connect(self.load_more)
        self.more_btn.hide()
        root.addWidget(self.more_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.card = QLabel("")
        self.card.setWordWrap(True)
        self.card.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # Engine files and model folders are for technicians, folded away by
        # default: shown, they took half the page from the list of reads.
        self.card.setVisible(False)
        root.addWidget(self.card)
        row = QHBoxLayout()
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.load); self.refresh_btn = refresh
        self.details_toggle = QPushButton("Show engine details")
        self.details_toggle.setObjectName("secondary")
        self.details_toggle.setCheckable(True)
        self.details_toggle.toggled.connect(self.card.setVisible)
        self.details_toggle.toggled.connect(
            lambda on: self.details_toggle.setText("Hide engine details" if on else "Show engine details"))
        self.details_toggle.setVisible(is_technician())
        row.addWidget(self.details_toggle)
        pack = QPushButton("Apply model pack…"); self.pack_btn = pack
        pack.setObjectName("secondary")
        pack.clicked.connect(self.apply_pack)
        pack.setVisible(is_technician())
        row.addWidget(refresh)
        self.ask_btn = QPushButton("Ask the AI"); self.ask_btn.setObjectName("secondary")
        self.ask_btn.setToolTip("Sends the photo of the selected car to the AI and shows what it reads. "
                                "Set up under Settings → Integrations. The plate and the barrier never change by it.")
        self.ask_btn.clicked.connect(self.ask_ai); self.ask_btn.setVisible(api.can("cameras.connect")); self.ask_btn.setEnabled(False)
        row.addWidget(self.ask_btn)
        row.addWidget(pack)
        row.addWidget(self.fresh)
        row.addStretch()
        root.addLayout(row)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

    def showEvent(self, event):
        super().showEvent(event)
        self.load()

    def load(self):
        technician = is_technician()
        def fetch():
            rows = api.get(f"/captures?limit={self.limit}") or []
            engine = None
            if technician:
                try:
                    engine = api.get("/recognition/engine")
                except Exception as exc:
                    engine = {"_error": friendly_error(exc)}
            return rows, engine
        self.panel.read(self, fetch, lambda pair: self._show(*pair), self.load, buttons=(self.refresh_btn, self.more_btn))

    def load_more(self):
        self.limit = min(self.limit + self.PAGE, self.MOST)
        self.load()

    def _ai_button(self):
        self.ask_btn.setEnabled(0 <= self.table.currentRow() < len(self._rows))

    def ask_ai(self):
        index = self.table.currentRow()
        if not 0 <= index < len(self._rows):
            return
        capture = self._rows[index]["id"]
        self.status.setText("Asking the AI…")
        def done(result):
            self.status.setText("AI second opinion: " + ai_opinion((result or {}).get("review") or result))
            for r, row in enumerate(self._rows):
                if row.get("id") == capture:
                    row["ai_review"] = (result or {}).get("review") or result
                    self.table.setItem(r, 5, QTableWidgetItem(ai_opinion(row["ai_review"])))
        run_task(self, lambda: api.post(f"/ai/review/{capture}", {}, timeout=60), done, buttons=self.ask_btn, busy_text="Asking…",
                 on_error=lambda message, _e: self.status.setText(message))

    def _show(self, rows, data):
        rows = rows or []
        self._rows = rows
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            conf = row.get("confidence")
            pct = ""
            if conf is not None:
                pct = f"{int(round(float(conf) * 100 if float(conf) <= 1 else float(conf)))}%"
            vals = [
                site_when(row.get("created_at"), empty=""),
                row.get("plate") or "—",
                row.get("camera_id") if row.get("camera_id") is not None else "—",
                row.get("lane_direction") or "—",
                pct or "—",
                ai_opinion(row.get("ai_review")),
            ]
            for c, val in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(str(val)))
        self.panel.show_rows(rows, "No detections yet. Detected vehicles will appear here automatically.")
        self.more_btn.setVisible(len(rows) >= self.limit and self.limit < self.MOST)
        if not is_technician():
            self.status.setText("")
        if not is_technician() or data is None:
            return
        if "_error" in data:
            self.card.setText(data["_error"])
            return
        models = data.get("models") or {}
        training = data.get("training") or {}
        engines = ", ".join(row.get("id", "") for row in (data.get("engines") or []))
        lines = [
            f"Engine: {data.get('display_name')} ({data.get('id')}) {data.get('version')}",
            f"Installed: {'yes' if data.get('installed') else 'no'}    Loaded: {'yes' if data.get('loaded') else 'no'}",
            f"Country: {data.get('country')}    Contrast: {data.get('contrast_sensitivity')}",
            f"Detector: {models.get('detector_file')} ({'ready' if models.get('detector_ready') else 'missing'})",
            f"OCR: {models.get('ocr_file')} ({'ready' if models.get('ocr_ready') else 'missing'})",
            f"Model folder: {models.get('bundled_dir') or 'not installed'}",
            f"Registered engines: {engines or data.get('id')}",
            f"Corrections saved for retraining: {training.get('corrections', 0)}",
            str(training.get("retrain") or ""),
        ]
        self.card.setText("\n".join(lines))
        self.status.setText("Technician recognition details are below the detection list.")

    def apply_pack(self):
        folder = QFileDialog.getExistingDirectory(self, "Model pack folder")
        if not folder:
            return
        self.status.setText("Installing model pack…")
        def done(result):
            self.status.setText(f"Installed to {(result or {}).get('installed_to')}. The next car uses the new weights.")
            self.load()
        run_task(self, lambda: api.post("/recognition/model-pack", {"directory": folder}, timeout=60), done,
                 buttons=self.pack_btn, busy_text="Installing…", on_error=lambda message, _e: self.status.setText(message))

class SettingsPage(QWidget):
    """Every site setting in one place, in tabs.

    Each tab loads in the background the first time the page is shown and
    each Save button shows "Saving…" until the Site Server answers, then a
    plain result or a plain error ("Can't reach the Site Server" vs "the
    Site Server refused: …").
    """

    def __init__(self, window):
        super().__init__(); self.window=window; l=QVBoxLayout(self)
        head=QHBoxLayout(); title=QLabel("Settings"); title.setStyleSheet("font-size:24px;font-weight:700"); head.addWidget(title)
        head.addStretch(1); self.help_all=all_help_button(self); head.addWidget(self.help_all); l.addLayout(head)
        self.tabs=QTabWidget(); l.addWidget(self.tabs, 1)
        manage=api.can("settings.manage")
        self._build_general(window, manage)
        if api.can("simulation.run"):
            self._build_parking()
        if api.nav_page("fees") or api.can("fees.view") or api.can("fees.manage"):
            # Tariffs & Schedules moved here from its own page.
            self.tariffs=Fees()
            self.tabs.addTab(self._scroll(self.tariffs), "Tariffs")
        if api.can("cameras.view") or api.can("cameras.manage"):
            self._build_calibration()
        if manage:
            self._build_tickets()
            self._build_recognition()
            self._build_integrations()
            self.kiosk_site=KioskSitePage(); self.tabs.addTab(self._scroll(self.kiosk_site), "Kiosks")
            self._build_admin_tools()
            self.advanced=ControlCenter("advanced"); self.tabs.addTab(self.advanced, "Advanced")
            self._build_developer()

    # ------------------------------------------------------------ helpers --
    @staticmethod
    def _scroll(widget):
        area=QScrollArea(); area.setWidgetResizable(True); area.setFrameShape(QFrame.Shape.NoFrame); area.setWidget(widget)
        return area
    def _form(self, page, name, what):
        """A tab with settings to change. Not shown until they were read: blank fields saved over the real ones would be lost."""
        panel=StatePanel(page, what=what, form=True); setattr(self, name, panel)
        return self._scroll(panel)

    @staticmethod
    def _note(text):
        label=QLabel(text); label.setWordWrap(True); label.setObjectName("muted"); return label

    @staticmethod
    def _status_label():
        label=QLabel(""); label.setWordWrap(True); label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    @staticmethod
    def _set_combo(combo, value):
        value=str(value if value is not None else "")
        idx=combo.findData(value)
        if idx<0: idx=combo.findText(value)
        if idx<0 and value and combo.isEditable():
            combo.setEditText(value); return
        if idx<0 and value:
            combo.addItem(value, value); idx=combo.findData(value)
        if idx>=0: combo.setCurrentIndex(idx)

    # ------------------------------------------------------------- general --
    def _build_general(self, window, manage):
        page=QWidget(); v=QVBoxLayout(page)
        form=QFormLayout()
        combo=QComboBox(); combo.addItems(APPEARANCES); combo.setCurrentText(window.appearance)
        combo.currentTextChanged.connect(self.change)
        window.appearanceChanged.connect(lambda name: self._sync_appearance(combo, name))
        form.addRow("Appearance (this computer)", combo)
        self.accent=QComboBox(); self.accent.addItems(list(ACCENTS)); self.accent.setCurrentText(getattr(window, "accent", ""))
        self.accent.setToolTip("The highlight colour of the Cyber appearance")
        self.accent.setEnabled(window.appearance == CYBER)
        self.accent.currentTextChanged.connect(lambda name: window.apply_accent(name))
        window.appearanceChanged.connect(lambda name: self.accent.setEnabled(name == CYBER))
        form.addRow("Highlight colour (Cyber)", self.accent)
        self.site_name=QLineEdit(); self.site_name.setPlaceholderText("Main car park")
        self.timezone=QLineEdit(); self.timezone.setPlaceholderText("Africa/Dar_es_Salaam")
        self.currency=QLineEdit(); self.currency.setPlaceholderText("TZS"); self.currency.setMaxLength(8)
        self.currency_precision=QSpinBox(); self.currency_precision.setRange(0, 4)
        # Names on screen, the same codes saved. Only languages the driver
        # screens are translated into: Arabic, French and Portuguese were
        # offered here but showed English everywhere.
        self.language=QComboBox()
        for code, name in DRIVER_LANGUAGES:
            self.language.addItem(name, code)
        self.language.setToolTip("The language drivers see on the pay page and the payment kiosk. "
                                 "Ticket wording is set under Tickets. Computers set to follow the site show their screens in it too "
                                 "(View › Language).")
        from app.domain.site import DATE_FORMATS, TIME_FORMATS
        self.date_format=QComboBox(); self.time_format=QComboBox()
        for box, formats in ((self.date_format, DATE_FORMATS), (self.time_format, TIME_FORMATS)):
            for code in formats:
                box.addItem(code, code)
        self.plate_validation=QComboBox()
        for code, name in (("NONE", "Any plate"), ("TZ", "Tanzania"), ("KE", "Kenya"), ("ZA", "South Africa"), ("AE", "United Arab Emirates")):
            self.plate_validation.addItem(f"{code} · {name}", code)
        self.public_base_url=QLineEdit(); self.public_base_url.setPlaceholderText("http://smartpark-server:8760")
        self.support_contacts=QLineEdit(); self.support_contacts.setPlaceholderText("Phone or e-mail shown on the driver's payment page")
        form.addRow("Site name", self.site_name)
        form.addRow("Timezone (IANA)", self.timezone)
        form.addRow("Currency (ISO 4217)", self.currency)
        form.addRow("Decimal places in money", self.currency_precision)
        form.addRow("Language for drivers", self.language)
        form.addRow("Date format", self.date_format)
        form.addRow("Time format", self.time_format)
        form.addRow("Plate validation", self.plate_validation)
        form.addRow("Public receipt URL (QR scans)", self.public_base_url)
        form.addRow("Support contact", self.support_contacts)
        self.capacity=QSpinBox(); self.capacity.setRange(0, 100_000); self.capacity.setSpecialValueText("Not set")
        self.long_stay=QSpinBox(); self.long_stay.setRange(1, 720); self.long_stay.setSuffix(" h"); self.long_stay.setValue(24)
        form.addRow("Parking spaces", self.capacity)
        form.addRow("Long stay after", self.long_stay)
        add_help(form, SETTINGS_HELP["site"])
        v.addLayout(form)
        self.site_save=QPushButton("Save site settings"); self.site_save.clicked.connect(self.save_site)
        self.site_reload=QPushButton("Reload"); self.site_reload.setObjectName("secondary"); self.site_reload.clicked.connect(self.load_site)
        row=QHBoxLayout(); row.addWidget(self.site_save); row.addWidget(self.site_reload); row.addStretch(); v.addLayout(row)
        if not (manage or api.can("simulation.run")):
            # settings.view users can correct the site clock/display locale,
            # but cannot change fee currency, plate policy, or public QR host.
            for field in (self.site_name, self.currency, self.currency_precision, self.plate_validation,
                          self.public_base_url, self.support_contacts, self.capacity, self.long_stay):
                field.setEnabled(False)
            self.timezone.setPlaceholderText("Africa/Dar_es_Salaam or UTC")
        self.site_status=self._status_label(); v.addWidget(self.site_status)
        v.addStretch()
        self.tabs.addTab(self._form(page, "site_panel", "Site"), "Site")

    # ------------------------------------------------------------- parking --
    def _build_parking(self):
        page=QWidget(); v=QVBoxLayout(page)
        v.addWidget(self._note("Parking rules. Live lanes and simulation share these."))
        self.policy=QComboBox()
        for value, label in (("REQUIRE_TAKEN_BEFORE_OPEN", "Print, wait until the driver takes it, then open"),
                             ("PRINT_AND_OPEN", "Print and open at once"),
                             ("PRINT_OPTIONAL", "Print if the printer works; open anyway"),
                             ("OFF", "No entry receipt")):
            self.policy.addItem(label, value)
        self.pay=QCheckBox("Exit stays closed until the visit is paid")
        self.kiosk_cash=QCheckBox("Payment kiosks may take cash")
        self.kiosk_cash.setToolTip("Off: kiosks offer mobile money only and the cash button is hidden.")
        self.grace=QSpinBox(); self.grace.setRange(0, 7200); self.grace.setSuffix(" s"); self.grace.setSingleStep(60)
        self.grace.setToolTip("After paying, the driver has this long to reach the exit before more time is charged.")
        self.passage=QSpinBox(); self.passage.setRange(0, 3600); self.passage.setSuffix(" s")
        self.passage.setToolTip("How long a lane waits for the car to pass the open barrier before it gives up.")
        self.stranded=QSpinBox(); self.stranded.setRange(0, 1440); self.stranded.setSuffix(" min")
        self.stranded.setToolTip("An entry that never completed is cleared after this many minutes (0 = never).")
        self.prompt=QLineEdit(); self.prompt.setMaxLength(120); self.prompt.setPlaceholderText("PAY {amount} {currency}")
        self.printer=QComboBox(); self.printer.setEditable(False)
        pf=QFormLayout()
        pf.addRow("Entry receipt", self.policy)
        pf.addRow("", self.pay)
        pf.addRow("", self.kiosk_cash)
        pf.addRow("Time to leave after paying", self.grace)
        pf.addRow("Wait for car to pass barrier", self.passage)
        pf.addRow("Clear unfinished entries after", self.stranded)
        pf.addRow("Text on the exit display", self.prompt)
        chooser=QWidget(); line=QHBoxLayout(chooser); line.setContentsMargins(0, 0, 0, 0); line.addWidget(self.printer, 1)
        self.printer_again=QPushButton("Look again"); self.printer_again.setObjectName("secondary"); self.printer_again.clicked.connect(self.find_printers)
        line.addWidget(self.printer_again)
        pf.addRow("Ticket and receipt printer", chooser)
        self.printer_note=self._note(""); pf.addRow("", self.printer_note)
        self.taken_note=QLabel("—"); self.taken_note.setWordWrap(True); self.taken_note.setMinimumWidth(420); pf.addRow("Ticket-taken signal", self.taken_note)
        self.ticket_left=QSpinBox(); self.ticket_left.setRange(0, 600); self.ticket_left.setSuffix(" s")
        self.ticket_left.setToolTip("Sound the alert when a ticket hangs in the printer this long (0 = never).")
        pf.addRow("Alert when a ticket is not taken after", self.ticket_left)
        self.paper_low=QCheckBox("Alert when the paper is almost finished"); pf.addRow("", self.paper_low)
        self._taken={}; self._taken_printer=None
        self.taken_timer=QTimer(self); self.taken_timer.setInterval(700); self.taken_timer.timeout.connect(self._ask_test_ticket)
        self.printer.currentIndexChanged.connect(lambda _index: self._show_taken())
        add_help(pf, SETTINGS_HELP["parking"])
        v.addLayout(pf)
        self.park_fixed=self._note(""); self.park_fixed.hide(); v.addWidget(self.park_fixed)
        row=QHBoxLayout()
        self.park_save=QPushButton("Save parking rules"); self.park_save.clicked.connect(self.save_parking)
        self.park_test=QPushButton("Print test ticket"); self.park_test.setObjectName("secondary"); self.park_test.clicked.connect(self.test_printer)
        row.addWidget(self.park_save); row.addWidget(self.park_test); row.addStretch(); v.addLayout(row)
        self.park_status=self._status_label(); v.addWidget(self.park_status)
        v.addStretch()
        self.tabs.addTab(self._form(page, "park_panel", "Parking rules"), "Parking rules")

    # ------------------------------------------------------------ tickets --
    def _build_tickets(self):
        """Settings → Tickets: what the printed entry ticket looks like."""
        page=QWidget(); v=QVBoxLayout(page)
        v.addWidget(self._note(
            "How the entry ticket looks on paper. The site name comes from the Site tab. "
            "Preview shows your changes before you save; Print test ticket (Parking rules) prints one."))
        self.ticket_language=QComboBox()
        for code, name in (("both", "English and Kiswahili"), ("sw", "Kiswahili"), ("en", "English")):
            self.ticket_language.addItem(name, code)
        self.ticket_paper=QComboBox()
        for mm, name in ((80, "80 mm roll (48 characters a line)"), (58, "58 mm roll (32 characters a line)")):
            self.ticket_paper.addItem(name, mm)
        self.ticket_size=QComboBox()
        for size, name in (("small", "Small"), ("large", "Large")):
            self.ticket_size.addItem(name, size)
        self.ticket_header=QPlainTextEdit(); self.ticket_header.setFixedHeight(72)
        self.ticket_header.setPlaceholderText("Up to 3 lines under the site name, e.g.\nPlot 12, Ohio Street\nTIN 123-456-789")
        self.ticket_footer=QPlainTextEdit(); self.ticket_footer.setFixedHeight(72)
        self.ticket_footer.setPlaceholderText("Up to 3 lines at the bottom, e.g.\nThank you · Asante\nLost ticket: TZS 10,000")
        self.ticket_cut=QSpinBox(); self.ticket_cut.setRange(5, 80); self.ticket_cut.setSingleStep(5); self.ticket_cut.setValue(30); self.ticket_cut.setSuffix(" mm")
        self.ticket_help=QLineEdit(); self.ticket_help.setPlaceholderText("0712 345 678"); self.ticket_help.setMaxLength(24)
        self.ticket_show_rate=QCheckBox("Show the parking rate")
        self.ticket_show_gate=QCheckBox("Show the entry gate")
        self.ticket_show_reference=QCheckBox("Show the ticket reference (for typing at the kiosk)")
        self.ticket_show_exit=QCheckBox("Show the \"scan it at the exit\" line")
        form=QFormLayout()
        form.addRow("Language", self.ticket_language)
        form.addRow("Paper", self.ticket_paper)
        form.addRow("Ticket size", self.ticket_size)
        form.addRow("Blank paper before the cut", self.ticket_cut)
        form.addRow("Lines under the name", self.ticket_header)
        form.addRow("Lines at the bottom", self.ticket_footer)
        form.addRow("Help phone", self.ticket_help)
        for box in (self.ticket_show_rate, self.ticket_show_gate, self.ticket_show_reference, self.ticket_show_exit):
            form.addRow("", box)
        add_help(form, SETTINGS_HELP["tickets"])
        v.addLayout(form)
        row=QHBoxLayout()
        self.ticket_save=QPushButton("Save ticket settings"); self.ticket_save.clicked.connect(self.save_tickets)
        self.ticket_preview=QPushButton("Preview"); self.ticket_preview.setObjectName("secondary"); self.ticket_preview.clicked.connect(self.preview_ticket)
        self.ticket_reload=QPushButton("Reload"); self.ticket_reload.setObjectName("secondary"); self.ticket_reload.clicked.connect(self.load_tickets)
        row.addWidget(self.ticket_save); row.addWidget(self.ticket_preview); row.addWidget(self.ticket_reload); row.addStretch(); v.addLayout(row)
        self.ticket_status=self._status_label(); v.addWidget(self.ticket_status)
        v.addStretch()
        self.tabs.addTab(self._form(page, "ticket_panel", "Tickets"), "Tickets")

    def load_tickets(self):
        self.ticket_panel.read(self, lambda: api.get("/settings/ticket"), self._show_tickets, self.load_tickets,
                               buttons=getattr(self, "ticket_reload", None))

    def _show_tickets(self, data):
        data=data or {}
        SettingsPage._set_combo(self.ticket_language, data.get("language") or "both")
        idx=self.ticket_paper.findData(int(data.get("paper_width_mm") or 80))
        if idx>=0: self.ticket_paper.setCurrentIndex(idx)
        self.ticket_header.setPlainText("\n".join(data.get("header_lines") or []))
        self.ticket_footer.setPlainText("\n".join(data.get("footer_lines") or []))
        self.ticket_help.setText(str(data.get("help_phone") or ""))
        self.ticket_cut.setEnabled("cut_feed_mm" in data)       # an older Site Server has no such setting and refuses it
        self.ticket_size.setEnabled("ticket_size" in data)
        SettingsPage._set_combo(self.ticket_size, data.get("ticket_size") or "small")
        self.ticket_cut.setValue(int(data.get("cut_feed_mm") or 30))
        self.ticket_show_rate.setChecked(bool(data.get("show_rate", True)))
        self.ticket_show_gate.setChecked(bool(data.get("show_gate", True)))
        self.ticket_show_reference.setChecked(bool(data.get("show_reference", True)))
        self.ticket_show_exit.setChecked(bool(data.get("show_exit_note", True)))
        self.ticket_status.setText(f"Tickets print as \"{data.get('site_name') or 'the site name'}\".")

    def _ticket_payload(self):
        lines=lambda box: [line.strip() for line in box.toPlainText().splitlines() if line.strip()]
        return {
            "language": self.ticket_language.currentData() or "both",
            "paper_width_mm": int(self.ticket_paper.currentData() or 80),
            "header_lines": lines(self.ticket_header),
            "footer_lines": lines(self.ticket_footer),
            "help_phone": self.ticket_help.text().strip(),
            **({"ticket_size": self.ticket_size.currentData()} if self.ticket_size.isEnabled() else {}),
            **({"cut_feed_mm": self.ticket_cut.value()} if self.ticket_cut.isEnabled() else {}),
            "show_rate": self.ticket_show_rate.isChecked(),
            "show_gate": self.ticket_show_gate.isChecked(),
            "show_reference": self.ticket_show_reference.isChecked(),
            "show_exit_note": self.ticket_show_exit.isChecked(),
        }

    def save_tickets(self):
        payload=self._ticket_payload()
        self.ticket_status.setText("Saving…")
        def done(saved):
            SettingsPage._show_tickets(self, saved)
            show_status(self, "Ticket settings saved. The next ticket prints this way.")
        run_task(self, lambda: api.patch("/settings/ticket", payload), done,
                 buttons=getattr(self, "ticket_save", None), busy_text="Saving…",
                 on_error=lambda message, _e: self.ticket_status.setText(message))

    def preview_ticket(self):
        """Render the unsaved settings on the Site Server and open the sample in the browser."""
        payload=self._ticket_payload()
        def fetch():
            import tempfile
            page=api.post_text("/settings/ticket/preview", payload)
            path=Path(tempfile.gettempdir())/"zirp-ticket-preview.html"
            path.write_text(page, encoding="utf-8")
            return str(path)
        def opened(path):
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
            self.ticket_status.setText("Preview opened in your browser (sample plate, not saved).")
        run_task(self, fetch, opened, buttons=getattr(self, "ticket_preview", None), busy_text="Rendering…",
                 on_error=lambda message, _e: self.ticket_status.setText(message))

    # ------------------------------------------------------ calibration --
    def _build_calibration(self):
        """Each camera's capture calibration. The Live Gates view shows it; edits happen here."""
        page=QWidget(); v=QVBoxLayout(page)
        v.addWidget(self._note("Where and how close each camera reads plates. Every camera is calibrated on its own. "
                               "A car is read only when its plate meets that camera's calibration. "
                               "The Live Gates view shows the zone and plate boxes; change them here."))
        self.cal_table=QTableWidget(0, 5)
        self.cal_table.setHorizontalHeaderLabels(["Camera", "Direction", "Gate", "Calibration", "Test mode"])
        configure_table(self.cal_table)
        self.cal_table.itemDoubleClicked.connect(lambda *_: self.open_calibration())
        self.cal_panel=StatePanel(self.cal_table, what="Camera calibration", loading="Loading cameras…"); v.addWidget(self.cal_panel, 1)
        row=QHBoxLayout()
        self.cal_open=QPushButton("Calibrate selected camera…"); self.cal_open.clicked.connect(self.open_calibration)
        self.cal_reload=QPushButton("Reload"); self.cal_reload.setObjectName("secondary"); self.cal_reload.clicked.connect(self.load_calibration)
        row.addWidget(self.cal_open); row.addWidget(self.cal_reload); row.addStretch(); v.addLayout(row)
        self.cal_status=self._status_label(); v.addWidget(self.cal_status)
        self._cal_cameras=[]
        self.tabs.addTab(page, "Camera calibration")

    def load_calibration(self):
        def fetch():
            runtime=api.runtime_client() if hasattr(api, "runtime_client") else api
            cameras=runtime.get("/cameras") or []
            rows=[]
            for cam in cameras:
                try:
                    data=runtime.get(f"/cameras/{cam['id']}/calibration", timeout=6)
                except Exception as exc:
                    data={"not_read": friendly_error(exc)}      # that row says so; the other cameras are still worth showing
                rows.append((cam, data or {}))
            return rows
        self.cal_panel.read(self, fetch, self._show_calibration, self.load_calibration, buttons=self.cal_reload)

    def _show_calibration(self, rows):
        self._cal_cameras=[cam for cam, _ in rows]
        self.cal_table.setRowCount(len(rows))
        uncalibrated=0
        problems=[]
        for r, (cam, data) in enumerate(rows):
            cfg=data.get("calibration") or {}
            test=data.get("test_mode") or {}
            state=f"Calibrated · version {cfg.get('version')}" if cfg.get("enabled") else "Not calibrated (reads the whole picture)"
            if data.get("not_read"):
                state="Not known: this camera's calibration could not be read"
                problems.append(f"{cam.get('name') or cam.get('id')}: {screen_language.tr(data['not_read'])}")
            else:
                uncalibrated += 0 if cfg.get("enabled") else 1
            name=cam.get("name") or f"Camera {cam.get('id')}"
            notes=list(cfg.get("ignored") or [])
            if data.get("warning"):
                notes.insert(0, str(data["warning"]))
            if notes:
                state += " · CHECK"
                problems.append(f"{name}: " + " ".join(notes))
            values=[cam.get("name") or f"Camera {cam.get('id')}", str(cam.get("lane_direction") or "").title(),
                    cam.get("gate_name") or "—", state,
                    f"On until {site_clock(test.get('until'))}" if test.get("enabled") else "Off"]
            for c, value in enumerate(values):
                self.cal_table.setItem(r, c, QTableWidgetItem(str(value)))
        self.cal_panel.show_rows(rows, "No cameras yet. Add them under Live Gates, Devices.")
        unread=sum(1 for _cam, data in rows if data.get("not_read"))
        summary=f"{uncalibrated} camera(s) not calibrated yet." if uncalibrated else "All cameras calibrated." if rows and not unread else ""
        if problems:
            summary += "\n" + "\n".join(problems)
        self.cal_status.setText(summary)

    def open_calibration(self):
        row=self.cal_table.currentRow()
        cams=self._cal_cameras
        if not cams:
            self.cal_status.setText("No cameras yet."); return
        cam=cams[row] if 0 <= row < len(cams) else cams[0]
        from app.desktop.calibration import open_calibration
        self._cal_window=open_calibration(cam.get("id"), cameras=cams, parent=self.window,
                                          on_closed=self.load_calibration)

    # -------------------------------------------------------- integrations --
    def _build_integrations(self):
        """One page for every connection to the outside; mobile money's live/test badge stays on top of it."""
        self.money_badge=MoneyBadge()
        self.overview=Overview(lambda key: self.integrations.open_section(key), self.money_badge.show_badge)
        self.access=InternetAccess(self._public_address_saved)
        self.digest=OwnerDigest()
        self.integrations=ControlCenter("integrations", top=self.money_badge, extras=(
            ("overview", "Overview", self._scroll(self.overview)),
            ("payments-setup", "Mobile money", self._build_payments()),
            ("access", "Internet access", self._scroll(self.access)),
            ("alerts", "Alert recipients", self._build_alerts()),
            ("digest", "Owner digest", self._scroll(self.digest))))
        self.tabs.addTab(self.integrations, "Integrations")

    def _public_address_saved(self, address):
        """The Site tab shows the same address: keep it from saving the old one back."""
        self.public_base_url.setText(address); self._public_address=address

    # ------------------------------------------------------------ payments --
    def _build_payments(self):
        page=QWidget(); v=QVBoxLayout(page)
        v.addWidget(self._note("Mobile money is collected through ClickPesa. Keys are stored on the Site Server only; "
                               "saved keys are never shown again. Leave a key field empty to keep the stored key."))
        form=QFormLayout()
        self.mm_provider=QComboBox()
        self.mm_provider.addItem("Off — no payment by phone or bank", "simulated")
        self.mm_provider.addItem("Test money — nobody is charged, ClickPesa is not used", "test")
        self.mm_provider.addItem("ClickPesa", "clickpesa")
        self.cp_client=QLineEdit(); self.cp_client.setPlaceholderText("ClickPesa client ID")
        self.cp_key=QLineEdit(); self.cp_key.setEchoMode(QLineEdit.EchoMode.Password); self.cp_key.setPlaceholderText("Not set")
        self.cp_checksum=QLineEdit(); self.cp_checksum.setEchoMode(QLineEdit.EchoMode.Password); self.cp_checksum.setPlaceholderText("Not set")
        self.cp_url=QLineEdit(); self.cp_url.setPlaceholderText("https://api.clickpesa.com/third-parties")
        self.cp_live=QCheckBox("Collect real money with ClickPesa")
        self.cp_confirm=QCheckBox("I confirm this site is ready to take real payments")
        self.cp_confirm.setToolTip("ClickPesa has no test mode. Both boxes must be ticked before any real collection.")
        form.addRow("Mobile money", self.mm_provider)
        form.addRow("Client ID", self.cp_client)
        form.addRow("API key", self.cp_key)
        form.addRow("Checksum key (webhooks)", self.cp_checksum)
        form.addRow("ClickPesa address", self.cp_url)
        self.cp_callback=CopyLine("Callback address for ClickPesa", "Set a public address under Internet access first")
        form.addRow("Callback address for ClickPesa", self.cp_callback)
        form.addRow("", self.cp_live)
        form.addRow("", self.cp_confirm)
        self.cp_bank=QCheckBox("Offer bank payment with a control number")
        form.addRow("", self.cp_bank)
        self.mm_test_note=QLabel("With test money the exit opens although nobody pays. Choose ClickPesa before real drivers use this site.")
        self.mm_test_note.setWordWrap(True); self.mm_test_note.setStyleSheet("font-weight:700;color:#dc2626"); self.mm_test_note.hide()
        self.mm_provider.currentIndexChanged.connect(lambda _index: self.mm_test_note.setVisible(self.mm_provider.currentData() == "test"))
        add_help(form, SETTINGS_HELP["payments"])
        v.addWidget(self.mm_test_note); v.addLayout(form)
        row=QHBoxLayout()
        self.pay_save=QPushButton("Save mobile money"); self.pay_save.clicked.connect(self.save_payments)
        self.pay_reload=QPushButton("Reload"); self.pay_reload.setObjectName("secondary"); self.pay_reload.clicked.connect(self.load_payments)
        self.pay_test=QPushButton("Test connection"); self.pay_test.setObjectName("secondary")
        self.pay_test.setToolTip("Signs in to ClickPesa with the saved keys. No money moves and no phone is prompted.")
        self.pay_test.clicked.connect(self.test_payments)
        row.addWidget(self.pay_save); row.addWidget(self.pay_test); row.addWidget(self.pay_reload); row.addStretch(); v.addLayout(row)
        self.pay_status=self._status_label(); v.addWidget(self.pay_status)
        # Step-by-step setup for whoever is not a developer: what is done, what is left.
        self.pay_steps=self._status_label(); self.pay_steps.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.pay_steps)
        v.addStretch()
        return self._form(page, "pay_panel", "Mobile money")

    # -------------------------------------------------------------- alerts --
    def _build_alerts(self):
        page=QWidget(); v=QVBoxLayout(page)
        v.addWidget(self._note("Who is told when a barrier is opened by hand, a free exit happens, or a gate command fails. "
                               "Set up SMS and e-mail in their own sections first."))
        self.al_enabled=QCheckBox("Send alerts")
        self.al_zero=QCheckBox("Also alert on free (zero-fee) exits")
        self.al_failed=QCheckBox("Also alert when a gate command fails")
        for box in (self.al_enabled, self.al_zero, self.al_failed):
            v.addWidget(with_help(box, box.text(), SETTINGS_HELP["alerts"]))
        v.addWidget(with_help(QLabel("Recipients"), "Recipients", SETTINGS_HELP["alerts"]))
        self.al_recipients=RecipientTable(self.test_alert); v.addWidget(self.al_recipients)
        row=QHBoxLayout()
        self.al_save=QPushButton("Save alerts"); self.al_save.clicked.connect(self.save_alerts)
        row.addWidget(self.al_save); row.addStretch(); v.addLayout(row)
        self.al_status=self._status_label(); v.addWidget(self.al_status)
        v.addStretch()
        return self._form(page, "al_panel", "Alerts")

    # --------------------------------------------------------- recognition --
    def _build_recognition(self):
        """Settings that used to be lines in zirp.env. Saved in the site database."""
        from PySide6.QtWidgets import QDoubleSpinBox

        page=QWidget(); v=QVBoxLayout(page)
        v.addWidget(self._note("How the lanes take and read plate pictures. Changes apply within a few seconds "
                               "on every Zirp PC; no restart. The site's plate country is under Site → Plate validation."))
        self.rec_trigger=QComboBox()
        for value, label in (("external", "The camera or another parking system triggers the pictures (Zirp only reads)"),
                             ("zirp", "Zirp triggers the camera when its video sees a car"),
                             ("both", "Both: Zirp triggers, and also reads the camera's own pictures")):
            self.rec_trigger.addItem(label, value)
        self.rec_limit=QCheckBox("Read each car at most twice")
        self.rec_limit.setToolTip("Read once; read a second picture only when the first read is unsure. "
                                  "Fewer reads means fewer chances of a misread.")
        self.rec_confident=QDoubleSpinBox(); self.rec_confident.setRange(0.50, 0.99); self.rec_confident.setSingleStep(0.01); self.rec_confident.setDecimals(2)
        self.rec_confident.setToolTip("A read at or above this is final. Below it, Zirp reads one more picture of the car.")
        self.rec_quiet=QDoubleSpinBox(); self.rec_quiet.setRange(1, 30); self.rec_quiet.setSingleStep(0.5); self.rec_quiet.setDecimals(1); self.rec_quiet.setSuffix(" s")
        self.rec_quiet.setToolTip("After this long without a camera trigger the car has gone; the next trigger is a new car.")
        self.rec_max=QDoubleSpinBox(); self.rec_max.setRange(5, 120); self.rec_max.setSingleStep(5); self.rec_max.setDecimals(0); self.rec_max.setSuffix(" s")
        self.rec_max.setToolTip("A car waiting at the barrier longer than this is read again.")
        self.rec_photo=QComboBox()
        for value, label in (("off", "Don't show the entry photo"), ("blurred", "Show it blurred"), ("full", "Show it as taken")):
            self.rec_photo.addItem(label, value)
        self.rec_motion=QCheckBox("Look for plates only when the picture moves (saves CPU)")
        self.rec_motion.setToolTip("While a lane's picture is still and no plate was seen in the last few seconds, "
                                   "Zirp skips the plate search (it still looks every 2 seconds). "
                                   "Switch off to search every frame.")
        self.rec_region=QCheckBox("Look for plates only inside the camera's own recognition area")
        self.rec_region.setToolTip("Uses the plate area drawn in the camera's configuration tool (OcxConfig). "
                                   "Leave off unless that area covers where cars stop: a close car's plate "
                                   "below it is not read. The camera calibration in Zirp still applies either way.")
        form=QFormLayout()
        form.addRow("Who triggers the pictures", self.rec_trigger)
        form.addRow("", self.rec_limit)
        form.addRow("A read is final from", self.rec_confident)
        form.addRow("Car has left after", self.rec_quiet)
        form.addRow("Read a waiting car again after", self.rec_max)
        form.addRow("Photo on the driver's receipt page", self.rec_photo)
        form.addRow("", self.rec_region)
        form.addRow("", self.rec_motion)
        add_help(form, SETTINGS_HELP["recognition"])
        v.addLayout(form)
        self.rec_limit.toggled.connect(lambda on: [w.setEnabled(on) for w in (self.rec_confident, self.rec_quiet, self.rec_max)])
        v.addWidget(self._note("A loop going high, or the camera reporting a different plate, always starts a new car, "
                               "so a queue is never skipped. Operator reads are never limited."))
        row=QHBoxLayout()
        self.rec_save=QPushButton("Save recognition settings"); self.rec_save.clicked.connect(self.save_recognition)
        row.addWidget(self.rec_save); row.addStretch(); v.addLayout(row)
        self.rec_status=self._status_label(); v.addWidget(self.rec_status)
        v.addStretch()
        self.tabs.addTab(self._form(page, "rec_panel", "Recognition"), "Recognition")

    # ----------------------------------------------------------- developer --
    def _build_developer(self):
        page=QWidget(); v=QVBoxLayout(page)
        v.addWidget(self._note("Switch one subsystem at a time while testing a lane. Physical actions stay off when switched off. "
                               "Individual switches only apply while Developer mode is on."))
        labels=(
            ("developer_mode", "Developer mode"),
            ("logging_enabled", "Detailed logging"),
            ("printing_enabled", "Printing"),
            ("gate_opening_enabled", "Gate opening (any)"),
            ("automatic_gate_opening_enabled", "Automatic gate opening"),
            ("recognition_enabled", "Plate recognition"),
            ("capture_enabled", "Saving captures"),
            ("camera_connections_enabled", "Camera connections"),
            ("destructive_tools_enabled", "Allow deleting test data"),
        )
        self.dev_boxes={}
        for key, label in labels:
            box=QCheckBox(label); self.dev_boxes[key]=box; v.addWidget(with_help(box, label, SETTINGS_HELP["developer"]))
        row=QHBoxLayout()
        self.dev_save=QPushButton("Save developer controls"); self.dev_save.clicked.connect(self.save_developer)
        row.addWidget(self.dev_save); row.addStretch(); v.addLayout(row)
        self.dev_status=self._status_label(); v.addWidget(self.dev_status)
        # Record counts and deleting test captures/sessions (was browser-console only).
        self.dev_data=DeveloperDataBox(); v.addWidget(self.dev_data)
        v.addStretch()
        self.tabs.addTab(self._form(page, "dev_panel", "Developer"), "Developer")

    # ------------------------------------------------- lanes and modules --
    def _build_admin_tools(self):
        # Edge Node lane assignment and module profile (were browser-console only).
        self.admin_tools=AdminToolsPage(on_modules_saved=lambda: show_status(self, "Modules saved."))
        self.tabs.addTab(self._scroll(self.admin_tools), "Lanes && modules")

    def _sync_appearance(self, combo, name):
        previous = combo.blockSignals(True)
        combo.setCurrentText(name)
        combo.blockSignals(previous)

    def showEvent(self, event):
        super().showEvent(event)
        # Headless presentation fixtures intentionally provide only the
        # navigation surface. The real ApiClient exposes ``base_url``;
        # lightweight UI doubles must not turn a render-only test into a
        # network/settings request.
        if not hasattr(api, "base_url"):
            return
        if api.can("settings.view") and not getattr(self, "_loaded", False):
            self._loaded=True
            self.load_site()
            if hasattr(self, "park_save"):
                self.load_parking()
            if hasattr(self, "pay_save"):
                self.load_payments()
            if hasattr(self, "al_save"):
                self.load_alerts()
            if hasattr(self, "ticket_save"):
                self.load_tickets()
            if hasattr(self, "rec_save"):
                self.load_recognition()
            if hasattr(self, "integrations"):
                self.integrations.load(); self.overview.load(); self.access.load(); self.digest.load(); self.advanced.load(); self.kiosk_site.load()
            if hasattr(self, "dev_save"):
                self.load_developer()
                self.dev_data.refresh()
            if hasattr(self, "cal_table"):
                self.load_calibration()

    # ---------------------------------------------------------------- site --
    def load_site(self):
        def fetch():
            return api.get("/settings/site"), api.get("/settings/clock")
        self.site_panel.read(self, fetch, lambda pair: SettingsPage._show_site(self, *pair), lambda: SettingsPage.load_site(self),
                             buttons=getattr(self, "site_reload", None))
    def _show_site(self, data, clock):
        from app.config import settings as _settings
        data=data or {}; clock=clock or {}
        if getattr(self, "site_name", None) is not None:
            self.site_name.setText(str(data.get("name") or ""))
        self.timezone.setText(str(data.get("timezone") or _settings.site_timezone))
        self.currency.setText(str(data.get("currency") or ""))
        self.public_base_url.setText(str(data.get("public_base_url") or ""))
        self._public_address=self.public_base_url.text()
        idx=self.language.findData(str(data.get("language") or "en"))
        if idx>=0: self.language.setCurrentIndex(idx)
        idx=self.plate_validation.findData(str(data.get("plate_validation") or "NONE").upper())
        if idx>=0: self.plate_validation.setCurrentIndex(idx)
        if getattr(self, "currency_precision", None) is not None and data.get("currency_precision") is not None:
            try: self.currency_precision.setValue(int(data.get("currency_precision") or 0))
            except (TypeError, ValueError): pass
        if getattr(self, "date_format", None) is not None and data.get("date_format"):
            SettingsPage._set_combo(self.date_format, data.get("date_format"))
        if getattr(self, "time_format", None) is not None and data.get("time_format"):
            SettingsPage._set_combo(self.time_format, data.get("time_format"))
        if getattr(self, "support_contacts", None) is not None:
            contacts=data.get("support_contacts")
            self.support_contacts.setText(contacts if isinstance(contacts, str) else "")
        if getattr(self, "capacity", None) is not None:
            self.capacity.setValue(int(data.get("capacity") or 0))
            self.long_stay.setValue(int(data.get("long_stay_hours") or 24))
        self.site_status.setText(
            f"Server clock (UTC): {clock.get('server_time_utc', '—')} · "
            f"Site clock ({clock.get('timezone', data.get('timezone') or 'UTC')}): {clock.get('site_time', '—')}"
            + (f"\nCheck the currency: parking is charged in {data['tariff_currency']}, but this page says {data.get('currency')}. "
               "Type the right one and save; the tariff follows."
               if data.get("tariff_currency") and data["tariff_currency"] != data.get("currency") else "")
        )
    def save_site(self):
        from app.config import settings as _settings
        payload={
            "timezone": self.timezone.text().strip() or _settings.site_timezone,
            "language": self.language.currentData() or "en",
        }
        if self.currency.isEnabled():
            payload.update({
                "currency": self.currency.text().strip().upper(),
                "plate_validation": self.plate_validation.currentData() or "NONE",
            })
            address=self.public_base_url.text().strip().rstrip("/")
            if address != getattr(self, "_public_address", None):      # also set under Integrations: send only a change made here
                payload["public_base_url"]=address
            if getattr(self, "site_name", None) is not None and self.site_name.text().strip():
                payload["name"]=self.site_name.text().strip()
            if getattr(self, "currency_precision", None) is not None:
                payload["currency_precision"]=self.currency_precision.value()
            if getattr(self, "support_contacts", None) is not None:
                payload["support_contacts"]=self.support_contacts.text().strip()
            if getattr(self, "capacity", None) is not None:
                payload.update({"capacity": self.capacity.value(), "long_stay_hours": self.long_stay.value()})
        if getattr(self, "date_format", None) is not None:
            payload["date_format"]=self.date_format.currentText().strip()
        if getattr(self, "time_format", None) is not None:
            payload["time_format"]=self.time_format.currentText()
        self.site_status.setText("Saving…")
        def done(saved):
            saved=saved or {}
            self.site_status.setText(f"Saved. Timezone {saved.get('timezone')} · currency {saved.get('currency')}.")
            self._public_address=saved.get("public_base_url", getattr(self, "_public_address", None))
            show_status(self, "Site settings saved.")
        run_task(self, lambda: api.patch("/settings/site", payload), done,
                 buttons=getattr(self, "site_save", None), busy_text="Saving…",
                 on_error=lambda message, _e: self.site_status.setText(message))
    def change(self,text): self.window.apply_theme(text)

    # ------------------------------------------------------------- parking --
    def load_parking(self):
        def fetch():
            data=api.get("/settings/parking")
            try:
                status=api.get("/printers/status", timeout=15)
            except Exception as exc:
                status={"not_read": friendly_error(exc)}        # the rules are still worth showing; the note says what is missing
            return data, status
        self.park_panel.read(self, fetch, lambda pair: self._show_parking(*pair), self.load_parking)
    def _show_parking(self, data, status):
        data=data or {}; status=status or {}
        SettingsPage._set_combo(self.policy, data.get("receipt_policy") or "PRINT_AND_OPEN")
        self.pay.setChecked(bool(data.get("exit_requires_payment")))
        self.kiosk_cash.setChecked(bool(data.get("kiosk_cash_enabled", True)))
        self.grace.setValue(int(data.get("payment_exit_grace_seconds") or 0))
        self.passage.setValue(int(data.get("passage_timeout_seconds") or 0))
        self.stranded.setValue(int(data.get("stranded_entry_minutes") or 0))
        self.prompt.setText(str(data.get("pay_prompt") or ""))
        self.ticket_left.setValue(int(data.get("ticket_left_alert_seconds", 20) or 0))
        self.paper_low.setChecked(bool(data.get("paper_low_alert", True)))
        fixed=data.get("fixed") or []
        self.policy.setEnabled("receipt_policy" not in fixed); self.pay.setEnabled("exit_requires_payment" not in fixed)
        self.park_fixed.setVisible(bool(fixed))
        self.park_fixed.setText("Grey rules are always on at an installed site, so that nobody drives in without a ticket or out without paying. "
                                "Staff can still open a barrier by hand and give the reason.")
        network=str(data.get("printer_adapter") or "").lower() in ("escpos", "network")
        self._taken=status.get("ticket_taken") or {}
        self._taken_printer=(NETWORK_PRINTER if network else str(data.get("printer_name") or status.get("printer_name") or "")) if self._taken else None
        self._show_printers(status, NETWORK_PRINTER if network else str(data.get("printer_name") or status.get("printer_name") or ""))
        self.park_status.setText("")
    def find_printers(self):
        """After plugging one in: look again without losing what is typed above."""
        run_task(self, lambda: api.get("/printers/status", timeout=15), lambda status: self._show_printers(status or {}, self.printer.currentData() or ""),
                 buttons=self.printer_again, busy_text="Looking…",
                 on_error=lambda message, _e: self._show_printers({"not_read": message}, self.printer.currentData() or ""))
    def _show_printers(self, status, chosen):
        self.printer.clear()
        self.printer.addItem("File only (no paper)", "")
        self.printer.addItem("Network printer (address under Integrations)", NETWORK_PRINTER)
        found=chosen==NETWORK_PRINTER
        usb=False
        for row in status.get("printers") or []:
            name=str(row.get("name") or "")
            if not name: continue
            label=str(row.get("label") or name)
            extras=[]
            if row.get("is_usb"): extras.append("USB"); usb=True
            if row.get("offline"): extras.append(screen_language.tr("switched off or not connected"))
            if row.get("is_default"): extras.append("default")
            if extras: label=f"{label}  ({', '.join(extras)})"
            self.printer.addItem(label, name)
            if name==chosen: found=True
        if chosen and not found:
            missing=screen_language.tr("USB printer") if chosen.startswith("usb://") else chosen
            self.printer.addItem(f"{missing}  ({screen_language.tr('not found now')})", chosen)
        idx=self.printer.findData(chosen)
        self.printer.setCurrentIndex(idx if idx>=0 else 0)
        if status.get("not_read"):
            text=screen_language.tr("The list of printers could not be read: {}").format(screen_language.tr(status["not_read"]))
        elif not usb:
            text=screen_language.tr("No USB printer is found on the Site Server computer. Plug it into that computer, switch it on and press Look again. "
                                    "A printer plugged into another computer cannot be used here.")
        else:
            text=screen_language.tr("Pick the printer, press Print test ticket, then save.")
        self.printer_note.setText(text)
        self._show_taken()
    def _taken_proven(self):
        """True or False for the printer picked on the screen; None: not known (an older server, or another printer)."""
        if self._taken_printer is None or (self.printer.currentData() or "") != self._taken_printer: return None
        return bool(self._taken.get("proven"))
    def _show_taken(self):
        if self.taken_timer.isActive(): return
        proven=self._taken_proven(); last=self._taken.get("last_taken")
        if not self.printer.currentData():
            text, colour="No printer is chosen.", "muted"
        elif proven:
            text=screen_language.tr("Working. The printer reports when a ticket is taken.")
            if last: text+=" "+screen_language.tr("Last ticket taken: {}").format(last)
            colour="success"
        else:
            text, colour="Not tested. Press Print test ticket, leave the ticket in the printer, and take it when this line says so.", "warning"
        self._say_taken(text, colour)
    def _say_taken(self, text, colour):
        self.taken_note.setText(text); self.taken_note.setProperty("state", colour)
        self.taken_note.setStyleSheet("font-weight:600;color:%s" % {"success": "#15803d", "warning": "#b45309", "danger": "#dc2626"}.get(colour, "#64748b"))
    def _ask_test_ticket(self):
        if getattr(self, "_taken_asking", False): return
        self._taken_asking=True
        def show(state):
            self._taken_asking=False
            state=state or {}; stage=str(state.get("stage") or "NONE")
            if state.get("done", True):
                self.taken_timer.stop()
                self._taken={"proven": stage == "PROVEN"} if stage != "NOT_TAKEN" else self._taken
                self._taken_printer=self._tested_printer if stage != "NOT_TAKEN" else self._taken_printer
                self.park_test.setEnabled(True)
            text=screen_language.tr(str(state.get("message") or ""))
            if state.get("seconds") is not None:
                text+=" "+screen_language.tr("It took {} seconds.").format(state["seconds"])
            self._say_taken(text or "—", {"PROVEN": "success", "NO_SIGNAL": "danger", "NO_ANSWER": "danger"}.get(stage, "warning"))
        def failed(message, _e):
            self._taken_asking=False; self.taken_timer.stop(); self.park_test.setEnabled(True); self._say_taken(message, "danger")
        run_task(self, lambda: api.get("/printers/test/ticket", timeout=10), show, on_error=failed)
    def _parking_payload(self):
        return {
            "receipt_policy": self.policy.currentData() or self.policy.currentText(),
            "exit_requires_payment": self.pay.isChecked(),
            "kiosk_cash_enabled": self.kiosk_cash.isChecked(),
            "payment_exit_grace_seconds": self.grace.value(),
            "passage_timeout_seconds": self.passage.value(),
            "stranded_entry_minutes": self.stranded.value(),
            "ticket_left_alert_seconds": self.ticket_left.value(),
            "paper_low_alert": self.paper_low.isChecked(),
            "pay_prompt": self.prompt.text().strip(),
            **self._printer_choice(),
        }
    def _printer_choice(self):
        name=self.printer.currentData() or ""
        if name == NETWORK_PRINTER:
            return {"printer_adapter": "escpos", "printer_name": ""}
        return {"printer_adapter": "system" if name else "simulated", "printer_name": name}
    def save_parking(self):
        payload=self._parking_payload()
        if payload["receipt_policy"] == "REQUIRE_TAKEN_BEFORE_OPEN" and payload["printer_adapter"] != "simulated" and self._taken_proven() is False:
            if not confirm(self, "Every car will wait for staff",
                           "This printer has not shown that it can report a taken ticket. With this rule the gate stays closed until staff lets "
                           "each car in from Sessions.\n\nSave anyway?"):
                self.park_status.setText("Not saved. Print a test ticket first."); return
        self.park_status.setText("Saving…")
        def done(_saved):
            self.park_status.setText("Saved." if payload["printer_adapter"] != "simulated"
                                     else "Saved. No paper comes out until you pick a printer.")
            show_status(self, "Parking rules saved.")
        run_task(self, lambda: api.patch("/settings/parking", payload), done, buttons=self.park_save, busy_text="Saving…",
                 on_error=lambda message, _e: self.park_status.setText(message))
    def test_printer(self):
        payload=self._printer_choice()
        self.park_status.setText("Printing a test ticket. Nothing is saved…")
        self._tested_printer=self.printer.currentData() or ""
        def done(result):
            result=result or {}
            self.park_status.setText(str(result.get("message") or "Test ticket sent."))
            if result.get("watching"):
                self._say_taken("Printing. Leave the ticket in the printer.", "warning")
                QTimer.singleShot(0, lambda: self.park_test.setEnabled(False))
                self.taken_timer.start()
            elif result.get("printed"):
                self._taken, self._taken_printer={"proven": False}, self._tested_printer
                self._say_taken("The ticket was sent, but this printer has no way to tell Zirp when a ticket is taken.", "danger")
        run_task(self, lambda: api.post("/printers/test", payload, timeout=20), done,
                 buttons=self.park_test, busy_text="Printing…", on_error=lambda message, _e: self.park_status.setText(message))

    # ------------------------------------------------------------ payments --
    def load_payments(self):
        self.pay_panel.read(self, lambda: api.get("/settings/payments"), self._show_payments, self.load_payments, buttons=self.pay_reload)
    def _show_payments(self, data):
        data=data or {}
        SettingsPage._set_combo(self.mm_provider, data.get("payments_mobile_provider") or "simulated")
        self.cp_client.setText(str(data.get("clickpesa_client_id") or ""))
        self.cp_key.clear(); self.cp_checksum.clear()
        self.cp_key.setPlaceholderText("Saved — leave empty to keep" if data.get("clickpesa_api_key_set") else "Not set")
        self.cp_checksum.setPlaceholderText("Saved — leave empty to keep" if data.get("clickpesa_checksum_key_set") else "Not set")
        self.cp_url.setText(str(data.get("clickpesa_base_url") or ""))
        self.cp_live.setChecked(bool(data.get("clickpesa_live_enabled")))
        self.cp_confirm.setChecked(bool(data.get("payments_live_provider_confirmed")))
        self.cp_bank.setChecked(bool(data.get("clickpesa_bank_enabled")))
        mode={"UNCONFIGURED": "not set up", "MOCK": "test server (no real money)", "LIVE": "LIVE — real money",
              "LIVE_DISABLED": "keys saved, real collection switched off"}.get(str(data.get("mode") or ""), str(data.get("mode") or "—"))
        lines=[f"ClickPesa: {mode}."]
        if data.get("reason"):
            lines.append(str(data.get("reason")))
        overridden=data.get("overridden_by_environment") or []
        if overridden:
            lines.append("Note: these are also set in the Site Server's system environment, which wins after a restart: "
                         + ", ".join(overridden))
        self.pay_status.setText("\n".join(lines))
        steps=["Setting up mobile money:"]
        for number, step in enumerate(data.get("checklist") or [], 1):
            mark={True: "✓", False: "○"}.get(step.get("done"), "•")
            steps.append(f"{mark} {number}. {step.get('text') or ''}")
        self.cp_callback.show_address(str(data.get("webhook_url") or ""))
        self.money_badge.show_badge(data.get("badge"))
        self.pay_steps.setText("\n".join(steps) if len(steps) > 1 else "")
    def save_payments(self):
        payload={
            "payments_mobile_provider": self.mm_provider.currentData() or "simulated",
            "clickpesa_client_id": self.cp_client.text().strip(),
            "clickpesa_base_url": self.cp_url.text().strip(),
            "clickpesa_live_enabled": self.cp_live.isChecked(),
            "payments_live_provider_confirmed": self.cp_confirm.isChecked(),
            "clickpesa_bank_enabled": self.cp_bank.isChecked(),
        }
        if self.cp_key.text().strip():
            payload["clickpesa_api_key"]=self.cp_key.text().strip()
        if self.cp_checksum.text().strip():
            payload["clickpesa_checksum_key"]=self.cp_checksum.text().strip()
        self._send_payments(payload)
    def _send_payments(self, payload):
        self.pay_status.setText("Saving…")
        def done(data):
            self._show_payments(data)
            show_status(self, "Mobile money settings saved.")
        def failed(message, error):
            # The server names the provider and the callback address; agreeing sends the same names back.
            info=getattr(error, "info", None) or {}
            if info.get("code") == "live_money_confirmation_required" and "confirm_live" not in payload:
                if confirm(self, "Real money", f"{message}\n\nContinue?"):
                    self._send_payments({**payload, "confirm_live": {key: str(info.get(key) or "") for key in ("provider", "webhook_url")}})
                    return
                message="Not saved. Real money stays off."
            self.pay_status.setText(message)
        run_task(self, lambda: api.patch("/settings/payments", payload), done, buttons=self.pay_save, busy_text="Saving…",
                 on_error=failed)

    def test_payments(self):
        self.pay_status.setText("Testing the connection to ClickPesa…")
        def done(data):
            data=data or {}
            self.pay_status.setText(("✓ " if data.get("ok") else "✗ ") + str(data.get("message") or ""))
        run_task(self, lambda: api.post("/settings/payments/test", {}, timeout=30), done, buttons=self.pay_test,
                 busy_text="Testing…", on_error=lambda message, _e: self.pay_status.setText(message))

    # -------------------------------------------------------------- alerts --
    def load_recognition(self):
        self.rec_panel.read(self, lambda: api.get("/settings/recognition"), self._show_recognition, self.load_recognition)
    def _show_recognition(self, data):
        data=data or {}
        self._set_combo(self.rec_trigger, data.get("capture_trigger") or "zirp")
        self.rec_limit.setChecked(bool(data.get("read_budget_enabled", True)))
        self.rec_confident.setValue(float(data.get("read_budget_confident") or 0.90))
        self.rec_quiet.setValue(float(data.get("read_budget_quiet_seconds") or 4.0))
        self.rec_max.setValue(float(data.get("read_budget_max_seconds") or 20.0))
        self._set_combo(self.rec_photo, data.get("public_receipt_photo") or "off")
        self.rec_region.setChecked(bool(data.get("camera_region_search", False)))
        self.rec_motion.setChecked(bool(data.get("motion_gate", True)))
        for w in (self.rec_confident, self.rec_quiet, self.rec_max):
            w.setEnabled(self.rec_limit.isChecked())
        self.rec_status.setText("")
    def save_recognition(self):
        payload={"capture_trigger": self.rec_trigger.currentData(),
                 "read_budget_enabled": self.rec_limit.isChecked(),
                 "read_budget_confident": round(self.rec_confident.value(), 2),
                 "read_budget_quiet_seconds": self.rec_quiet.value(),
                 "read_budget_max_seconds": self.rec_max.value(),
                 "public_receipt_photo": self.rec_photo.currentData(),
                 "camera_region_search": self.rec_region.isChecked(),
                 "motion_gate": self.rec_motion.isChecked()}
        self.rec_status.setText("Saving…")
        def done(data):
            self._show_recognition(data)
            show_status(self, "Recognition settings saved.")
        run_task(self, lambda: api.patch("/settings/recognition", payload), done, buttons=self.rec_save, busy_text="Saving…",
                 on_error=lambda message, _e: self.rec_status.setText(message))
    def load_alerts(self):
        self.al_panel.read(self, lambda: api.get("/settings/alerts"), self._show_alerts, self.load_alerts)
    def _show_alerts(self, data):
        data=data or {}
        self.al_enabled.setChecked(bool(data.get("enabled")))
        self.al_zero.setChecked(bool(data.get("notify_zero_fee")))
        self.al_failed.setChecked(bool(data.get("notify_failed_commands")))
        self.al_recipients.show_rows(data.get("recipients"))
        providers=data.get("providers") or {}
        def _ready(row):
            # The server reports either {"sms": True} or {"sms": {"configured": True}}.
            if isinstance(row, dict):
                return bool(row.get("configured") or row.get("ok"))
            return bool(row)
        ready=[name for name, row in providers.items() if _ready(row)] if isinstance(providers, dict) else []
        self.al_status.setText(f"Channels ready on the Site Server: {', '.join(ready)}." if ready else "")
    def save_alerts(self):
        if not self.al_recipients.check():
            self.al_status.setText("Correct the marked recipients first."); return
        payload={"enabled": self.al_enabled.isChecked(), "notify_zero_fee": self.al_zero.isChecked(),
                 "notify_failed_commands": self.al_failed.isChecked(), "recipients": self.al_recipients.rows()}
        self.al_status.setText("Saving…")
        def done(data):
            self._show_alerts(data)
            show_status(self, "Alert settings saved.")
        run_task(self, lambda: api.put("/settings/alerts", payload), done, buttons=self.al_save, busy_text="Saving…",
                 on_error=lambda message, _e: self.al_status.setText(message))
    def test_alert(self, recipient, button):
        self.al_status.setText(f"Sending a test to {recipient['to']}…")
        run_task(self, lambda: api.post("/settings/alerts/test", {"channel": recipient["channel"], "to": recipient["to"]}, timeout=30),
                 lambda result: self.al_status.setText(provider_test_text(result)),
                 buttons=button, busy_text="Sending…", on_error=lambda message, _e: self.al_status.setText(message))

    # ----------------------------------------------------------- developer --
    def load_developer(self):
        self.dev_panel.read(self, lambda: api.get("/developer/settings"), self._show_developer, self.load_developer)
    def _show_developer(self, data):
        data=data or {}
        for key, box in self.dev_boxes.items():
            box.setChecked(bool(data.get(key)))
        self.dev_status.setText("")
    def save_developer(self):
        payload={key: box.isChecked() for key, box in self.dev_boxes.items()}
        self.dev_status.setText("Saving…")
        def done(data):
            self._show_developer(data)
            self.dev_status.setText("Saved.")
            show_status(self, "Developer controls saved.")
        run_task(self, lambda: api.patch("/developer/settings", payload), done, buttons=self.dev_save, busy_text="Saving…",
                 on_error=lambda message, _e: self.dev_status.setText(message))

    def open_web(self):
        import webbrowser
        webbrowser.open(api.base_url + "/")


class CalibrationPage(SettingsPage):
    """Camera calibration on its own page.

    An Edge Node signs in with the Processing Node account: it may manage its
    cameras (cameras.manage) but has no site settings, so the Settings page,
    and with it the calibration tab, never appeared there. The node is also
    the only computer that has the live picture and plate boxes of its
    cameras (the Site Server hands those cameras over to it), so this is where
    they must be calibrated.
    """

    def __init__(self, window):
        QWidget.__init__(self)
        self.window = window
        layout = QVBoxLayout(self)
        title = QLabel("Camera calibration")
        title.setStyleSheet("font-size:24px;font-weight:700")
        layout.addWidget(title)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self._build_calibration()

    def showEvent(self, event):
        QWidget.showEvent(self, event)
        if not hasattr(api, "base_url"):
            return
        if not getattr(self, "_loaded", False):
            self._loaded = True
            self.load_calibration()
