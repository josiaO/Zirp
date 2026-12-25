"""Desktop: VIP / VVIP / Season plans, applications, and an account's subscription.

The Site Service prices and records everything (app/services/subscriptions.py);
these dialogs only show its answers and send staff decisions.
"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout,
)

from app.desktop.api import api
from app.desktop.common import run_task
from app.desktop.presentation import configure_table
from app.desktop.site_format import site_day
from app.desktop.states import StatePanel, ask_and_save, hint, report, say

UNITS = [("MONTH", "Month"), ("WEEK", "Week"), ("DAY", "Day"), ("YEAR", "Year")]
APP_STATUS = {"SUBMITTED": "Waiting for review", "APPROVED": "Approved", "DECLINED": "Declined"}


def _money(value, currency="TZS") -> str:
    try:
        return f"{currency} {float(value):,.0f}"
    except (TypeError, ValueError):
        return "—"


def _fill(table: QTableWidget, rows: list[list]) -> None:
    table.setRowCount(len(rows))
    for r, values in enumerate(rows):
        for c, value in enumerate(values):
            table.setItem(r, c, QTableWidgetItem(str(value)))


def _day(iso) -> str:
    return site_day(iso, empty="—")


# ----------------------------------------------------------------- plans

class PlanEditDialog(QDialog):
    def __init__(self, parent=None, plan: dict | None = None, access_plans: list[dict] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Edit plan" if plan else "New plan")
        form = QFormLayout(self)
        self.name = QLineEdit(); self.name.setPlaceholderText("VIP, VVIP, Season...")
        self.description = QLineEdit()
        self.access = QComboBox(); self.access.addItem("— (use the plan name)", None)
        for a in access_plans or []:
            self.access.addItem(f"{a['name']} ({a['kind']})", a["id"])
        self.unit = QComboBox()
        for key, label in UNITS:
            self.unit.addItem(label, key)
        self.price = QDoubleSpinBox(); self.price.setRange(1, 100_000_000); self.price.setDecimals(0); self.price.setSingleStep(1000)
        self.currency = QLineEdit("TZS"); self.currency.setMaxLength(8)
        self.min_units = QSpinBox(); self.min_units.setRange(1, 520)
        self.max_units = QSpinBox(); self.max_units.setRange(1, 520); self.max_units.setValue(12)
        self.length = QLineEdit(); self.length.setPlaceholderText("3:5, 6:10, 12:15  (from 3 months 5 % off ...)")
        self.cars = QLineEdit(); self.cars.setPlaceholderText("2:10, 4:15  (from 2 cars 10 % off ...)")
        self.online = QCheckBox("Approved customers can buy it on the portal"); self.online.setChecked(True)
        self.enabled = QCheckBox("Enabled"); self.enabled.setChecked(True)
        self.sort = QSpinBox(); self.sort.setRange(0, 999)
        self.preview = QLabel(""); self.preview.setWordWrap(True)
        if plan:
            self.name.setText(plan.get("name") or "")
            self.description.setText(plan.get("description") or "")
            self.access.setCurrentIndex(max(0, self.access.findData(plan.get("access_plan_id"))))
            self.unit.setCurrentIndex(max(0, self.unit.findData(plan.get("unit"))))
            self.price.setValue(float(plan.get("price_per_unit") or 0))
            self.currency.setText(plan.get("currency") or "TZS")
            self.min_units.setValue(int(plan.get("min_units") or 1))
            self.max_units.setValue(int(plan.get("max_units") or 12))
            self.length.setText(plan.get("length_discounts_text") or "")
            self.cars.setText(plan.get("car_discounts_text") or "")
            self.online.setChecked(bool(plan.get("online", True)))
            self.enabled.setChecked(bool(plan.get("enabled", True)))
            self.sort.setValue(int(plan.get("sort_order") or 0))
        form.addRow("Plan name", self.name)
        form.addRow("Description (shown to customers)", self.description)
        form.addRow("Access level at the gate", self.access)
        form.addRow("Billing unit", self.unit)
        form.addRow("Price for one car, one unit", self.price)
        form.addRow("Currency", self.currency)
        form.addRow("Shortest a customer may buy", self.min_units)
        form.addRow("Longest a customer may buy", self.max_units)
        form.addRow("Discounts by length", self.length)
        form.addRow("Discounts by number of cars", self.cars)
        form.addRow("", self.online)
        form.addRow("", self.enabled)
        form.addRow("Order on the portal", self.sort)
        hint = QLabel("Discounts: 'from:percent' pairs separated by commas. The best matching tier applies; "
                      "length and car discounts both apply, one after the other.")
        hint.setWordWrap(True); hint.setObjectName("muted")
        form.addRow(hint)
        form.addRow("Example (12 units, 2 cars)", self.preview)
        save = QPushButton("Save"); save.clicked.connect(self.accept); form.addRow(save)
        for w in (self.price, self.min_units, self.max_units):
            w.valueChanged.connect(self._update_preview)
        for w in (self.length, self.cars):
            w.textChanged.connect(self._update_preview)
        self._update_preview()

    def _update_preview(self):
        from decimal import Decimal

        from app.domain import subscriptions as sd

        try:
            terms = sd.PlanTerms(unit=self.unit.currentData() or "MONTH", price_per_unit=Decimal(str(self.price.value())),
                                 currency=self.currency.text().strip() or "TZS", min_units=1, max_units=520,
                                 length_tiers=sd.parse_tiers(self.length.text(), what="length"),
                                 car_tiers=sd.parse_tiers(self.cars.text(), what="cars"))
            q = sd.quote(terms, units=12, cars=2)
            self.preview.setText(" | ".join(q.lines))
        except Exception as exc:  # noqa: BLE001 - shown as a hint while typing
            self.preview.setText(f"⚠ {exc}")

    def payload(self) -> dict:
        return {
            "name": self.name.text().strip(), "description": self.description.text().strip(),
            "access_plan_id": self.access.currentData(), "unit": self.unit.currentData(),
            "price_per_unit": self.price.value(), "currency": self.currency.text().strip() or "TZS",
            "min_units": self.min_units.value(), "max_units": self.max_units.value(),
            "length_discounts": self.length.text().strip(), "car_discounts": self.cars.text().strip(),
            "online": self.online.isChecked(), "enabled": self.enabled.isChecked(), "sort_order": self.sort.value(),
        }


class PlansDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Subscription plans (VIP, VVIP, Season)")
        self.resize(920, 420)
        layout = QVBoxLayout(self)
        note = QLabel("Customers can only buy after their application is approved. Prices are per car per unit; "
                      "set discounts for longer periods and more cars.")
        note.setWordWrap(True); layout.addWidget(note)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["Plan", "Price", "Per", "Length", "Length discounts", "Car discounts", "Online", "Enabled"])
        configure_table(self.table); self.panel = StatePanel(self.table, what="Plans"); layout.addWidget(self.panel, 1)
        row = QHBoxLayout()
        manage = api.can("subscribers.manage")
        self.new_btn = QPushButton("New plan…"); self.new_btn.clicked.connect(self.new); self.new_btn.setVisible(manage)
        self.edit_btn = QPushButton("Edit…"); self.edit_btn.clicked.connect(self.edit); self.edit_btn.setVisible(manage)
        refresh = QPushButton("Refresh"); refresh.clicked.connect(self.refresh)
        for b in (self.new_btn, self.edit_btn, refresh):
            row.addWidget(b)
        row.addStretch(); layout.addLayout(row)
        self.rows: list[dict] = []
        self.refresh()

    def refresh(self):
        self.panel.read(self, lambda: api.get("/subscription-plans"), self._show, self.refresh)

    def _show(self, rows):
        self.rows = rows or []
        self.panel.show_rows(self.rows, "No plans yet. Customers can apply once there is one.",
                             ("New plan…", self.new) if api.can("subscribers.manage") else None)
        _fill(self.table, [[
            p["name"], _money(p["price_per_unit"], p["currency"]), p["unit_label"], f"{p['min_units']}–{p['max_units']}",
            p.get("length_discounts_text") or "—", p.get("car_discounts_text") or "—",
            "Yes" if p.get("online") else "No", "Yes" if p.get("enabled") else "No",
        ] for p in self.rows])

    def _selected(self):
        r = self.table.currentRow()
        return self.rows[r] if 0 <= r < len(self.rows) else None

    def _open(self, plan=None):
        def loaded(access_plans):
            send = (lambda body: api.patch(f"/subscription-plans/{plan['id']}", body)) if plan else (lambda body: api.post("/subscription-plans", body))
            ask_and_save(self, PlanEditDialog(self, plan, access_plans or []), send, lambda _r: self.refresh(), buttons=(self.new_btn, self.edit_btn))
        run_task(self, lambda: api.get("/access-plans"), loaded, title="Plans")

    def new(self):
        self._open()

    def edit(self):
        plan = self._selected()
        if not plan:
            hint(self, "Edit", "Select a plan first."); return
        self._open(plan)


# ----------------------------------------------------------------- applications

class ApproveDialog(QDialog):
    def __init__(self, parent, application: dict, plans: list[dict]):
        super().__init__(parent)
        self.setWindowTitle(f"Approve {application['reference']}")
        form = QFormLayout(self)
        self.plan = QComboBox()
        for p in plans:
            if p.get("enabled"):
                self.plan.addItem(f"{p['name']} — {_money(p['price_per_unit'], p['currency'])} per car per {p['unit_label']}", p["id"])
        self.plan.setCurrentIndex(max(0, self.plan.findData(application.get("requested_plan_id"))))
        self.plates = QPlainTextEdit("\n".join(application.get("plates") or [])); self.plates.setMaximumHeight(110)
        self.note = QLineEdit(); self.note.setPlaceholderText("Optional note shown to the applicant")
        form.addRow("Approve for plan", self.plan)
        form.addRow("Cars (one plate per line)", self.plates)
        form.addRow("Note", self.note)
        info = QLabel("Approving creates the customer's account and a private payment link. They get access only after paying. "
                      "They may pay for another plan; you will be notified if they do.")
        info.setWordWrap(True); form.addRow(info)
        ok = QPushButton("Approve"); ok.clicked.connect(self.accept); form.addRow(ok)

    def payload(self) -> dict:
        plates = [p.strip() for p in self.plates.toPlainText().splitlines() if p.strip()]
        return {"plan_id": self.plan.currentData(), "plates": plates, "note": self.note.text().strip()}


class ApplicationsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("VIP / VVIP / Season applications")
        self.resize(1040, 560)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.filter = QComboBox()
        for key, label in (("SUBMITTED", "Waiting for review"), ("", "All"), ("APPROVED", "Approved"), ("DECLINED", "Declined")):
            self.filter.addItem(label, key)
        self.filter.currentIndexChanged.connect(self.refresh)
        top.addWidget(QLabel("Show")); top.addWidget(self.filter); top.addStretch()
        layout.addLayout(top)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["Ref", "Date", "Applicant", "Personal / company", "Business inside", "Plan", "Cars", "Status"])
        configure_table(self.table); self.panel = StatePanel(self.table, what="Applications"); layout.addWidget(self.panel, 1)
        self.table.itemSelectionChanged.connect(self._details)
        self.detail = QTextEdit(); self.detail.setReadOnly(True); self.detail.setMaximumHeight(170)
        layout.addWidget(self.detail)
        row = QHBoxLayout()
        manage = api.can("subscribers.manage")
        self.approve_btn = QPushButton("Approve…"); self.approve_btn.clicked.connect(self.approve); self.approve_btn.setVisible(manage)
        self.decline_btn = QPushButton("Decline…"); self.decline_btn.clicked.connect(self.decline); self.decline_btn.setVisible(manage)
        refresh = QPushButton("Refresh"); refresh.clicked.connect(self.refresh)
        for b in (self.approve_btn, self.decline_btn, refresh):
            row.addWidget(b)
        row.addStretch(); layout.addLayout(row)
        self.rows: list[dict] = []
        self.refresh()

    def refresh(self):
        status = self.filter.currentData() or ""
        self.panel.read(self, lambda: api.get(f"/subscription-applications?status={status}"), self._show, self.refresh)

    def _show(self, rows):
        self.rows = rows or []
        self.panel.show_rows(self.rows, "No applications yet. Customers send them from the portal." if not self.filter.currentData()
                             else "No applications with this status.", None if not self.filter.currentData() else ("Show all", lambda: self.filter.setCurrentIndex(1)))
        _fill(self.table, [[
            a["reference"], _day(a["created_at"]), a["applicant_name"],
            a["company_name"] if a["applicant_type"] == "COMPANY" else "Personal",
            (a["business_name"] or "Yes") if a["has_business_inside"] else "No",
            a["approved_plan"] or a["requested_plan"], len(a.get("plates") or []), APP_STATUS.get(a["status"], a["status"]),
        ] for a in self.rows])
        self.detail.clear()

    def _selected(self):
        r = self.table.currentRow()
        return self.rows[r] if 0 <= r < len(self.rows) else None

    def _details(self):
        a = self._selected()
        if not a:
            return
        lines = [
            f"<b>{a['reference']}</b> — {a['applicant_name']} — {a['phone']}" + (f" — {a['email']}" if a["email"] else ""),
            f"Applying as: {'Company: ' + a['company_name'] if a['applicant_type'] == 'COMPANY' else 'Personal'}",
            "Business inside: " + (f"Yes — {a['business_name']} {a['business_location']}".strip() if a["has_business_inside"] else "No"),
            f"Plan applied for: {a['requested_plan']}" + (f" — approved: {a['approved_plan']}" if a["approved_plan"] else ""),
            f"Cars: {', '.join(a.get('plates') or [])}",
            f"Reason: {a['reason']}",
        ]
        if a.get("review_note"):
            lines.append(f"Office note: {a['review_note']}")
        self.detail.setHtml("<br>".join(line.replace("\n", " ") for line in lines))

    def approve(self):
        a = self._selected()
        if not a or a["status"] != "SUBMITTED":
            hint(self, "Approve", "Select an application that is waiting for review."); return

        def loaded(plans):
            d = ApproveDialog(self, a, plans or [])
            if d.exec():
                body = d.payload()

                def done(result):
                    url = (result or {}).get("link") or ""
                    report(self, "Payment link",
                                            f"{a['reference']} approved. Payment link for the customer:\n\n{url}\n\n"
                                            "It was sent by SMS if SMS is set up; it is also on their application status page.")
                    self.refresh()
                run_task(self, lambda: api.post(f"/subscription-applications/{a['id']}/approve", body), done, title="Approve")
        run_task(self, lambda: api.get("/subscription-plans"), loaded, title="Approve")

    def decline(self):
        a = self._selected()
        if not a or a["status"] != "SUBMITTED":
            hint(self, "Decline", "Select an application that is waiting for review."); return
        from PySide6.QtWidgets import QInputDialog

        note, ok = QInputDialog.getText(self, "Decline", f"Reason for {a['applicant_name']} (sent to the applicant):")
        if not ok or len((note or "").strip()) < 3:
            return
        run_task(self, lambda: api.post(f"/subscription-applications/{a['id']}/decline", {"note": note.strip()}),
                 lambda _r: self.refresh(), title="Decline")


# ----------------------------------------------------------------- one account's subscription

class DeskPaymentDialog(QDialog):
    """Record money taken at the office; the server prices it live."""

    def __init__(self, parent, group: dict, plans: list[dict]):
        super().__init__(parent)
        self.group = group
        self.setWindowTitle(f"Record payment — {group['name']}")
        form = QFormLayout(self)
        self.plan = QComboBox()
        for p in plans:
            if p.get("enabled"):
                self.plan.addItem(f"{p['name']} ({_money(p['price_per_unit'], p['currency'])} / car / {p['unit_label']})", p["id"])
        self.plan.setCurrentIndex(max(0, self.plan.findData(group.get("approved_plan_id"))))
        self.units = QSpinBox(); self.units.setRange(1, 520); self.units.setValue(1)
        cars = max(1, len(group.get("members") or []))
        self.cars = QSpinBox(); self.cars.setRange(1, cars); self.cars.setValue(1)
        self.method = QComboBox(); self.method.addItems(["CASH", "BANK", "CHEQUE", "MOBILE_AT_OFFICE", "COMPLIMENTARY"])
        self.reference = QLineEdit(); self.reference.setPlaceholderText("Receipt / bank reference")
        self.override = QCheckBox("Charge a different amount")
        self.amount = QDoubleSpinBox(); self.amount.setRange(0, 1_000_000_000); self.amount.setDecimals(0); self.amount.setEnabled(False)
        self.note = QLineEdit(); self.note.setPlaceholderText("Reason (required when the amount differs)")
        self.quote = QLabel("…"); self.quote.setWordWrap(True)
        form.addRow("Plan", self.plan)
        form.addRow("Length (units)", self.units)
        form.addRow(f"Cars inside at once (of {cars})", self.cars)
        form.addRow("Paid by", self.method)
        form.addRow("Reference", self.reference)
        form.addRow("", self.override)
        form.addRow("Amount", self.amount)
        form.addRow("Note", self.note)
        form.addRow("Price", self.quote)
        save = QPushButton("Record"); save.clicked.connect(self.accept); form.addRow(save)
        self.override.toggled.connect(self.amount.setEnabled)
        self.method.currentTextChanged.connect(lambda m: (self.override.setChecked(True), self.amount.setValue(0)) if m == "COMPLIMENTARY" else None)
        self._timer = QTimer(self); self._timer.setSingleShot(True); self._timer.setInterval(250); self._timer.timeout.connect(self._price)
        for w in (self.units, self.cars):
            w.valueChanged.connect(self._timer.start)
        self.plan.currentIndexChanged.connect(self._timer.start)
        self._price()

    def _price(self):
        pid, units, cars = self.plan.currentData(), self.units.value(), self.cars.value()
        if pid is None:
            return

        def shown(q):
            self.quote.setText(" | ".join(q.get("lines") or []))
            if not self.override.isChecked():
                self.amount.setValue(float(q.get("total") or 0))
        run_task(self, lambda: api.get(f"/subscription-plans/{pid}/quote?units={units}&cars={cars}"), shown,
                 on_error=lambda m, _e: self.quote.setText(f"⚠ {m}"))

    def payload(self) -> dict:
        return {"plan_id": self.plan.currentData(), "units": self.units.value(), "cars": self.cars.value(),
                "method": self.method.currentText(), "reference": self.reference.text().strip(),
                "amount": self.amount.value() if self.override.isChecked() else None, "note": self.note.text().strip()}


class AccountSubscriptionDialog(QDialog):
    def __init__(self, parent, group: dict):
        super().__init__(parent)
        self.group = group
        self.setWindowTitle(f"Subscription — {group['name']}")
        self.resize(820, 440)
        layout = QVBoxLayout(self)
        self.summary = QLabel("…"); self.summary.setWordWrap(True); layout.addWidget(self.summary)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Plan", "Length", "Cars", "Amount", "From", "Until", "State / source"])
        configure_table(self.table); self.panel = StatePanel(self.table, what="Subscription"); layout.addWidget(self.panel, 1)
        row = QHBoxLayout()
        manage = api.can("subscribers.manage")
        self.link_btn = QPushButton("Payment link…"); self.link_btn.clicked.connect(self.link); self.link_btn.setVisible(manage)
        self.pay_btn = QPushButton("Record payment…"); self.pay_btn.clicked.connect(self.record)
        self.pay_btn.setVisible(manage or api.can("payments.create"))
        refresh = QPushButton("Refresh"); refresh.clicked.connect(self.refresh)
        for b in (self.link_btn, self.pay_btn, refresh):
            row.addWidget(b)
        row.addStretch(); layout.addLayout(row)
        self.refresh()

    def refresh(self):
        gid = self.group["id"]
        self.panel.read(self, lambda: api.get(f"/vehicle-groups/{gid}/subscriptions"), self._show, self.refresh)

    def _show(self, data):
        self.panel.show_rows((data or {}).get("subscriptions"), "No paid periods yet.")
        s = (data or {}).get("summary") or {}
        if s.get("billing") != "SUBSCRIPTION":
            self.summary.setText("This account's access is managed by validity dates (not by subscription). "
                                 "Edit the group and tick 'Access is paid by subscription' to sell plans to it.")
        else:
            active = s.get("active")
            self.summary.setText(
                f"<b>Paid until:</b> {_day(s.get('paid_until')) if s.get('paid_until') else 'not paid'} &nbsp; "
                f"<b>Now:</b> {(active or {}).get('plan_name') or 'no paid period'}"
                + (f", {s.get('paid_seats')} car(s) inside at once" if active else "")
                + (f" &nbsp; <b>Approved for:</b> {s.get('approved_plan_name')}" if s.get("approved_plan_name") else ""))
        _fill(self.table, [[
            r["plan_name"], f"{r['units']} {r['unit'].lower()}", r["cars"], _money(r["amount"], r["currency"]),
            _day(r["starts_at"]), _day(r["ends_at"]), f"{r['state']} / {r['source']}",
        ] for r in (data or {}).get("subscriptions") or []])

    def link(self):
        gid = self.group["id"]

        def shown(result):
            url = result.get("url") or result.get("path")
            box = QMessageBox(self)
            box.setWindowTitle("Payment link")
            box.setText(f"Send this private link to the customer:\n\n{url}\n\n"
                        "Anyone with the link can pay for this account. Regenerate it if it was shared by mistake.")
            copy = box.addButton("Copy", QMessageBox.ButtonRole.ActionRole)
            regen = box.addButton("Regenerate (old link stops working)", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is copy:
                QGuiApplication.clipboard().setText(url)
            elif box.clickedButton() is regen:
                run_task(self, lambda: api.post(f"/vehicle-groups/{gid}/payment-link", {"regenerate": True}), shown, title="Payment link")
        run_task(self, lambda: api.post(f"/vehicle-groups/{gid}/payment-link", {}), shown, title="Payment link")

    def record(self):
        gid = self.group["id"]

        def loaded(result):
            plans, full = result
            d = DeskPaymentDialog(self, full, plans or [])
            if d.exec():
                body = d.payload()
                run_task(self, lambda: api.post(f"/vehicle-groups/{gid}/subscriptions", body),
                         lambda r: (say(self, "Recorded",
                                    f"Paid until {_day(r['subscription']['ends_at'])}."), self.refresh()), title="Record payment")
        run_task(self, lambda: (api.get("/subscription-plans"), api.get(f"/vehicle-groups/{gid}")), loaded, title="Record payment")
