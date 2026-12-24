from __future__ import annotations

SHOW_CHECKLIST="showChecklistAfterSetup"      # set by the setup wizard on a new Site Server (99_entrypoint.py)
_OPEN_WINDOWS=[]   # keeps the current main window alive after a user switch


def apply_site_screen_language():
    """After sign-in: use the site's driver language when this computer follows the site."""
    site_language=None
    if hasattr(api, "base_url"):
        try:
            site_language=(api.get("/settings/site", timeout=5) or {}).get("language")
        except Exception:
            site_language=None   # no permission or no answer: the last one seen stays
    if site_language:
        screen_language.remember_site_language(site_language)
    screen_language.set_language(screen_language.resolve(site_language=site_language))


def present_main_window(w, kiosk=False):
    """Show a freshly built main window on its first page."""
    if kiosk:
        w.showFullScreen()   # driver-facing payment kiosk
    elif w.restored_geometry:
        w.show()
    else:
        w.showMaximized()
    if w.nav.count():
        first=w.checklist_after_setup()
        w.nav.setCurrentRow(first)
        w._show_page(first)
    _OPEN_WINDOWS[:]=[w]
    return w


class MainWindow(DesktopShell):
    def __init__(self):
        super().__init__()
        import platform
        system = platform.system() or "desktop"
        self.setWindowTitle(f"{PRODUCT_NAME}  ·  {system}")
        self.pages=[]
        self._makers=[]
        # Ordered by how often a gate operator needs them; the technician
        # pages come last, where a narrow screen scrolls the page bar.
        if api.nav_page("cameras"):
            self.add_page(api.nav_label("cameras", "Live Gates"), Cameras)
        if api.nav_page("sessions"):
            self.add_page(api.nav_label("sessions", "Sessions"), Sessions)
        if api.nav_page("payments"):
            self.add_page(api.nav_label("payments", "Payments"), Payments)
            if api.can("payments.create") or api.can("cash.approve"):
                self.add_page("Daily close", DailyClose)
        if api.nav_page("vehicles"):
            self.add_page(api.nav_label("vehicles", "Vehicles"), Vehicles)
        if api.nav_page("dashboard"):
            self.add_page(api.nav_label("dashboard", "Dashboard"), Dashboard)
        if api.can("manager.view") and api.nav_page("reports"):      # one module holds both
            self.add_page("Manager", ManagerPage)
        if api.nav_page("plates"):
            self.add_page(api.nav_label("plates", "Detections"), PlateEnginePage)
        if api.nav_page("reports"):
            self.add_page(api.nav_label("reports", "Reports"), ReportsPage)
        if api.nav_page("onboarding") or (
            api.can("settings.manage") and not (api.modules or {}).get("onboarding_completed", True)
        ):
            self.add_page(api.nav_label("onboarding", "Setup Wizard"), OnboardingWizard)
        if api.nav_page("fees"):
            pass  # Tariffs & Schedules is a tab in Settings.
        if api.nav_page("gates"):
            self.add_page(api.nav_label("gates", "Gates"), Gates)
        if api.nav_page("users"):
            self.add_page(api.nav_label("users", "Users & Roles"), Users)
        if api.nav_page("settings") or api.can("settings.view") or api.can("dashboard.view"):
            self.add_page(api.nav_label("settings", "Settings"), lambda: SettingsPage(self))
        elif api.can("cameras.manage"):
            # Edge Node (Processing Node account): no site settings, but its
            # cameras are calibrated here, where their live picture is.
            self.add_page("Camera calibration", lambda: CalibrationPage(self))
        if api.can("settings.manage"):
            self.add_page("Setup checklist", lambda: ChecklistPage(self.open_page))
        if api.nav_page("health"):
            self.add_page(api.nav_label("health", "System Health"), SystemHealth)
        if api.nav_page("hardware"):
            self.add_page(api.nav_label("hardware", "Hardware Lab"), Hardware)
        if api.nav_page("sim"):
            self.add_page(api.nav_label("sim", "Testing & Simulation"), SimPage)
        # A Manager or Owner looks: nothing here to add, edit, open or set up.
        self.only_looks=api.can("manager.view") and all(
            self.nav.item(i).data(Qt.ItemDataRole.UserRole) in ("Manager", api.nav_label("reports", "Reports")) for i in range(self.nav.count()))
        self.nav.currentRowChanged.connect(self._show_page)
        self._filter_navigation("")
        self.statusBar().showMessage("Choose a workspace page")
        self._install_shortcuts()
        self._install_link_banner()
        self._install_manual_open_banner()
        self._install_kiosk_help_banner()
        # Do not setGeometry() to the full screen rect. On Windows the frame is
        # taller than the client area, Qt retries, and the window grows forever.
    def _install_link_banner(self):
        """Red/amber banner when the Site Service or its database link is down."""
        self.link_banner=QLabel("")
        self.link_banner.setObjectName("linkBanner")
        self.link_banner.setWordWrap(True)
        self.link_banner.setAccessibleName("Server link status")
        self.link_banner.setVisible(False)
        self.workspace_root.layout().insertWidget(0, self.link_banner)
        self._link_worker=None
        self._link_timer=QTimer(self)
        self._link_timer.setInterval(5000)
        self._link_timer.timeout.connect(self._poll_link)
        self._link_timer.start()
        QTimer.singleShot(0, self._poll_link)
    def _poll_link(self):
        # Render-only UI doubles have no base_url; never turn them into requests.
        if not hasattr(api, "base_url"):
            return
        if worker_running(self._link_worker):
            return  # previous check still waiting; never stack requests
        worker=Worker(lambda: api.get("/health/live", timeout=3))
        worker.done.connect(lambda live: self._show_link(live, None))
        worker.failed.connect(lambda error: self._show_link(None, error))
        # The worker deletes itself when done; drop the reference first.
        worker.finished.connect(lambda: setattr(self, "_link_worker", None))
        self._link_worker=worker
        worker.start()
    def _show_link(self, live, error):
        level,text=link_banner(live, error)
        self.link_banner.setVisible(bool(text))
        self.link_banner.setText(text)
        colour={"down":"#B42318","slow":"#B54708"}.get(level,"#B42318")
        self.link_banner.setStyleSheet(f"background:{colour};color:white;font-weight:700;padding:8px 14px")
        if text:
            self.statusBar().showMessage(text)
    def _install_manual_open_banner(self):
        """Red banner for barrier openings the parking engine did not authorize."""
        self.manual_open_bar=None
        self._manual_open_rows=[]
        self._manual_open_seen=set()
        self._manual_open_worker=None
        self._manual_open_timer=None
        if not api.can("alerts.view"):
            return
        bar=QWidget()
        bar.setObjectName("manualOpenBanner")
        row=QHBoxLayout(bar)
        row.setContentsMargins(14,6,8,6)
        self.manual_open_label=QLabel("")
        self.manual_open_label.setWordWrap(True)
        self.manual_open_label.setAccessibleName("Manual barrier openings")
        row.addWidget(self.manual_open_label, 1)
        self.manual_open_ack=QPushButton("Acknowledge")
        self.manual_open_ack.setToolTip("Record that you checked this manual opening")
        self.manual_open_ack.clicked.connect(self._acknowledge_manual_open)
        self.manual_open_ack.setVisible(api.can("alerts.acknowledge"))
        row.addWidget(self.manual_open_ack)
        bar.setStyleSheet("#manualOpenBanner{background:#B42318;} #manualOpenBanner QLabel{color:white;font-weight:700;}")
        bar.setVisible(False)
        self.workspace_root.layout().insertWidget(1, bar)
        self.manual_open_bar=bar
        self._manual_open_timer=QTimer(self)
        self._manual_open_timer.setInterval(10000)
        self._manual_open_timer.timeout.connect(self._poll_manual_opens)
        self._manual_open_timer.start()
        QTimer.singleShot(0, self._poll_manual_opens)
    def _poll_manual_opens(self):
        if self.manual_open_bar is None or not hasattr(api, "base_url"):
            return
        if worker_running(self._manual_open_worker):
            return
        worker=Worker(lambda: api.get("/manual-opens?unacknowledged=true&limit=20", timeout=5))
        worker.done.connect(self._show_manual_opens)
        worker.failed.connect(lambda error: None)  # the link banner already reports outages
        worker.finished.connect(lambda: setattr(self, "_manual_open_worker", None))
        self._manual_open_worker=worker
        worker.start()
    def _show_manual_opens(self, rows):
        rows=rows if isinstance(rows, list) else []
        self._manual_open_rows=rows
        text=manual_open_banner(rows)
        self.manual_open_bar.setVisible(bool(text))
        self.manual_open_label.setText(text)
        fresh={row.get("id") for row in rows} - self._manual_open_seen
        if fresh and text:
            QApplication.beep()
            self.statusBar().showMessage(text)
        self._manual_open_seen |= fresh
    def _acknowledge_manual_open(self):
        if not self._manual_open_rows:
            return
        newest=self._manual_open_rows[0]
        note,ok=QInputDialog.getText(
            self, "Acknowledge manual open",
            f"{manual_open_banner([newest])}\n\nWhat did you check? (e.g. cash collected, gate fault, emergency)",
        )
        if not ok:
            return
        event_id=newest['id']
        self.statusBar().showMessage("Saving acknowledgement…")
        def done(_r):
            self.statusBar().showMessage("Manual open acknowledged.", 6000)
            self._poll_manual_opens()
        run_task(self, lambda: api.post(f"/manual-opens/{event_id}/acknowledge", {"note": note}, timeout=10), done,
                 title="Acknowledge manual open")
    def _install_kiosk_help_banner(self):
        """Amber banner and a ring when a driver presses Help on an Android kiosk."""
        self.kiosk_help_bar=None
        self._kiosk_help_rows=[]
        self._kiosk_help_rang={}
        self._kiosk_help_worker=None
        self._kiosk_help_timer=None
        self._kiosk_help_dialog=None
        if not any(api.can(p) for p in ("alerts.view", "exits.confirm", "payments.cash_exceptions")):
            return
        bar=QWidget()
        bar.setObjectName("kioskHelpBanner")
        row=QHBoxLayout(bar)
        row.setContentsMargins(14,6,8,6)
        self.kiosk_help_label=QLabel("")
        self.kiosk_help_label.setWordWrap(True)
        self.kiosk_help_label.setAccessibleName("Kiosk help calls")
        row.addWidget(self.kiosk_help_label, 1)
        self.kiosk_help_open=QPushButton("Answer")
        self.kiosk_help_open.setToolTip("See the kiosk photo, play the voice message and answer the driver")
        self.kiosk_help_open.clicked.connect(self._open_kiosk_help)
        row.addWidget(self.kiosk_help_open)
        bar.setStyleSheet("#kioskHelpBanner{background:#B54708;} #kioskHelpBanner QLabel{color:white;font-weight:700;}")
        bar.setVisible(False)
        self.workspace_root.layout().insertWidget(2, bar)
        self.kiosk_help_bar=bar
        self._kiosk_help_timer=QTimer(self)
        self._kiosk_help_timer.setInterval(4000)
        self._kiosk_help_timer.timeout.connect(self._poll_kiosk_help)
        self._kiosk_help_timer.start()
        QTimer.singleShot(0, self._poll_kiosk_help)
    def _poll_kiosk_help(self):
        if self.kiosk_help_bar is None or not hasattr(api, "base_url"):
            return
        if worker_running(self._kiosk_help_worker):
            return
        worker=Worker(lambda: api.get("/kiosk-cash/help", timeout=5))
        worker.done.connect(self._show_kiosk_help)
        worker.failed.connect(lambda _message, w=worker: self._kiosk_help_failed(w))
        worker.finished.connect(lambda: setattr(self, "_kiosk_help_worker", None))
        self._kiosk_help_worker=worker
        worker.start()
    def _kiosk_help_failed(self, worker):
        # Kiosk payments are off on this site (404), or this account may not answer (403): stop asking.
        # Outages are the link banner's to report.
        if getattr(getattr(worker, "error", None), "status_code", 0) in (403, 404):
            self._kiosk_help_timer.stop()
    def _show_kiosk_help(self, rows):
        import time as _time
        from app.desktop.kiosk_help import kiosk_help_banner, ring
        rows=rows if isinstance(rows, list) else []
        self._kiosk_help_rows=rows
        text=kiosk_help_banner(rows)
        self.kiosk_help_bar.setVisible(bool(text))
        self.kiosk_help_label.setText(text)
        # Ring for a new call or a new press, then every 20 s while nobody has answered.
        now=_time.monotonic()
        due=False
        for call in rows:
            if call.get("status") != "open":
                continue
            key=call.get("id")
            mark=(call.get("rings"), call.get("rang_at"))
            last=self._kiosk_help_rang.get(key)
            if last is None or last[0] != mark or now - last[1] >= 20:
                self._kiosk_help_rang[key]=(mark, now)
                due=True
        if due:
            ring()
            self.statusBar().showMessage(text)
            QApplication.alert(self, 0)
    def _open_kiosk_help(self):
        from app.desktop.kiosk_help import make_dialog
        if not self._kiosk_help_rows:
            return
        waiting=[c for c in self._kiosk_help_rows if c.get("status") == "open"]
        call=(waiting or self._kiosk_help_rows)[0]
        if self._kiosk_help_dialog is not None:
            self._kiosk_help_dialog.close()
        self._kiosk_help_dialog=make_dialog(self, api, call, self._poll_kiosk_help)
        self._kiosk_help_dialog.show()
    def closeEvent(self, event):
        help_timer=getattr(self, "_kiosk_help_timer", None)
        if help_timer is not None:
            help_timer.stop()
        wait_worker(getattr(self, "_kiosk_help_worker", None), 4000)
        timer=getattr(self, "_link_timer", None)
        if timer is not None:
            timer.stop()
        manual_timer=getattr(self, "_manual_open_timer", None)
        if manual_timer is not None:
            manual_timer.stop()
        wait_worker(getattr(self, "_manual_open_worker", None), 4000)
        wait_worker(getattr(self, "_link_worker", None), 4000)
        for page in self.pages:
            if page is None: continue
            fn=getattr(page, "shutdown", None)
            if callable(fn):
                fn()
        super().closeEvent(event)
    def add_page(self, name, factory):
        # The page bar shows the operator's language; the item keeps the
        # English name, which page descriptions and links look up.
        self.nav.addItem(screen_language.tr(name))
        item=self.nav.item(self.nav.count() - 1)
        item.setData(Qt.ItemDataRole.UserRole, name)
        item.setToolTip(item.text())
        self.stack.addWidget(QWidget())
        self._makers.append(factory)
        self.pages.append(None)
    def _show_page(self, index):
        if index < 0 or index >= len(self._makers):
            return
        if self.pages[index] is None:
            page=self._makers[index]()
            page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            old=self.stack.widget(index)
            self.stack.removeWidget(old)
            self.stack.insertWidget(index, page_viewport(page, self.nav.item(index).text()))
            old.deleteLater()
            self.pages[index]=page
        self.stack.setCurrentIndex(index)
        self.show_page_context(index)
    def page_row(self, name):
        """The row of a page by its English name, or -1."""
        for i in range(self.nav.count()):
            if self.nav.item(i).data(Qt.ItemDataRole.UserRole)==name:
                return i
        return -1
    def checklist_after_setup(self):
        """The first page to show: the checklist, once, right after this computer was set up."""
        if not self.display_settings.value(SHOW_CHECKLIST, False, type=bool):
            return 0
        row=self.page_row("Setup checklist")
        if row<0:
            return 0      # somebody else signed in first: the administrator still gets it
        self.display_settings.remove(SHOW_CHECKLIST)
        return row
    def open_page(self, page, tab="", section=""):
        """Go to a page (its id in the navigation), a tab of Settings and a section of Integrations. False when this account has none."""
        default={"cameras": "Live Gates", "gates": "Gates", "reports": "Reports", "settings": "Settings"}[page]
        row=self.page_row(api.nav_label(page, default))
        if row<0:
            return False
        self.nav.setCurrentRow(row); self._show_page(row)
        if not tab:
            return True
        tabs=self.pages[row].tabs
        for i in range(tabs.count()):
            if tabs.tabText(i) in (tab, screen_language.tr(tab)):
                tabs.setCurrentIndex(i)
                if section:
                    self.pages[row].integrations.open_section(section)
                return True
        return False
    def _current_page(self):
        idx=self.stack.currentIndex()
        if 0<=idx<len(self.pages):
            return self.pages[idx]
        return None
    def _text_editing(self):
        w=QApplication.focusWidget()
        return isinstance(w, (QLineEdit, QPlainTextEdit, QSpinBox, QDateEdit, QTimeEdit))
    def _install_shortcuts(self):
        def add_act(title, keys, slot, tip=""):
            act=QAction(title, self)
            seqs=keys if isinstance(keys, (list, tuple)) else [keys]
            act.setShortcuts([QKeySequence(k) for k in seqs])
            act.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            if tip:
                act.setStatusTip(tip)
            act.triggered.connect(slot)
            self.addAction(act)
            return act
        menu=self.menuBar().addMenu("&Actions")
        if not self.only_looks:
            menu.addAction(add_act("Add", "Ctrl+N", self._shortcut_add, "Add camera, gate, vehicle, or user"))
            menu.addAction(add_act("Edit", "Ctrl+E", self._shortcut_edit, "Edit the selected row"))
            menu.addAction(add_act("Delete", ["Delete", "Ctrl+Backspace"], self._shortcut_delete, "Delete the selected row"))
            menu.addSeparator()
            menu.addAction(add_act("Open gate", "F8", lambda: self._shortcut_barrier("open"), "Open the selected barrier"))
            menu.addAction(add_act("Close gate", "F9", lambda: self._shortcut_barrier("close"), "Close the selected barrier"))
            menu.addAction(add_act("Read plate and print ticket", "F6", lambda: self._shortcut_fallback("entry_fallback"),
                                   "The entry camera missed a car: read now and print its ticket"))
            menu.addAction(add_act("Scan ticket to exit", "F7", lambda: self._shortcut_fallback("exit_scan"),
                                   "Let a car out by scanning its ticket QR code"))
        refresh_action=add_act("Refresh", ["F5", "Ctrl+R"], self._shortcut_refresh, "Reload this page")
        menu.addAction(refresh_action)
        menu.addSeparator()
        if not self.only_looks:
            menu.addAction(add_act(
                "Repair / reconfigure deployment",
                "Ctrl+Shift+D",
                self._reconfigure_deployment,
                "Correct the saved Site Server, node, or database settings",
            ))
            menu.addSeparator()
        if not getattr(api, "signed_in_as_device", False):
            # An enrolled kiosk signs itself in again; only people switch accounts.
            menu.addAction(add_act("My sign-in…", [], self.my_sign_in, "Change your password, or turn on two-step sign-in"))
            menu.addAction(add_act("Sign out / Switch user", "Ctrl+L", self.sign_out,
                                   "Sign out and let someone else sign in. The lanes keep running."))
            self.user_button=QToolButton()
            self.user_button.setText(f"Signed in as {getattr(api, 'username', '') or '—'}  ·  Sign out")
            self.user_button.setAccessibleName("Sign out or switch user")
            self.user_button.setToolTip("Sign out and let someone else sign in (Ctrl+L). The lanes keep running.")
            self.user_button.clicked.connect(self.sign_out)
            self.statusBar().addPermanentWidget(self.user_button)
        menu.addSeparator()
        help_action=add_act("Keyboard shortcuts", ["F1", "Ctrl+/"], self._shortcut_help)
        menu.addAction(help_action)
        self.finish_shell(refresh_action, help_action)
        self._install_language_menu()

    def _install_language_menu(self):
        """View › Language: this computer's screen language, kept across restarts."""
        if getattr(api, "signed_in_as_device", False):
            return   # a kiosk follows the site's language
        menu=self.view_menu.addMenu("Language")
        group=QActionGroup(self); group.setExclusive(True)
        chosen=screen_language.saved_choice()
        self.language_actions={}
        for choice, label in (("site", "Follow the site setting"),) + screen_language.LANGUAGES:
            action=QAction(screen_language.tr(label), self); action.setCheckable(True)
            action.setChecked(choice==chosen)
            action.triggered.connect(lambda checked=False, value=choice: self.change_screen_language(value))
            group.addAction(action); menu.addAction(action)
            self.language_actions[choice]=action
    def change_screen_language(self, choice):
        """Save the choice and rebuild the window in that language; lanes keep running."""
        if choice==screen_language.saved_choice() and screen_language.resolve(choice)==screen_language.current():
            return None
        screen_language.save_choice(choice)
        screen_language.set_language(screen_language.resolve(choice))
        app=QApplication.instance()
        quit_on_close=app.quitOnLastWindowClosed()
        app.setQuitOnLastWindowClosed(False)
        try:
            index=self.nav.currentRow()
            replacement=present_main_window(MainWindow(), kiosk=False)
            if 0 <= index < replacement.nav.count():
                replacement.nav.setCurrentRow(index); replacement._show_page(index)
            self.close()
            return replacement
        finally:
            app.setQuitOnLastWindowClosed(quit_on_close)
    def my_sign_in(self):
        from app.desktop.sign_in import MySignInDialog
        MySignInDialog(self).exec()
    def sign_out(self):
        """End this account's session and show the sign-in dialog again.

        The window is rebuilt for whoever signs in next, so its pages follow
        the new account's permissions (operator <-> admin). Gates, cameras
        and recognition run in the Site Service, not in this window, so the
        lanes are not interrupted. Cancelling the sign-in closes the app.
        """
        app=QApplication.instance()
        quit_on_close=app.quitOnLastWindowClosed()
        app.setQuitOnLastWindowClosed(False)   # no visible window while the dialog is up
        try:
            api.logout()
            self.hide()
            login=Login(kiosk_station=False)
            if login.exec()!=QDialog.DialogCode.Accepted:
                self.close()
                app.quit()
                return None
            apply_site_screen_language()
            replacement=present_main_window(MainWindow(), kiosk=False)
            self.close()
            return replacement
        finally:
            app.setQuitOnLastWindowClosed(quit_on_close)

    def _reconfigure_deployment(self):
        from app.deployment import installer_role_lock, load_deployment_config
        from app.desktop.api import configure_base_url
        from app.desktop.setup import SetupWizard

        current = load_deployment_config()
        wizard = SetupWizard(current, parent=self, role_locked=installer_role_lock() or current.role)
        if wizard.exec() != QDialog.DialogCode.Accepted:
            return
        updated = load_deployment_config()
        configure_base_url()
        try:
            if updated.runs_local_gate_runtime:
                from app.desktop.launch import restart_background_services

                restart_background_services(config=updated)
        except Exception as exc:
            QMessageBox.critical(
                self,
                "Deployment saved but runtime could not restart",
                f"The new configuration was saved, but local services did not restart.\n\n{exc}\n\n"
                "Close and reopen SmartPark Edge after correcting the configuration.",
            )
            return
        QMessageBox.information(
            self,
            "Deployment updated",
            "The deployment configuration was saved and local services restarted. SmartPark Edge will close; reopen it to sign in with the repaired configuration.",
        )
        QApplication.instance().quit()
    def _call_page(self, names):
        page=self._current_page()
        if page is None:
            return False
        for name in names:
            fn=getattr(page, name, None)
            if callable(fn):
                fn()
                return True
        return False
    def _shortcut_add(self):
        if self._text_editing():
            return
        if not self._call_page(("add_camera", "add_gate", "add_user", "add")):
            QMessageBox.information(self, "Add", "Open Cameras, Gates, Vehicles, or Users to add.")
    def _shortcut_edit(self):
        if self._text_editing():
            return
        if not self._call_page(("edit_camera", "edit_gate", "edit_user", "edit")):
            QMessageBox.information(self, "Edit", "Select a row on Cameras, Gates, Vehicles, or Users.")
    def _shortcut_delete(self):
        if self._text_editing():
            return
        if not self._call_page(("delete_selected", "delete_camera", "delete_gate", "delete_user", "delete")):
            QMessageBox.information(self, "Delete", "Select a row on Cameras, Gates, Vehicles, or Users.")
    def _shortcut_refresh(self):
        if self._text_editing():
            return
        self._call_page(("refresh",))
    def _shortcut_fallback(self, method):
        if self._text_editing():
            return
        page=self._current_page()
        if isinstance(page, Cameras) and page._live_visible():
            pane=page.shortcut_pane()
            if pane is None:
                QMessageBox.information(self, "Lane fallback", "Click the live camera of that lane side first, or press 1 / 2.")
                return
            getattr(pane, method)()
            return
        QMessageBox.information(self, "Lane fallback", "Open Live Gates and select the entry or exit camera.")
    def _shortcut_barrier(self, action):
        if self._text_editing():
            return
        page=self._current_page()
        if isinstance(page, Cameras):
            if page._live_visible():
                pane=page.shortcut_pane()
                if pane is None:
                    QMessageBox.information(self, "Barrier", "Click a live camera first, or press 1 / 2. F8 and F9 pulse that side only — never both.")
                    return
                pane.command_barrier(action)
                return
            page.command_barrier(action)
            return
        if isinstance(page, Gates):
            gate, side=page.shortcut_side()
            if not gate:
                QMessageBox.information(self, "Barrier", "Select a gate row first.")
                return
            if not side:
                QMessageBox.information(self, "Barrier", "This lane has two sides. Press 1 for entry or 2 for exit, then F8 / F9.")
                return
            page.command_gate(gate["id"], side, action)
            return
        QMessageBox.information(self, "Barrier", "Open Live Gates or Gates, then select one side.")
    def _shortcut_help(self):
        if self.only_looks:
            QMessageBox.information(
                self, "Keyboard shortcuts",
                "Ctrl+K    Find a workspace page\n"
                "Ctrl++ / Ctrl+-    Resize text (Ctrl+0 to reset)\n"
                "F5        Refresh this page\n"
                "F11       Focus workspace / restore navigation\n"
                "Ctrl+M    Hide / restore menu bar\n"
                "Ctrl+L    Sign out or switch user\n"
                "F1        This help",
            )
            return
        QMessageBox.information(
            self,
            "Keyboard shortcuts",
            "Ctrl+K    Find a workspace page\n"
            "Ctrl++ / Ctrl+-    Resize text (Ctrl+0 to reset)\n"
            "Ctrl+N    Add camera, gate, vehicle, or user\n"
            "Ctrl+E    Edit the selected row\n"
            "Delete    Delete the selected row\n"
            "F5        Refresh this page\n"
            "F11       Focus workspace / restore navigation\n"
            "Ctrl+M    Hide / restore menu bar\n"
            "Ctrl+Shift+D    Repair / reconfigure deployment\n"
            "F8        Open only the highlighted camera or armed gate side\n"
            "F9        Close only the highlighted camera or armed gate side\n"
            "F6        Entry camera missed a car: read the plate now and print its ticket\n"
            "F7        Exit: let a car out by scanning its ticket QR code\n"
            "1 / 2     Select live camera 1 or 2, or gate entry / exit\n"
            "F1        This help",
        )
