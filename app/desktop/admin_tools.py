"""Admin and developer tools that used to exist only in the browser console or portal.

* Lane assignment: which Edge Node runs which gate (``/nodes``).
* Modules: the site's module profile or a custom module set (``/modules``).
* Developer data tools: table counts and deleting test captures/sessions.
* Payment provider health and "check pending now" (``/payments/health``).
* Tariff quote: what a stay would cost under the saved tariff (``/fees/quote``).

The Site Service decides and stores everything in the site's PostgreSQL;
these widgets only show its answer and send the operator's choice. The pure
helpers at the top hold the logic so it can be tested without a screen.
"""

from __future__ import annotations

from urllib.parse import quote

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDateTimeEdit, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.desktop.api import api
from app.desktop.common import run_task
from app.desktop.fold_help import add_help, with_help
from app.desktop.presentation import configure_table
from app.desktop.settings_help import HELP as SETTINGS_HELP, MODULE_HELP

REQUIRED_MODULES = {"core.identity", "core.sites"}
DEVELOPER_COUNT_LABELS = (
    ("cameras", "Cameras"), ("gates", "Gates"), ("captures", "Captures"), ("sessions", "Sessions"),
    ("vehicles", "Vehicles"), ("receipts", "Receipts"), ("payments", "Payments"), ("audit_logs", "Audit logs"),
)


# ------------------------------------------------------------------ helpers

def parse_ids(text: str) -> list[int]:
    """"12, 13 14" -> [12, 13, 14]: positive whole numbers, duplicates dropped, order kept."""
    out: list[int] = []
    for part in str(text or "").replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.isdigit() and int(part) > 0 and int(part) not in out:
            out.append(int(part))
    return out


def node_rows(nodes: list[dict], gates: list[dict]) -> list[list[str]]:
    """Table rows: name, node id, status, assigned gate names."""
    names = {int(g["id"]): (g.get("name") or f"Gate {g['id']}") for g in gates or [] if g.get("id") is not None}
    rows = []
    for node in nodes or []:
        assigned = [names.get(int(gid), f"Gate {gid}") for gid in node.get("assigned_gate_ids") or []]
        rows.append([
            str(node.get("name") or node.get("node_id") or ""),
            str(node.get("node_id") or ""),
            str(node.get("status") or "UNKNOWN"),
            ", ".join(assigned) if assigned else "Unassigned",
        ])
    return rows


def assignment_payload(gate_id: int, *, assign: bool) -> dict:
    """Assign moves the node to this gate only (one lane per node, as the browser console did)."""
    if assign:
        return {"gate_id": int(gate_id), "enabled": True, "replace": True}
    return {"gate_id": int(gate_id), "enabled": False}


def with_dependencies(selected: set[str], modules: list[dict]) -> set[str]:
    """Add every module the selection needs, transitively, plus the always-on core modules."""
    needs = {m.get("id"): list(m.get("required_dependencies") or []) for m in modules or []}
    enabled = set(selected) | REQUIRED_MODULES
    changed = True
    while changed:
        changed = False
        for module_id in list(enabled):
            for dep in needs.get(module_id, []):
                if dep not in enabled:
                    enabled.add(dep)
                    changed = True
    return enabled


def profile_modules(profiles: list[dict], profile_id: str) -> set[str]:
    for profile in profiles or []:
        if profile.get("id") == profile_id:
            return set(profile.get("modules") or [])
    return set()


def provider_summary(health: dict) -> list[tuple[str, str]]:
    """Plain lines for the payment provider box (same facts as the portal's Payments page)."""
    health = health or {}
    provider = str(health.get("active_mobile_provider") or "—")
    info = (health.get("providers") or {}).get(provider) or {}
    mode = str(info.get("mode") or ("SIMULATED" if provider == "simulated" else "") or "—")
    stats = health.get("stats") or {}
    lines = [
        ("Provider", f"{provider} ({mode})" + ("  ·  test provider, no real money" if mode == "MOCK" else "")),
        ("Pending prompts", str(health.get("pending_intents", "—"))),
        ("Mismatches / reversals", f"{int(stats.get('mismatches') or 0)} / {int(stats.get('reversals') or 0)}"),
        ("Checks pending every", f"{int(float(health.get('reconcile_seconds') or 0))} s"),
    ]
    if info.get("reason"):
        lines.append(("Note", str(info["reason"])))
    if health.get("live_confirmation_required") and not health.get("live_confirmed"):
        lines.append(("Live money", "Not confirmed: the live provider stays off until it is confirmed in Settings."))
    return lines


def quote_lines(result: dict) -> str:
    result = result or {}
    minutes = int(result.get("duration_seconds") or 0) // 60
    head = f"Due: {result.get('due', 0)} {result.get('currency') or ''}  ·  stay {minutes // 60} h {minutes % 60} min"
    breakdown = [str(line) for line in result.get("breakdown") or []]
    return "\n".join([head.strip(), *breakdown])


def _fill(table: QTableWidget, rows: list[list]) -> None:
    table.setRowCount(len(rows))
    for r, values in enumerate(rows):
        for c, value in enumerate(values):
            table.setItem(r, c, QTableWidgetItem(str(value)))


def _status() -> QLabel:
    label = QLabel("")
    label.setWordWrap(True)
    return label


# ----------------------------------------------------------- lane assignment

class NodeAssignmentsBox(QGroupBox):
    """Which Edge Node runs which gate. Managed on the Site Server only."""

    def __init__(self, parent=None):
        super().__init__("Lane assignment (Edge Nodes)", parent)
        self.nodes: list[dict] = []
        self.gates: list[dict] = []
        v = QVBoxLayout(self)
        note = QLabel("An Edge Node runs the cameras and barrier of the gate assigned to it. "
                      "A gate belongs to one active node at a time; assigning moves the node to that gate.")
        note.setWordWrap(True); note.setObjectName("muted"); v.addWidget(note)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Node", "Node id", "Status", "Assigned gate"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_table(self.table)
        v.addWidget(self.table)
        row = QHBoxLayout()
        self.gate = QComboBox()
        self.assign_btn = QPushButton("Assign gate"); self.assign_btn.clicked.connect(lambda: self.assign(True))
        self.unassign_btn = QPushButton("Unassign gate"); self.unassign_btn.setObjectName("secondary")
        self.unassign_btn.clicked.connect(lambda: self.assign(False))
        self.revoke_btn = QPushButton("Revoke node"); self.revoke_btn.setObjectName("secondary")
        self.revoke_btn.clicked.connect(self.revoke)
        self.refresh_btn = QPushButton("Refresh"); self.refresh_btn.setObjectName("secondary")
        self.refresh_btn.clicked.connect(self.refresh)
        row.addWidget(QLabel("Gate")); row.addWidget(self.gate, 1)
        for b in (self.assign_btn, self.unassign_btn, self.revoke_btn, self.refresh_btn):
            row.addWidget(b)
        v.addWidget(with_help(row, "Gate", SETTINGS_HELP["tools"]))
        self.status = _status(); v.addWidget(self.status)

    def refresh(self):
        self.status.setText("Loading…")
        run_task(self, lambda: (api.get("/nodes"), api.get("/gates")), self._show, buttons=self.refresh_btn,
                 busy_text="Loading…", on_error=lambda message, _e: self.status.setText(message))

    def _show(self, data):
        nodes, gates = data
        self.nodes, self.gates = list(nodes or []), list(gates or [])
        _fill(self.table, node_rows(self.nodes, self.gates))
        self.gate.clear()
        for g in self.gates:
            self.gate.addItem(g.get("name") or f"Gate {g['id']}", int(g["id"]))
        self.status.setText("" if self.nodes else
                            "No Edge Nodes registered. Install the node role on the remote PC and finish its setup first.")

    def selected_node(self) -> dict | None:
        r = self.table.currentRow()
        return self.nodes[r] if 0 <= r < len(self.nodes) else None

    def assign(self, assign: bool):
        node, gate_id = self.selected_node(), self.gate.currentData()
        if node is None or gate_id is None:
            self.status.setText("Choose a node and a gate first."); return
        nid = quote(str(node["node_id"]), safe="")
        payload = assignment_payload(gate_id, assign=assign)
        done = "assigned to" if assign else "removed from"
        run_task(self, lambda: api.put(f"/nodes/{nid}/assignments", payload),
                 lambda _r: (self.status.setText(f"{node.get('name') or node['node_id']} {done} {self.gate.currentText()}."),
                             self.refresh()),
                 buttons=self.assign_btn if assign else self.unassign_btn, busy_text="Saving…",
                 on_error=lambda message, _e: self.status.setText(message))

    def revoke(self):
        node = self.selected_node()
        if node is None:
            self.status.setText("Choose a node first."); return
        name = node.get("name") or node["node_id"]
        if QMessageBox.question(self, "Revoke node", f"Revoke {name}? It stops processing its gate and must be "
                                "set up again to come back.") != QMessageBox.StandardButton.Yes:
            return
        nid = quote(str(node["node_id"]), safe="")
        run_task(self, lambda: api.post(f"/nodes/{nid}/revoke", {}),
                 lambda _r: (self.status.setText(f"{name} revoked."), self.refresh()),
                 buttons=self.revoke_btn, busy_text="Revoking…", on_error=lambda message, _e: self.status.setText(message))


# ------------------------------------------------------------------ modules

class ModulesBox(QGroupBox):
    """Site module profile, or a custom set of modules."""

    def __init__(self, parent=None, on_saved=None):
        super().__init__("Modules", parent)
        self.on_saved = on_saved or (lambda: None)
        self.modules: list[dict] = []
        self.profiles: list[dict] = []
        self.boxes: dict[str, QCheckBox] = {}
        v = QVBoxLayout(self)
        form = QFormLayout()
        self.profile = QComboBox(); self.profile.currentIndexChanged.connect(self._render)
        form.addRow("Profile", self.profile)
        add_help(form, SETTINGS_HELP["tools"])
        v.addLayout(form)
        self.help = QLabel(""); self.help.setWordWrap(True); self.help.setObjectName("muted"); v.addWidget(self.help)
        self.list = QVBoxLayout(); v.addLayout(self.list)
        row = QHBoxLayout()
        self.save_btn = QPushButton("Save modules"); self.save_btn.clicked.connect(self.save)
        self.refresh_btn = QPushButton("Reload"); self.refresh_btn.setObjectName("secondary"); self.refresh_btn.clicked.connect(self.refresh)
        row.addWidget(self.save_btn); row.addWidget(self.refresh_btn); row.addStretch(); v.addLayout(row)
        self.status = _status(); v.addWidget(self.status)

    def refresh(self):
        self.status.setText("Loading…")
        run_task(self, lambda: (api.get("/modules"), api.get("/modules/profiles")), self._show,
                 buttons=self.refresh_btn, busy_text="Loading…", on_error=lambda message, _e: self.status.setText(message))

    def _show(self, data):
        body, profiles = data
        self.modules = list((body or {}).get("modules") or [])
        self.profiles = list((profiles or {}).get("profiles") or [])
        current = ((body or {}).get("config") or {}).get("profile") or "CUSTOM"
        self.profile.blockSignals(True)
        self.profile.clear()
        for p in self.profiles:
            self.profile.addItem(p.get("name") or p.get("id"), p.get("id"))
        if self.profile.findData("CUSTOM") < 0:
            self.profile.addItem("Custom", "CUSTOM")
        self.profile.setCurrentIndex(max(0, self.profile.findData(current)))
        self.profile.blockSignals(False)
        self._render()
        self.status.setText("")

    def _render(self):
        while self.list.count():
            item = self.list.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.boxes = {}
        chosen = self.profile.currentData() or "CUSTOM"
        custom = chosen == "CUSTOM"
        described = {p.get("id"): p.get("description") or "" for p in self.profiles}
        self.help.setText(described.get(chosen) or ("Pick the modules this site uses. Modules they need are added "
                                                     "when you save." if custom else ""))
        in_profile = profile_modules(self.profiles, chosen)
        for m in self.modules:
            mid = m.get("id")
            deps = ", ".join(m.get("required_dependencies") or [])
            box = QCheckBox(f"{m.get('name') or mid}  ({mid}{'; needs ' + deps if deps else ''})")
            box.setChecked((bool(m.get("enabled")) or mid in REQUIRED_MODULES) if custom else mid in in_profile)
            box.setEnabled(custom and mid not in REQUIRED_MODULES)
            self.boxes[mid] = box
            self.list.addWidget(with_help(box, mid, MODULE_HELP) if mid in MODULE_HELP else box)

    def request(self) -> tuple[str, dict]:
        """(path, body) to send for the current choice."""
        chosen = self.profile.currentData() or "CUSTOM"
        if chosen != "CUSTOM":
            return "/modules/profile", {"profile": chosen}
        selected = {mid for mid, box in self.boxes.items() if box.isChecked()}
        return "/modules/enabled", {"enabled": sorted(with_dependencies(selected, self.modules)), "profile": "CUSTOM"}

    def save(self):
        path, body = self.request()
        self.status.setText("Saving…")
        def done(_r):
            self.status.setText("Saved. Pages follow the new modules after you sign in again.")
            self.on_saved()
            self.refresh()
        run_task(self, lambda: api.put(path, body), done, buttons=self.save_btn, busy_text="Saving…",
                 on_error=lambda message, _e: self.status.setText(message))


# ------------------------------------------------------------ developer data

class DeveloperDataBox(QGroupBox):
    """Record counts and deleting test captures/sessions (needs Developer mode + destructive tools)."""

    def __init__(self, parent=None):
        super().__init__("Test data", parent)
        v = QVBoxLayout(self)
        self.counts = QLabel("—"); self.counts.setWordWrap(True); v.addWidget(self.counts)
        note = QLabel("Deleting needs Developer mode and Allow deleting test data switched on above. "
                      "Use it on test data only: a deleted session takes its receipts and payments with it.")
        note.setWordWrap(True); note.setObjectName("muted"); v.addWidget(note)
        form = QFormLayout()
        self.capture_ids = QLineEdit(); self.capture_ids.setPlaceholderText("Capture ids, e.g. 12, 13")
        self.session_ids = QLineEdit(); self.session_ids.setPlaceholderText("Session ids, e.g. 40, 41")
        self.del_captures = QPushButton("Delete captures"); self.del_captures.clicked.connect(lambda: self.delete("captures"))
        self.del_sessions = QPushButton("Delete sessions"); self.del_sessions.clicked.connect(lambda: self.delete("sessions"))
        r1 = QHBoxLayout(); r1.addWidget(self.capture_ids, 1); r1.addWidget(self.del_captures)
        r2 = QHBoxLayout(); r2.addWidget(self.session_ids, 1); r2.addWidget(self.del_sessions)
        form.addRow("Captures", r1); form.addRow("Sessions", r2)
        add_help(form, SETTINGS_HELP["developer"])
        v.addLayout(form)
        self.refresh_btn = QPushButton("Refresh counts"); self.refresh_btn.setObjectName("secondary")
        self.refresh_btn.clicked.connect(self.refresh)
        v.addWidget(self.refresh_btn)
        self.status = _status(); v.addWidget(self.status)

    def refresh(self):
        run_task(self, lambda: api.get("/developer/summary"), self._show, buttons=self.refresh_btn,
                 busy_text="Loading…", on_error=lambda message, _e: self.status.setText(message))

    def _show(self, data):
        counts = (data or {}).get("counts") or {}
        self.counts.setText("   ".join(f"{label}: {int(counts.get(key) or 0)}" for key, label in DEVELOPER_COUNT_LABELS))

    def delete(self, kind: str):
        field = self.capture_ids if kind == "captures" else self.session_ids
        ids = parse_ids(field.text())
        if not ids:
            self.status.setText("Type one or more ids first."); return
        what = "capture(s) and their image files" if kind == "captures" else "session(s) and their test ledger rows"
        if QMessageBox.question(self, "Delete test data", f"Delete {len(ids)} {what}? This cannot be undone.") \
                != QMessageBox.StandardButton.Yes:
            return
        def done(result):
            field.clear()
            self.status.setText(f"Removed {int((result or {}).get('removed') or 0)}.")
            self.refresh()
        run_task(self, lambda: api.post(f"/developer/{kind}/bulk-delete", {"ids": ids, "confirm": True}), done,
                 buttons=self.del_captures if kind == "captures" else self.del_sessions, busy_text="Deleting…",
                 on_error=lambda message, _e: self.status.setText(message))


# ----------------------------------------------------------- payment provider

class ProviderHealthBox(QGroupBox):
    """Mobile-money provider state and a manual "check pending now"."""

    def __init__(self, parent=None):
        super().__init__("Mobile money provider", parent)
        v = QVBoxLayout(self)
        self.form = QFormLayout(); v.addLayout(self.form)
        row = QHBoxLayout()
        self.check_btn = QPushButton("Check pending now"); self.check_btn.clicked.connect(self.reconcile)
        self.check_btn.setVisible(api.can("payments.view") or api.can("payments.create"))
        self.refresh_btn = QPushButton("Refresh"); self.refresh_btn.setObjectName("secondary"); self.refresh_btn.clicked.connect(self.refresh)
        row.addWidget(self.check_btn); row.addWidget(self.refresh_btn); row.addStretch(); v.addLayout(row)
        self.status = _status(); v.addWidget(self.status)

    def refresh(self):
        run_task(self, lambda: api.get("/payments/health"), self._show, buttons=self.refresh_btn,
                 busy_text="Loading…", on_error=lambda message, _e: self.status.setText(message))

    def _show(self, health):
        while self.form.rowCount():
            self.form.removeRow(0)
        for label, value in provider_summary(health):
            text = QLabel(value)
            # Wrapping inside a form row lost the last word ("…no real"); only long notes wrap.
            text.setWordWrap(len(value) > 90)
            self.form.addRow(label, text)

    def reconcile(self):
        self.status.setText("Asking the provider about pending payments…")
        def done(result):
            result = result or {}
            parts = [f"{k.replace('_', ' ')}: {v}" for k, v in result.items() if isinstance(v, (int, float, str))][:6]
            self.status.setText("Checked. " + ("; ".join(parts) if parts else ""))
            self.refresh()
        run_task(self, lambda: api.post("/payments/reconcile", {}, timeout=60), done, buttons=self.check_btn,
                 busy_text="Checking…", on_error=lambda message, _e: self.status.setText(message))


# --------------------------------------------------------------- tariff quote

class TariffQuoteBox(QGroupBox):
    """What a stay costs under the saved tariff, before anyone pays it."""

    def __init__(self, parent=None):
        super().__init__("Try the tariff", parent)
        v = QVBoxLayout(self)
        form = QFormLayout()
        now = QDateTime.currentDateTime()
        self.entry = QDateTimeEdit(now.addSecs(-2 * 3600)); self.entry.setCalendarPopup(True)
        self.exit = QDateTimeEdit(now); self.exit.setCalendarPopup(True)
        for edit in (self.entry, self.exit):
            edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.car_type = QLineEdit("Car1")
        form.addRow("Entry (site time)", self.entry); form.addRow("Exit (site time)", self.exit)
        form.addRow("Vehicle class", self.car_type)
        add_help(form, SETTINGS_HELP["tariff"])
        v.addLayout(form)
        self.quote_btn = QPushButton("Calculate"); self.quote_btn.clicked.connect(self.quote); v.addWidget(self.quote_btn)
        self.result = QLabel(""); self.result.setWordWrap(True); v.addWidget(self.result)

    def payload(self) -> dict:
        fmt = "yyyy-MM-ddTHH:mm:ss"
        return {"entry_time": self.entry.dateTime().toString(fmt), "exit_time": self.exit.dateTime().toString(fmt),
                "car_type": self.car_type.text().strip() or "Car1"}

    def quote(self):
        body = self.payload()
        run_task(self, lambda: api.post("/fees/quote", body), lambda r: self.result.setText(quote_lines(r)),
                 buttons=self.quote_btn, busy_text="Calculating…", on_error=lambda message, _e: self.result.setText(message))


class AdminToolsPage(QWidget):
    """Settings tab: lane assignment and modules (Site Server administrators)."""

    def __init__(self, parent=None, on_modules_saved=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        self.nodes = NodeAssignmentsBox(); v.addWidget(self.nodes)
        self.modules = ModulesBox(on_saved=on_modules_saved); v.addWidget(self.modules)
        v.addStretch()
        self._loaded = False

    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            self.nodes.refresh()
            self.modules.refresh()
