"""Desktop reports, backup, and plain-language health.

The browser desk already exposes these. This module is the same operator path
for the Windows desktop client.
"""

from __future__ import annotations

from html import escape
from urllib.parse import urlencode

from PySide6.QtCore import QDate, Signal
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QProgressBar,
    QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

from .api import Cancelled, api
from .common import run_task, show_status
from .i18n import tr
from .presentation import label_for
from app.branding import PRODUCT_NAME
from .states import FreshnessLabel, StatePanel, hint, problem, say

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


# The two reports the server puts together itself: address, title, the field it takes and how a date is written there.
SITE_REPORTS = {"daily-close": ("Daily close report", "day", "yyyy-MM-dd"), "monthly": ("Monthly report", "month", "yyyy-MM")}


def site_report_html(report: dict) -> str:
    """The report's tables. Every text is escaped: names come from people."""
    text = lambda value: escape(str(value if value is not None else ""))  # noqa: E731
    out = [f"<h2>{text(report.get('title'))}</h2><p>{text(report.get('site'))}<br>{text(report.get('period'))}<br>"
           f"Amounts in {text(report.get('currency'))}. Made {text(report.get('made'))}.</p>"]
    for part in report.get("sections") or []:
        sides = ["right" if column.get("number") else "left" for column in part["columns"]]
        line = lambda cells, tag: "<tr>" + "".join(f'<{tag} align="{side}">{text(cell)}</{tag}>' for side, cell in zip(sides, cells)) + "</tr>"  # noqa: E731
        out.append(f"<h3>{text(part['title'])}</h3>")
        if part["rows"]:
            rows = [line([column["label"] for column in part["columns"]], "th"), *(line(row, "td") for row in part["rows"])]
            if part.get("total"):
                rows.append(line(part["total"], "th"))
            out.append('<table cellspacing="0" cellpadding="5" border="1" style="border-collapse:collapse">' + "".join(rows) + "</table>")
        else:
            out.append("<p>Nothing in this period.</p>")
        if part.get("note"):
            out.append(f"<p>{text(part['note'])}</p>")
    return "".join(out)


def print_text(parent, title: str, body: str, *, html: bool = False) -> None:
    try:
        from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        printer = QPrinter()
        dialog = QPrintDialog(printer, parent)
        dialog.setWindowTitle(title)
        if dialog.exec():
            doc = QTextDocument()
            (doc.setHtml if html else doc.setPlainText)(body or "")
            doc.print_(printer)
            return
    except Exception as exc:
        problem(parent, title, f"Printing is not available on this computer.\n\n{exc}")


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


class ExportBar(QWidget):
    """A file on its way from the server: how far it is, and a way to stop it."""

    _moved = Signal(object, object)

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.text = QLabel("")
        self.bar = QProgressBar()
        self.bar.setMaximumWidth(260)
        self.bar.setTextVisible(False)
        self.stop_btn = QPushButton("Cancel")
        self.stop_btn.clicked.connect(self._stop)
        for widget in (self.text, self.bar, self.stop_btn):
            row.addWidget(widget)
        row.addStretch()
        self._stopped = False
        self._moved.connect(self._show)
        self.hide()

    def run(self, owner, path, target, button, *, timeout, title, done) -> None:
        self._stopped = False
        self.bar.setRange(0, 0)
        self.text.setText("The Site Server is preparing the file…")
        self.stop_btn.setEnabled(True)
        self.show()

        def moved(got, total):
            self._moved.emit(got, total)
            return not self._stopped

        def finished(_target):
            self.hide()
            say(owner, title, tr("Saved {}").format(target))
            done()

        def failed(message, exc):
            self.hide()
            if isinstance(exc, Cancelled):
                say(owner, title, message)
            else:
                problem(owner, title, message, exc)

        run_task(owner, lambda: api.download(path, target, timeout=timeout, progress=moved), finished,
                 buttons=button, busy_text="Saving…", on_error=failed)

    def _show(self, got, total) -> None:
        if self._stopped:
            return
        size = lambda number: f"{number / 1048576:,.1f} MB"  # noqa: E731
        self.text.setText(tr("Saving: {} of {}").format(size(got), size(total)) if total else tr("Saving: {}").format(size(got)))
        self.bar.setRange(0, 1000 if total else 0)
        self.bar.setValue(int(1000 * got / total) if total else 0)

    def _stop(self) -> None:
        self._stopped = True
        self.stop_btn.setEnabled(False)
        self.text.setText("Stopping…")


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
        self.kind.currentIndexChanged.connect(self._fields)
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
        download = QPushButton("Save as CSV")
        download.clicked.connect(lambda: self.download("csv"))
        self.pdf_btn = QPushButton("Save as PDF")
        self.pdf_btn.clicked.connect(lambda: self.download("pdf"))
        self.start_label, self.end_label = label_for("&From", self.start), label_for("&To", self.end)
        for widget in (label_for("&Report", self.kind), self.kind, self.start_label, self.start, self.end_label, self.end):
            row.addWidget(widget)
        row.addStretch()
        layout.addLayout(row)
        # Filters: filled when the server has said what there is to choose from.
        self.filters: dict[str, QComboBox] = {}
        self.filter_row = QWidget()
        filters = QHBoxLayout(self.filter_row); filters.setContentsMargins(0, 0, 0, 0)
        for name, label, every in (("site", "Site", "All sites"), ("gate", "Gate", "All gates"), ("taker", "Taken by", "Everyone"),
                                   ("method", "Method", "All methods")):
            box = self.filters[name] = QComboBox()
            box.addItem(every, "")
            box.setAccessibleName(label)
            part = QWidget(); one = QHBoxLayout(part); one.setContentsMargins(0, 0, 8, 0)
            one.addWidget(label_for(label, box)); one.addWidget(box)
            filters.addWidget(part)
        filters.addStretch()
        layout.addWidget(self.filter_row)
        self._field("site").setVisible(False)          # only where there are several
        report_actions = QHBoxLayout()
        self.show_btn, self.download_btn = show, download
        self.print_all = print_all
        for widget in (show, print_one, print_all, download, self.pdf_btn):
            report_actions.addWidget(widget)
        report_actions.addStretch()
        layout.addLayout(report_actions)
        self.body = QTextEdit()
        self.body.setAccessibleName("Report contents")
        self.body.setPlaceholderText("Choose a report and date range, then select Show report.")
        self.body.setReadOnly(True)
        self.body.setMinimumHeight(400)
        self.export = ExportBar()
        layout.addWidget(self.export)
        self.fresh = FreshnessLabel(amber=3600, red=86400)      # a report is of its moment; it says when it was made
        layout.addWidget(self.fresh)
        self.state = StatePanel(self.body, what="Reports", freshness=self.fresh, loading="Preparing the report…")
        layout.addWidget(self.state, 1)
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
        self.shown_html = ""
        run_task(self, lambda: api.get("/reports/options"), self._apply_options, on_error=lambda _message, _exc: None)
        self.backup_type = "dump"
        backup.setVisible(api.can("dashboard.view") or manage)
        if api.can("dashboard.view") or manage:
            self._load_backup()

    def _apply_options(self, options):
        """The site's day, what the filters offer, and the two site reports for those who may read them."""
        options = options or {}
        today = QDate.fromString(str(options.get("today") or ""), "yyyy-MM-dd")
        if today.isValid():
            for field in (self.start, self.end):
                if field.date() == QDate.currentDate():
                    field.setDate(today)
        for name, rows in (("site", [(row["name"], str(row["id"])) for row in options.get("sites") or []]),
                           ("gate", [(row["name"], str(row["id"])) for row in options.get("gates") or []]),
                           ("taker", [(row["name"], row["key"]) for row in options.get("people") or []]),
                           ("method", [(row, row) for row in options.get("methods") or []])):
            for label, key in rows:
                self.filters[name].addItem(label, key)
        self._field("site").setVisible(len(options.get("sites") or []) > 1)
        if options.get("site_reports"):
            for place, (key, (label, _field, _written)) in enumerate(SITE_REPORTS.items()):
                self.kind.insertItem(place, label, key)
            self.kind.setCurrentIndex(0)
        self._fields()

    def _field(self, name: str) -> QWidget:
        return self.filters[name].parentWidget()

    def _fields(self, *_):
        """A site report takes one day or month and the site, the lists take a period and every filter."""
        single = self.kind.currentData() in SITE_REPORTS
        month = self.kind.currentData() == "monthly"
        self.start.setDisplayFormat("yyyy-MM" if month else "yyyy-MM-dd")
        self.start_label.setText("&Month" if month else "&Day" if single else "&From")
        for widget in (self.end_label, self.end, self.print_all, self._field("gate"), self._field("taker"), self._field("method")):
            widget.setVisible(not single)

    def _range(self) -> str:
        """The period and the filters. For a site report only its day or month, and the site."""
        chosen = {name: box.currentData() for name, box in self.filters.items() if box.currentData()}
        if self.kind.currentData() in SITE_REPORTS:
            _label, field, written = SITE_REPORTS[self.kind.currentData()]
            found = {field: self.start.date().toString(written), **({"site": chosen["site"]} if "site" in chosen else {})}
        else:
            found = {"start": self.start.date().toString("yyyy-MM-dd"), "end": self.end.date().toString("yyyy-MM-dd"), **chosen}
        return "?" + urlencode(found)

    def _show_site_report(self, report):
        self.shown_html = site_report_html(report or {})
        self.body.setHtml(self.shown_html)
        self.state.show_ready()

    def show_report(self):
        self.shown_html = ""
        self.body.clear()
        self.state.has_data = False         # another report: the last one does not belong under this title
        self.state.show_loading()
        def failed(message, exc):
            self.state.show_error(exc or message, self.show_report)
        kind, query = self.kind.currentData(), self._range()
        if kind in SITE_REPORTS:
            run_task(self, lambda: api.get(f"/reports/{kind}{query}", timeout=30), self._show_site_report,
                     buttons=self.show_btn, busy_text="Preparing…", on_error=failed)
            return
        run_task(self, lambda: api.get(f"/reports/summary{query}", timeout=20), self._show_pack,
                 buttons=getattr(self, "show_btn", None), busy_text="Preparing…", on_error=failed)

    def _show_pack(self, pack):
        self.pack = pack or {}
        kind = self.kind.currentData()
        sheet = next((item for item in (self.pack.get("reports") or []) if item.get("id") == kind), None)
        self.body.setPlainText(format_sheet(sheet))
        if sheet and sheet.get("columns") and not sheet.get("rows") and not sheet.get("sections"):
            if any(box.currentData() for box in self.filters.values()):
                self.state.show_no_match(self._clear_filters)
            else:
                self.state.show_empty("Nothing was recorded on these days. Choose other days above.")
            return
        self.state.show_ready()

    def _clear_filters(self):
        for box in self.filters.values():
            box.setCurrentIndex(0)
        self.show_report()

    def print_current(self):
        if not self.body.toPlainText().strip():
            hint(self, "Reports", "Show a report first.")
            return
        if self.shown_html:
            print_text(self, f"{PRODUCT_NAME} report", self.shown_html, html=True)
            return
        print_text(self, f"{PRODUCT_NAME} report", self.body.toPlainText())

    def print_pack(self):
        sheets = (self.pack or {}).get("reports") or []
        if not sheets:
            hint(self, "Reports", "Show a report first, then print all.")
            return
        print_text(self, f"{PRODUCT_NAME} audit pack", "\n\n".join(format_sheet(sheet) for sheet in sheets))

    def download(self, form: str = "csv"):
        kind, query = self.kind.currentData() or "payments", self._range()
        if kind in SITE_REPORTS:
            path_, name = f"/reports/{kind}{query}&format={form}", f"zirp-{kind}-{self.start.text()}.{form}"
        else:
            path_, name = f"/reports/export.{form}{query}&kind={kind}", f"smartpark-{kind}.{form}"
        path, _ = QFileDialog.getSaveFileName(self, "Save report", name, f"{form.upper()} (*.{form})")
        if path:
            self.export.run(self, path_, path, self.pdf_btn if form == "pdf" else self.download_btn, timeout=180, title="Reports",
                            done=lambda: None)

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
        # The server first makes the backup, then sends it: a big site takes minutes, not seconds.
        self.export.run(self, "/backup/download", path, self.offline_btn, timeout=BACKUP_TIMEOUT, title="Backup", done=self._load_backup)

    def run_cloud(self):
        run_task(self, lambda: api.post("/backup/cloud", {}, timeout=BACKUP_TIMEOUT), self._apply_backup,
                 buttons=self.cloud_btn, busy_text="Uploading…", title="Backup")

    def run_copy(self):
        run_task(self, lambda: api.post("/backup/copy", {}, timeout=BACKUP_TIMEOUT), self._apply_backup,
                 buttons=self.copy_btn, busy_text="Copying…", title="Backup", on_error=self._copy_failed)

    def _copy_failed(self, message, _exc):
        problem(self, "Backup", message)
        self._load_backup()

    def snooze(self):
        run_task(self, lambda: api.post("/backup/snooze", {}), self._apply_backup,
                 buttons=self.snooze_btn, busy_text="Snoozing…", title="Backup")
