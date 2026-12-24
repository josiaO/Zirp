"""Desktop reports, backup, and plain-language health.

The browser desk already exposes these. This module is the same operator path
for the Windows desktop client.
"""

from __future__ import annotations

from PySide6.QtCore import QDate
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from .api import api
from .common import run_task, show_status
from .presentation import label_for
from app.branding import PRODUCT_NAME

BACKUP_TIMEOUT = 2 * 3600


REPORTS = (
    ("overview", "Overview"),
    ("payments", "Payments"),
    ("outstanding", "Cars still inside or owing"),
    ("daily", "Takings by day"),
    ("operators", "Cash by operator"),
    ("accuracy", "Plate reading accuracy"),
    ("exceptions", "Manual actions and corrections"),
    ("seasons", "Season tickets"),
)


def link_banner(live: dict | None, error: str | None = None) -> tuple[str, str]:
    """(level, text) for the main-window banner: "" when everything is fine.

    level is "down" (red) or "slow" (amber). The text always tells the
    operator what to do, so a lane never fails silently.
    """
    if error:
        return ("down", "Site Service is not responding. Lanes cannot check parking sessions or open "
                        "automatically. Use the receipt QR at the kiosk, or open the gate manually and note the plate.")
    link = (live or {}).get("db_link") or {}
    state = str(link.get("state") or "").upper()
    if state == "DOWN":
        seconds = int(float(link.get("seconds_in_state") or 0))
        return ("down", f"{link.get('operator_message') or 'Server link down.'} (for {seconds} s)")
    if state == "SLOW":
        return ("slow", f"Server link slow ({link.get('latency_ms')} ms). Decisions may take a few seconds.")
    return ("", "")


def manual_open_banner(rows: list[dict] | None) -> str:
    """Text for the red manual-open banner: "" when nothing is waiting.

    Shows the newest unacknowledged opening in full (lane, plate, what it
    owed, who opened it) and a count of the rest.
    """
    rows = [row for row in (rows or []) if isinstance(row, dict) and not row.get("acknowledged")]
    if not rows:
        return ""
    newest = rows[0]
    plate = newest.get("plate") or "UNIDENTIFIED car"
    owed = float(newest.get("amount_owed") or 0)
    currency = newest.get("currency") or ""
    money = f"owed {currency} {owed:,.0f}" if owed > 0 else ("no fee owed" if newest.get("session_id") else "no parking visit found")
    who = newest.get("operator") or ("nobody in Zirp" if newest.get("source") == "UNCOMMANDED" else "unknown")
    lead = "Barrier rose without a Zirp command" if newest.get("source") == "UNCOMMANDED" else "Manual barrier open"
    if not newest.get("command_ok", True):
        lead = "Manual open attempted (barrier command FAILED)"
    text = f"{lead}: {newest.get('lane') or 'lane'} · {plate} · {money} · by {who}"
    if newest.get("reason"):
        text += f' · "{newest["reason"]}"'
    if len(rows) > 1:
        text += f"   (+{len(rows) - 1} more waiting)"
    return text


def clock_summary(server_clock: dict | None, workstation_clock: dict | None) -> str:
    """One line for System Health: is every clock within the 2 s budget?"""
    parts = []
    for name, clock in (("Gate PC vs database", server_clock), ("This computer vs Site Server", workstation_clock)):
        if not isinstance(clock, dict) or clock.get("skew_seconds") is None:
            continue
        mark = "OK" if clock.get("ok") else "CHECK"
        parts.append(f"{name}: {float(clock['skew_seconds']):+.1f} s ({mark})")
    if isinstance(server_clock, dict) and server_clock.get("source") == "local-database":
        parts.insert(0, "Database on this computer: one clock")
    return "Clocks — " + " · ".join(parts) if parts else ""


def health_sentences(details: dict | None, live: dict | None = None) -> str:
    details = details or {}
    live = live or {}
    status = str(details.get("status") or details.get("state") or live.get("state") or "ok")
    lines = [f"The site is {status.replace('_', ' ')}."]
    lanes = list(((details.get("recognition_runtime") or {}).get("cameras") or []))
    lanes += list(((details.get("recognition_worker") or {}).get("cameras") or []))
    for lane in lanes:
        if isinstance(lane, dict) and lane.get("frame_age_alarm"):
            lines.append(
                f"Camera {lane.get('camera_id')}: frames wait {lane.get('frame_age_at_consumption_ms_p95')} ms "
                "before recognition (budget 300 ms). The PC may be overloaded."
            )
    watchdog = details.get("watchdog")
    if isinstance(watchdog, dict) and watchdog.get("ok") is False:
        for problem in (watchdog.get("problems") or [])[:4]:
            lines.append(f"Watchdog: {problem.get('component')} — {problem.get('detail')}.")
    for clock in (details.get("clock"), details.get("workstation_clock")):
        if isinstance(clock, dict) and clock.get("ok") is False and clock.get("warning"):
            lines.append(str(clock["warning"]))
    hvx = details.get("hvx_host") or {}
    if hvx.get("ok"):
        lines.append("The camera host that talks to HVX cameras is running.")
    elif hvx.get("required") is False or hvx.get("supported") is False:
        lines.append("This computer does not run the Windows HVX camera host. IP cameras can still be used.")
    elif details.get("hvx_host"):
        lines.append("The HVX camera host is not responding. Parking can continue on cameras that do not need it.")
    modules = (details.get("modules") or {}).get("components") or details.get("modules") or {}
    if isinstance(modules, dict):
        for key, item in modules.items():
            if key in {"components", "profile", "enabled_modules"}:
                continue
            state = ""
            if isinstance(item, dict):
                state = str(item.get("state") or item.get("status") or "")
            elif isinstance(item, str):
                state = item
            if not state:
                continue
            label = str(key).replace("_", " ")
            lower = state.lower()
            if "disabled" in lower or lower in {"n/a", "neutral"}:
                lines.append(f"{label} is turned off. That is normal when you are not using it.")
            elif any(word in lower for word in ("ok", "ready", "healthy")):
                lines.append(f"{label} is working.")
            else:
                lines.append(f"{label} needs attention ({state}).")
    if len(lines) == 1:
        lines.append("No extra warnings.")
    return "\n".join(lines)


def format_sheet(sheet: dict | None) -> str:
    if not sheet:
        return "That report is not in this pack."
    lines = [str(sheet.get("title") or "Report"), ""]
    if sheet.get("note"):
        lines += [str(sheet["note"]), ""]
    for section in sheet.get("sections") or []:
        lines.append(str(section.get("title") or ""))
        for row in section.get("rows") or []:
            lines.append(f"  {row.get('label')}: {row.get('value')}")
        lines.append("")
    columns = sheet.get("columns") or []
    if columns:
        lines.append(" | ".join(str(column.get("label") or "") for column in columns))
        rows = sheet.get("rows") or []
        if not rows:
            lines.append("Nothing in this period.")
        for row in rows:
            lines.append(" | ".join(str(row.get(column.get("key"), "")) for column in columns))
    return "\n".join(lines).strip() + "\n"


def print_text(parent, title: str, body: str) -> None:
    try:
        from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        printer = QPrinter()
        dialog = QPrintDialog(printer, parent)
        dialog.setWindowTitle(title)
        if dialog.exec():
            doc = QTextDocument()
            doc.setPlainText(body or "")
            doc.print_(printer)
            return
    except Exception as exc:
        QMessageBox.warning(parent, title, f"Printing is not available on this computer.\n\n{exc}")


def backup_lines(status: dict) -> list[str]:
    """What the Backup part says about each kind of copy, problems first."""
    lines = list(status.get("warnings") or [])
    lines.append(f"{status.get('offline_message') or ''} {status.get('cloud_message') or ''}".strip())
    if status.get("copy_enabled"):
        when = str(status.get("last_copy_at") or "")[:10]
        lines.append(f"Copied to {status.get('copy_folder')} on {when}." if when else "Not copied to the other place yet.")
        if status.get("last_copy_error"):
            lines.append(status["last_copy_error"])
    if status.get("last_test_message") and status.get("last_test_ok") is not False:
        lines.append(f"{str(status.get('last_test_at') or '')[:10]}: {status['last_test_message']}")
    return [line for line in lines if line]


class ReportsPage(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        title = QLabel("Reports")
        title.setStyleSheet("font-size:24px;font-weight:700")
        layout.addWidget(title)
        note = QLabel("Print or download the report a cashier, a supervisor, or an auditor needs. Plate accuracy counts stored reads. It does not change when a gate opens.")
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.kind = QComboBox()
        for key, label in REPORTS:
            self.kind.addItem(label, key)
        # Date pickers sized to a date: the text boxes used to stretch across
        # the whole window. ``.text()`` still gives "yyyy-MM-dd".
        self.start = QDateEdit(QDate.currentDate()); self.end = QDateEdit(QDate.currentDate())
        for field in (self.start, self.end):
            field.setCalendarPopup(True)
            field.setDisplayFormat("yyyy-MM-dd")
            field.setMinimumWidth(field.fontMetrics().horizontalAdvance("2026-12-31") + 48)
        show = QPushButton("Show report")
        show.clicked.connect(self.show_report)
        print_one = QPushButton("Print this report")
        print_one.clicked.connect(self.print_current)
        print_all = QPushButton("Print all")
        print_all.clicked.connect(self.print_pack)
        download = QPushButton("Download this report")
        download.clicked.connect(self.download)
        for widget in (
            label_for("&Report", self.kind), self.kind,
            label_for("&From", self.start), self.start,
            label_for("&To", self.end), self.end,
            show,
        ):
            row.addWidget(widget)
        row.addStretch()
        layout.addLayout(row)
        report_actions = QHBoxLayout()
        self.show_btn, self.download_btn = show, download
        for widget in (print_one, print_all, download):
            report_actions.addWidget(widget)
        report_actions.addStretch()
        layout.addLayout(report_actions)
        self.body = QPlainTextEdit()
        self.body.setAccessibleName("Report contents")
        self.body.setPlaceholderText("Choose a report and date range, then select Show report.")
        self.body.setReadOnly(True)
        layout.addWidget(self.body, 1)
        # Backup is the desk's work: someone who only reads reports does not see it.
        backup = QWidget()
        layout.addWidget(backup)
        layout = QVBoxLayout(backup)
        layout.setContentsMargins(0, 0, 0, 0)
        backup_title = QLabel("Backup")
        backup_title.setStyleSheet("font-size:18px;font-weight:700")
        layout.addWidget(backup_title)
        self.backup_status = QLabel("Checking backup…")
        self.backup_status.setWordWrap(True)
        layout.addWidget(self.backup_status)
        form = QFormLayout()
        self.days = QLineEdit("7")
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://backup.example/smartpark")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.hours = QLineEdit("24")
        self.enabled = QComboBox()
        self.enabled.addItem("Off", False)
        self.enabled.addItem("On", True)
        form.addRow("Remind me to save a file every (days)", self.days)
        form.addRow("Cloud address", self.url)
        form.addRow("Cloud token", self.token)
        form.addRow("Cloud every (hours)", self.hours)
        form.addRow("Cloud backup", self.enabled)
        self.copy_folder = QLineEdit()
        self.copy_folder.setPlaceholderText(r"\\computer\share\Zirp   or   E:\Zirp")
        self.copy_user = QLineEdit()
        self.copy_user.setPlaceholderText("Only if the network folder asks for one")
        self.copy_password = QLineEdit()
        self.copy_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.copy_enabled = QComboBox()
        self.copy_enabled.addItem("Off", False)
        self.copy_enabled.addItem("On", True)
        form.addRow("Copy every night to (another computer or disk)", self.copy_folder)
        form.addRow("User name for that folder", self.copy_user)
        form.addRow("Password for that folder", self.copy_password)
        form.addRow("Nightly copy", self.copy_enabled)
        layout.addLayout(form)
        actions = QHBoxLayout()
        save = QPushButton("Save backup schedule")
        save.clicked.connect(self.save_backup)
        offline = QPushButton("Download offline backup")
        offline.clicked.connect(self.download_backup)
        cloud = QPushButton("Run cloud backup now")
        cloud.clicked.connect(self.run_cloud)
        copy_now = QPushButton("Copy now")
        copy_now.clicked.connect(self.run_copy)
        snooze = QPushButton("Remind me tomorrow")
        snooze.clicked.connect(self.snooze)
        manage = api.can("settings.manage")
        self.save_btn, self.offline_btn, self.cloud_btn, self.copy_btn, self.snooze_btn = save, offline, cloud, copy_now, snooze
        for button in (save, offline, copy_now, cloud):
            button.setVisible(manage)
            actions.addWidget(button)
        actions.addWidget(snooze)
        actions.addStretch()
        layout.addLayout(actions)
        self.pack = None
        self.backup_type = "dump"
        backup.setVisible(api.can("dashboard.view") or manage)
        if api.can("dashboard.view") or manage:
            self._load_backup()

    def _range(self) -> str:
        start = self.start.text().strip()
        end = self.end.text().strip()
        bits = []
        if start:
            bits.append(f"start={start}")
        if end:
            bits.append(f"end={end}")
        return ("?" + "&".join(bits)) if bits else ""

    def show_report(self):
        self.body.setPlainText("Preparing the report…")
        def failed(message, _exc):
            self.body.setPlainText(message)
            QMessageBox.warning(self, "Reports", message)
        run_task(self, lambda: api.get(f"/reports/summary{self._range()}", timeout=20), self._show_pack,
                 buttons=getattr(self, "show_btn", None), busy_text="Preparing…", on_error=failed)

    def _show_pack(self, pack):
        self.pack = pack or {}
        kind = self.kind.currentData()
        sheet = next((item for item in (self.pack.get("reports") or []) if item.get("id") == kind), None)
        self.body.setPlainText(format_sheet(sheet))

    def print_current(self):
        if not self.body.toPlainText().strip():
            QMessageBox.information(self, "Reports", "Show a report first.")
            return
        print_text(self, f"{PRODUCT_NAME} report", self.body.toPlainText())

    def print_pack(self):
        sheets = (self.pack or {}).get("reports") or []
        if not sheets:
            QMessageBox.information(self, "Reports", "Show a report first, then print all.")
            return
        print_text(self, f"{PRODUCT_NAME} audit pack", "\n\n".join(format_sheet(sheet) for sheet in sheets))

    def download(self):
        kind = self.kind.currentData() or "payments"
        query = self._range()
        joiner = "&" if query else "?"
        def save(data):
            path, _ = QFileDialog.getSaveFileName(self, "Save report", f"smartpark-{kind}.csv", "CSV (*.csv)")
            if not path:
                return
            with open(path, "wb") as handle:
                handle.write(data)
            QMessageBox.information(self, "Reports", f"Saved {path}")
        run_task(self, lambda: api.get_bytes(f"/reports/export.csv{query}{joiner}kind={kind}", timeout=20), save,
                 buttons=getattr(self, "download_btn", None), busy_text="Downloading…", title="Reports")

    def _apply_backup(self, status: dict):
        status = status or {}
        self.backup_status.setText("\n".join(backup_lines(status)))
        self.backup_type = status.get("file_type") or self.backup_type
        self.days.setText(str(status.get("reminder_days") or 7))
        self.url.setText(status.get("cloud_url") or "")
        self.hours.setText(str(status.get("cloud_interval_hours") or 24))
        self.enabled.setCurrentIndex(1 if status.get("cloud_enabled") else 0)
        self.copy_folder.setText(status.get("copy_folder") or "")
        self.copy_user.setText(status.get("copy_user") or "")
        self.copy_enabled.setCurrentIndex(1 if status.get("copy_enabled") else 0)
        for field, known in ((self.token, "cloud_token_set"), (self.copy_password, "copy_password_set")):
            field.setPlaceholderText("Saved. Leave blank to keep it" if status.get(known) else "")

    def _load_backup(self):
        run_task(self, lambda: api.get("/backup"), self._apply_backup,
                 on_error=lambda message, _e: self.backup_status.setText(message))

    def save_backup(self):
        payload = {
            "reminder_days": int(self.days.text() or "7"),
            "cloud_url": self.url.text().strip(),
            "cloud_interval_hours": int(self.hours.text() or "24"),
            "cloud_enabled": self.enabled.currentIndex() == 1,
            "copy_folder": self.copy_folder.text().strip(),
            "copy_user": self.copy_user.text().strip(),
            "copy_enabled": self.copy_enabled.currentIndex() == 1,
        }
        if self.copy_password.text():
            payload["copy_password"] = self.copy_password.text()
        if self.token.text():
            payload["cloud_token"] = self.token.text()
        def done(status):
            self._apply_backup(status)
            self.token.clear()
            self.copy_password.clear()
            show_status(self, "Backup schedule saved.")
        run_task(self, lambda: api.patch("/backup", payload), done, buttons=self.save_btn, busy_text="Saving…", title="Backup")

    def download_backup(self):
        kind = self.backup_type
        path, _ = QFileDialog.getSaveFileName(self, "Save offline backup", f"smartpark-backup.{kind}", f"Backup (*.{kind})")
        if not path:
            return
        def saved(_path):
            self._load_backup()
            QMessageBox.information(self, "Backup", f"Saved {path}")
        # The server first makes the backup, then sends it: a big site takes minutes, not seconds.
        run_task(self, lambda: api.download("/backup/download", path, timeout=BACKUP_TIMEOUT), saved,
                 buttons=self.offline_btn, busy_text="Preparing backup…", title="Backup")

    def run_cloud(self):
        run_task(self, lambda: api.post("/backup/cloud", {}, timeout=BACKUP_TIMEOUT), self._apply_backup,
                 buttons=self.cloud_btn, busy_text="Uploading…", title="Backup")

    def run_copy(self):
        run_task(self, lambda: api.post("/backup/copy", {}, timeout=BACKUP_TIMEOUT), self._apply_backup,
                 buttons=self.copy_btn, busy_text="Copying…", title="Backup", on_error=self._copy_failed)

    def _copy_failed(self, message, _exc):
        QMessageBox.warning(self, "Backup", message)
        self._load_backup()

    def snooze(self):
        run_task(self, lambda: api.post("/backup/snooze", {}), self._apply_backup,
                 buttons=self.snooze_btn, busy_text="Snoozing…", title="Backup")
