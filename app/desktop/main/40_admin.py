from __future__ import annotations

class UserDialog(QDialog):
    def __init__(self, user=None, roles=None):
        super().__init__(); self.user=user; self.setWindowTitle("Edit User" if user else "Add User")
        self.setMinimumWidth(360); self.setMaximumWidth(520)
        form=QFormLayout(self)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.username=QLineEdit(); self.full_name=QLineEdit()
        self.password=QLineEdit(); self.password.setEchoMode(QLineEdit.Password)
        self.status=QComboBox(); self.status.addItems(["ACTIVE","LOCKED","DISABLED"])
        self.role_boxes=[]
        roles_box=QWidget(); roles_l=QVBoxLayout(roles_box); roles_l.setContentsMargins(0,0,0,0)
        roles=roles or [{"name":"Operator"},{"name":"Admin"}]
        selected=set(user["roles"] if user else ["Operator"])
        for role in roles:
            box=QCheckBox(role["name"]); box.setChecked(role["name"] in selected); self.role_boxes.append(box); roles_l.addWidget(box)
        if user:
            self.username.setText(user["username"]); self.username.setReadOnly(True)
            self.full_name.setText(user.get("full_name") or ""); self.status.setCurrentText(user["status"])
            self.password.setPlaceholderText("Leave blank to keep current password")
            self.password.setToolTip("Works for one sign-in; the person then chooses their own.")
        for label,w in [("Username",self.username),("Full name",self.full_name),("Password",self.password),("Status",self.status),("Roles",roles_box)]: form.addRow(label,w)
        save=QPushButton("Save User"); save.clicked.connect(self.accept); form.addRow(save)
    def payload(self):
        data={"full_name":self.full_name.text().strip(),"status":self.status.currentText(),"roles":[b.text() for b in self.role_boxes if b.isChecked()]}
        if self.password.text() or not self.user:
            data["password"]=self.password.text()
        if not self.user:
            data["username"]=self.username.text().strip()
        return data

class Users(QWidget):
    def __init__(self):
        super().__init__(); l=QVBoxLayout(self)
        title=QLabel("Users"); title.setStyleSheet("font-size:24px;font-weight:700"); l.addWidget(title)
        self.table=QTableWidget(0,5); self.table.setHorizontalHeaderLabels(["ID","Username","Name","Status","Roles"])
        configure_table(self.table)
        self.state=StatePanel(self.table, what="Users", loading="Loading users…"); l.addWidget(self.state, 1)
        row=QHBoxLayout()
        add=QPushButton(action_label("Add User", "Ctrl+N")); add.clicked.connect(self.add_user); add.setVisible(api.can("users.manage")); add.setToolTip("Add User (Ctrl+N)")
        edit=QPushButton(action_label("Edit", "Ctrl+E")); edit.clicked.connect(self.edit_user); edit.setVisible(api.can("users.manage")); edit.setToolTip("Edit (Ctrl+E)")
        delete=QPushButton(action_label("Delete", "Del")); delete.clicked.connect(self.delete_user); delete.setVisible(api.can("users.manage")); delete.setToolTip("Delete (Del)")
        refresh=QPushButton(action_label("Refresh", "F5")); refresh.clicked.connect(self.refresh); refresh.setToolTip("Refresh (F5)")
        self.add_btn=add; self.edit_btn=edit; self.refresh_btn=refresh
        row.addWidget(add); row.addWidget(edit); row.addWidget(delete); row.addWidget(refresh); view_only(row, api.can("users.manage")); row.addStretch(); l.addLayout(row); self.rows=[]
        self.status=QLabel(""); self.status.setWordWrap(True); l.addWidget(self.status)
        self._loaded=False
        if api.can("users.manage"):
            self.kiosks=KioskDevicesBox(); l.addWidget(self.kiosks)
    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded:
            self._loaded=True
            self.refresh()
            if hasattr(self, "kiosks"):
                self.kiosks.refresh()
    def refresh(self):
        self.state.read(self, lambda: api.get("/users"), self._fill, self.refresh, buttons=self.refresh_btn, busy_text="Refreshing…")
    def _fill(self, rows):
        rows=rows or []
        self.state.show_rows(rows, "No users yet. Add one for each person who signs in.", ("Add User", self.add_user) if api.can("users.manage") else None)
        # The server leaves kiosk service accounts out of /users; they are
        # managed under Kiosk devices below.
        self.rows=rows
        self.table.setRowCount(len(rows))
        for r,u in enumerate(rows):
            for c,v in enumerate([u["id"],u["username"],u.get("full_name") or "—",u["status"],", ".join(u["roles"])]):
                self.table.setItem(r,c,QTableWidgetItem(str(v)))
    def selected_user(self):
        row=self.table.currentRow()
        if row<0 or row>=len(self.rows): return None
        return self.rows[row]
    def _saved(self, text):
        self.status.setText(text); show_status(self, text); self.refresh()
    def _with_roles(self, button, then):
        # Not opened without them: saving would take away the roles that are not in the list.
        run_task(self, lambda: api.get("/roles"), then, buttons=button, busy_text="Opening…", title="Roles")
    def add_user(self):
        def open_dialog(roles):
            d=UserDialog(roles=roles)
            ask_and_save(self, d, lambda payload: api.post("/users",payload), lambda _r: self._saved(f"User {d.username.text().strip()} added."),
                         buttons=self.add_btn)
        self._with_roles(self.add_btn, open_dialog)
    def edit_user(self):
        user=self.selected_user()
        if not user: hint(self,"Edit user","Select a user first."); return
        def open_dialog(roles):
            uid=user['id']
            ask_and_save(self, UserDialog(user, roles=roles), lambda payload: api.patch(f"/users/{uid}",payload),
                         lambda _r: self._saved(f"User {user['username']} saved."), buttons=self.edit_btn)
        self._with_roles(self.edit_btn, open_dialog)
    def delete_user(self):
        user=self.selected_user()
        if not user: hint(self,"Delete user","Select a user first."); return
        if not confirm(self,"Delete user",f"Delete the account {user['username']}? This person can no longer sign in. What they did stays in the records."): return
        uid=user['id']
        run_task(self, lambda: api.delete(f"/users/{uid}"), lambda _r: self._saved(f"User {user['username']} deleted."), title="Delete user")


class KioskDevicesBox(QGroupBox):
    """Enrol and revoke kiosk PCs (revocable device credentials, Phase 2.3)."""

    KIND_CHOICES={"Desktop kiosk (a person confirms cash)": "DESKTOP",
                  "Android cash kiosk (banknote validator)": "ANDROID_CASH"}
    KIND_LABELS={"DESKTOP": "Desktop", "ANDROID_CASH": "Android cash"}
    PAIR_HINT="To add a cash kiosk: press Show setup code and scan it in the kiosk's setup screen. It then appears here to approve."

    def __init__(self):
        super().__init__("Kiosk devices")
        l=QVBoxLayout(self)
        note=QLabel("A kiosk PC signs in with its own device credential and stays signed in through a shift. "
                    "Revoke a lost or replaced kiosk here; it is signed out at once. "
                    "Delete removes a kiosk from this list for good.")
        note.setWordWrap(True); note.setObjectName("muted"); l.addWidget(note)
        self.table=QTableWidget(0,7); self.table.setHorizontalHeaderLabels(["Device id","Name","Kind","Status","Last seen","App version","Created"])
        configure_table(self.table)
        self.panel=StatePanel(self.table, what="Kiosk devices"); l.addWidget(self.panel)
        row=QHBoxLayout()
        add=QPushButton("Enrol kiosk…"); add.clicked.connect(self.create_device)
        revoke=QPushButton("Revoke"); revoke.clicked.connect(self.revoke_device)
        delete=QPushButton("Delete"); delete.clicked.connect(self.delete_device)
        refresh=QPushButton("Refresh"); refresh.clicked.connect(self.refresh)
        self.add_btn=add; self.revoke_btn=revoke; self.delete_btn=delete; self.refresh_btn=refresh
        row.addWidget(add); row.addWidget(revoke); row.addWidget(delete); row.addWidget(refresh); row.addStretch(); l.addLayout(row)
        self.rows=[]
        # Pairing: a cash kiosk asks from its setup screen; it is approved here. No code to copy.
        hint_row=QHBoxLayout()
        self.pair_hint=QLabel(self.PAIR_HINT)
        self.pair_hint.setWordWrap(True); self.pair_hint.setObjectName("muted"); hint_row.addWidget(self.pair_hint, 1)
        self.code_btn=QPushButton("Show setup code…"); self.code_btn.clicked.connect(self.show_setup_code); hint_row.addWidget(self.code_btn)
        self.net_btn=QPushButton("Allow another network…"); self.net_btn.clicked.connect(lambda: open_kiosk_networks(self, self.kiosk_tls_port)); hint_row.addWidget(self.net_btn)
        l.addLayout(hint_row); self.setup_code=""; self.addresses=[]; self.kiosk_tls_port=0
        self.pair_title=QLabel("<b>Kiosks waiting for approval</b> — approve only when the number matches the kiosk screen.")
        self.pair_title.setWordWrap(True); l.addWidget(self.pair_title)
        self.pair_table=QTableWidget(0,5); self.pair_table.setHorizontalHeaderLabels(["Kiosk name","Number on screen","Kiosk address","Asked at","Status"])
        configure_table(self.pair_table); self.pair_table.setMaximumHeight(150); l.addWidget(self.pair_table)
        pair_row=QHBoxLayout()
        self.approve_btn=QPushButton("Approve"); self.approve_btn.clicked.connect(self.approve_pairing)
        self.reject_btn=QPushButton("Reject"); self.reject_btn.clicked.connect(self.reject_pairing)
        pair_row.addWidget(self.approve_btn); pair_row.addWidget(self.reject_btn); pair_row.addStretch(); l.addLayout(pair_row)
        self.pairing=[]; self._pair_busy=False
        self._show_pairing({})
        self.pair_timer=PageTimer(self, 4000, self.refresh_pairing)

    def showEvent(self, event):
        super().showEvent(event)
        self.pair_timer.start()

    def hideEvent(self, event):
        self.pair_timer.stop()
        super().hideEvent(event)

    def refresh_pairing(self):
        if self._pair_busy:
            return
        self._pair_busy=True
        def done(data):
            self._pair_busy=False
            self._show_pairing(data)
        def failed(message, _exc):
            self._pair_busy=False       # asked again in 4 s; until then a waiting kiosk may be missing here
            self.pair_hint.setText(f"{screen_language.tr('Waiting kiosks could not be read:')} {screen_language.tr(message)}")
        run_task(self, lambda: api.get("/kiosk-cash/pairing"), done, on_error=failed)

    def _show_pairing(self, data):
        data=data if isinstance(data, dict) else {}
        addresses=[a for a in (data.get("server_addresses") or []) if a]
        if data:
            self.setup_code=str(data.get("setup_code") or ""); self.addresses=addresses; self.kiosk_tls_port=int(data.get("kiosk_tls_port") or 0)
        self.pair_hint.setText(f"{self.PAIR_HINT} This computer's address is {' or '.join(addresses)}." if addresses else self.PAIR_HINT)
        before=len(self.pairing)
        self.pairing=[r for r in (data.get("requests") or []) if isinstance(r, dict)]
        self.pair_table.setRowCount(len(self.pairing))
        for r,p in enumerate(self.pairing):
            status="Waiting for you" if p.get("status")=="pending" else "Approved; the kiosk is collecting its key"
            values=[p.get("name") or "—", p.get("code") or "—", p.get("address") or "—",
                    site_clock(p.get("created_at")), status]
            for c,v in enumerate(values):
                item=QTableWidgetItem(str(v))
                if c==1:
                    font=item.font(); font.setBold(True); font.setPointSize(font.pointSize()+4); item.setFont(font)
                self.pair_table.setItem(r,c,item)
        waiting=bool(self.pairing)
        for w in (self.pair_title, self.pair_table, self.approve_btn, self.reject_btn):
            w.setVisible(waiting)
        if waiting and self.pair_table.currentRow()<0:
            self.pair_table.setCurrentCell(0, 0)
        if before and len(self.pairing)<before:
            self.refresh()      # a kiosk just collected its key: show it in the device list

    def show_setup_code(self):
        if not self.setup_code:
            say(self, "Kiosk setup code", NO_CODE); return
        SetupCodeDialog(self, self.setup_code, self.addresses).exec()

    def _selected_pairing(self):
        row=self.pair_table.currentRow()
        if row<0 or row>=len(self.pairing):
            hint(self, "Kiosk pairing", "Select a waiting kiosk first."); return None
        return self.pairing[row]

    def approve_pairing(self):
        p=self._selected_pairing()
        if not p: return
        if p.get("status")!="pending":
            hint(self, "Kiosk pairing", "This kiosk is already approved; it finishes by itself."); return
        if not confirm(self, "Approve kiosk",
                                f"Does the kiosk screen show the number {p.get('code')}?\n\n"
                                f"Approve \"{p.get('name')}\" ({p.get('address') or 'unknown address'}) as a cash kiosk?"):
            return
        rid=p['id']
        run_task(self, lambda: api.post(f"/kiosk-cash/pairing/{rid}/approve", {}), lambda _r: (self.refresh(), self.refresh_pairing()),
                 buttons=self.approve_btn, busy_text="Approving…", title="Approve kiosk")

    def reject_pairing(self):
        p=self._selected_pairing()
        if not p: return
        rid=p['id']
        run_task(self, lambda: api.post(f"/kiosk-cash/pairing/{rid}/reject"), lambda _r: self.refresh_pairing(),
                 buttons=self.reject_btn, busy_text="Rejecting…", title="Reject kiosk")

    def refresh(self):
        self.panel.read(self, lambda: api.get("/kiosk-devices"), self._fill, self.refresh, buttons=self.refresh_btn, busy_text="Refreshing…")
        self.refresh_pairing()

    def _fill(self, rows):
        rows=rows or []
        self.panel.show_rows(rows, "No kiosks yet. Press Show setup code below, or enrol one by hand.", ("Enrol kiosk…", self.create_device))
        self.rows=rows
        self.table.setRowCount(len(rows))
        for r,d in enumerate(rows):
            kind=self.KIND_LABELS.get(d.get("kind") or "DESKTOP", d.get("kind") or "—")
            values=[d.get("device_id"), d.get("name") or "—", kind, d.get("status"),
                    site_when(d.get("last_seen_at"), empty=screen_language.tr("never")), d.get("app_version") or "—",
                    site_when(d.get("created_at"), empty="")]
            for c,v in enumerate(values):
                self.table.setItem(r,c,QTableWidgetItem(str(v)))

    def create_device(self):
        name, ok = QInputDialog.getText(self, "Enrol kiosk", "Kiosk name (for example 'Exit B kiosk'):")
        if not ok or not name.strip():
            return
        choices=list(self.KIND_CHOICES)
        label, ok = QInputDialog.getItem(self, "Enrol kiosk", "What kind of kiosk is it?", choices, 0, False)
        if not ok:
            return
        kind=self.KIND_CHOICES.get(label, "DESKTOP")
        def done(created):
            self.refresh()
            self.show_credential(created or {})
        run_task(self, lambda: api.post("/kiosk-devices", {"name": name.strip(), "kind": kind}), done,
                 buttons=self.add_btn, busy_text="Enrolling…", title="Enrol kiosk")

    def show_credential(self, created):
        d=QDialog(self); d.setWindowTitle("Kiosk credential — shown once")
        l=QVBoxLayout(d)
        info=QLabel("On the kiosk PC choose Sign in → Kiosk device… and enter these two values. "
                    "The credential is not shown again; revoke and enrol again if it is lost.")
        info.setWordWrap(True); l.addWidget(info)
        text=QPlainTextEdit(f"Device id: {created.get('device_id')}\nCredential: {created.get('credential')}")
        text.setReadOnly(True); l.addWidget(text)
        if created.get("kind")=="ANDROID_CASH":
            self._android_enrolment(l, created, info)
        close=QPushButton("Done"); close.clicked.connect(d.accept); l.addWidget(close)
        d.exec()

    def _android_enrolment(self, layout, created, info):
        """By hand, when pairing is not possible: the values for the kiosk's Advanced setup fields."""
        from urllib.parse import urlsplit
        from app.services.kiosk_enrolment import kiosk_server_url, needs_lan_host
        info.setText("Easier: pair from the kiosk instead (setup → Connect) and approve it in this list. "
                     "By hand: on the kiosk open setup → Advanced, and enter the server address, device id and "
                     "credential below. The credential is not shown again; revoke and enrol again if it is lost.")
        tls=created.get("kiosk_tls")
        host_row=QHBoxLayout(); host_row.addWidget(QLabel("Server address as the kiosk reaches it:"))
        host=QLineEdit(urlsplit(api.base_url).hostname or ""); host_row.addWidget(host); layout.addLayout(host_row)
        values=QPlainTextEdit(); values.setReadOnly(True); values.setMaximumHeight(110); layout.addWidget(values)
        warn=QLabel(); warn.setWordWrap(True); warn.setObjectName("muted"); layout.addWidget(warn)
        def render():
            url=kiosk_server_url(api.base_url, host.text().strip() or None, tls)
            lines=[f"Server: {url}", f"Device id: {created.get('device_id')}", f"Credential: {created.get('credential')}"]
            if tls and tls.get("pin"): lines.append(f"Certificate pin: {tls['pin']}")
            values.setPlainText("\n".join(lines))
            warn.setText("Replace the server address with this PC's LAN address; the kiosk cannot reach localhost." if needs_lan_host(url) else "")
        host.textChanged.connect(lambda _t: render())
        render()

    def revoke_device(self):
        row=self.table.currentRow()
        if row<0 or row>=len(self.rows):
            hint(self, "Revoke kiosk", "Select a kiosk first."); return
        device=self.rows[row]
        if not confirm(self, "Revoke kiosk",
                                f"Revoke {device.get('name')} ({device.get('device_id')})? It is signed out at once."):
            return
        did=device['id']
        run_task(self, lambda: api.post(f"/kiosk-devices/{did}/revoke"), lambda _r: self.refresh(),
                 buttons=self.revoke_btn, busy_text="Revoking…", title="Revoke kiosk")

    def delete_device(self):
        row=self.table.currentRow()
        if row<0 or row>=len(self.rows):
            hint(self, "Delete kiosk", "Select a kiosk first."); return
        device=self.rows[row]
        if not confirm(self, "Delete kiosk",
                                f"Delete {device.get('name')} ({device.get('device_id')})?\n\n"
                                "It is signed out at once and removed from this list. To use it again, pair it again. "
                                "Cash it already took stays in the reports."):
            return
        did=device['id']
        run_task(self, lambda: api.delete(f"/kiosk-devices/{did}"), lambda _r: self.refresh(),
                 buttons=self.delete_btn, busy_text="Deleting…", title="Delete kiosk")
