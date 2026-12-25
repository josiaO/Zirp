"""Admin tools brought into the desktop from the browser console and portal (offscreen Qt).

Each widget must send exactly what the browser console sent, so both clients
change the same rows in the site's database.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

_APP = QApplication.instance() or QApplication([])

from app.desktop import admin_tools as at, common  # noqa: E402


class FakeApi:
    """Records calls; answers from a path -> value table."""

    def __init__(self, answers=None, perms=("settings.manage", "payments.view", "fees.view")):
        self.answers = dict(answers or {})
        self.calls: list[tuple] = []
        self.perms = set(perms)

    def can(self, perm):
        return perm in self.perms

    def _answer(self, method, path, body=None):
        self.calls.append((method, path, body))
        value = self.answers.get((method, path), self.answers.get(path, {}))
        if isinstance(value, Exception):
            raise value
        return value

    def get(self, path, timeout=8):
        return self._answer("GET", path)

    def post(self, path, payload=None, timeout=15):
        return self._answer("POST", path, payload)

    def put(self, path, payload=None, timeout=15):
        return self._answer("PUT", path, payload)


def sync_run_task(owner, fn, on_done=None, *, on_error=None, **_kw):
    try:
        result = fn()
    except Exception as exc:  # noqa: BLE001
        if on_error:
            on_error(str(exc), exc)
        return
    if on_done:
        on_done(result)


class Base(unittest.TestCase):
    answers: dict = {}

    def setUp(self):
        self.api = FakeApi(self.answers)
        patches = [mock.patch.object(at, "api", self.api), mock.patch.object(at, "run_task", sync_run_task),
                   mock.patch.object(common, "run_task", sync_run_task),
                   mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class HelperTests(unittest.TestCase):
    def test_parse_ids(self):
        self.assertEqual(at.parse_ids("12, 13 14;12, x, -3, 0"), [12, 13, 14])
        self.assertEqual(at.parse_ids(""), [])

    def test_dependencies_are_added_transitively(self):
        modules = [{"id": "parking.payments", "required_dependencies": ["parking.sessions"]},
                   {"id": "parking.sessions", "required_dependencies": ["parking.gates"]},
                   {"id": "parking.gates"}]
        got = at.with_dependencies({"parking.payments"}, modules)
        self.assertTrue({"parking.payments", "parking.sessions", "parking.gates", "core.identity", "core.sites"} <= got)

    def test_node_rows_name_gates(self):
        rows = at.node_rows([{"node_id": "edge-1", "name": "Lane PC", "status": "ACTIVE", "assigned_gate_ids": [2]},
                             {"node_id": "edge-2", "assigned_gate_ids": []}],
                            [{"id": 2, "name": "Exit gate"}])
        self.assertEqual(rows[0], ["Lane PC", "edge-1", "ACTIVE", "Exit gate"])
        self.assertEqual(rows[1][3], "Unassigned")

    def test_provider_summary_flags_mock(self):
        lines = dict(at.provider_summary({"active_mobile_provider": "clickpesa", "pending_intents": 2,
                                          "providers": {"clickpesa": {"mode": "MOCK"}},
                                          "stats": {"mismatches": 1, "reversals": 0}}))
        self.assertIn("no real money", lines["Provider"])
        self.assertEqual(lines["Pending prompts"], "2")
        self.assertEqual(lines["Mismatches / reversals"], "1 / 0")


class LaneAssignmentTests(Base):
    answers = {
        "/nodes": [{"node_id": "edge 1", "name": "Lane PC", "status": "ACTIVE", "assigned_gate_ids": []}],
        "/gates": [{"id": 1, "name": "Entry"}, {"id": 2, "name": "Exit"}],
    }

    def test_assign_moves_the_node_to_the_gate(self):
        box = at.NodeAssignmentsBox()
        box.refresh()
        self.assertEqual(box.table.rowCount(), 1)
        box.table.selectRow(0)
        box.gate.setCurrentIndex(box.gate.findData(2))
        box.assign(True)
        self.assertIn(("PUT", "/nodes/edge%201/assignments", {"gate_id": 2, "enabled": True, "replace": True}),
                      self.api.calls)

    def test_unassign_and_revoke(self):
        box = at.NodeAssignmentsBox()
        box.refresh()
        box.table.selectRow(0)
        box.gate.setCurrentIndex(box.gate.findData(1))
        box.assign(False)
        self.assertIn(("PUT", "/nodes/edge%201/assignments", {"gate_id": 1, "enabled": False}), self.api.calls)
        box.revoke()
        self.assertIn(("POST", "/nodes/edge%201/revoke", {}), self.api.calls)

    def test_node_server_refusal_is_shown(self):
        self.api.answers["/nodes"] = RuntimeError("Edge Node assignments are managed from the Site Server.")
        box = at.NodeAssignmentsBox()
        box.refresh()
        self.assertIn("Site Server", box.panel.error.text.text())


class ModulesTests(Base):
    answers = {
        "/modules": {"config": {"profile": "CUSTOM"}, "modules": [
            {"id": "core.identity", "enabled": True}, {"id": "core.sites", "enabled": True},
            {"id": "parking.payments", "enabled": False, "required_dependencies": ["parking.sessions"]},
            {"id": "parking.sessions", "enabled": False}]},
        "/modules/profiles": {"profiles": [{"id": "PARKING", "name": "Parking", "modules": ["parking.sessions"]},
                                           {"id": "CUSTOM", "name": "Custom"}]},
    }

    def test_custom_set_sends_dependencies(self):
        box = at.ModulesBox()
        box.refresh()
        self.assertFalse(box.boxes["core.identity"].isEnabled())
        box.boxes["parking.payments"].setChecked(True)
        path, body = box.request()
        self.assertEqual(path, "/modules/enabled")
        self.assertEqual(body["profile"], "CUSTOM")
        self.assertEqual(set(body["enabled"]), {"core.identity", "core.sites", "parking.payments", "parking.sessions"})
        box.save()
        self.assertIn("PUT", [c[0] for c in self.api.calls])

    def test_profile_choice_sends_the_profile(self):
        box = at.ModulesBox()
        box.refresh()
        box.profile.setCurrentIndex(box.profile.findData("PARKING"))
        self.assertTrue(box.boxes["parking.sessions"].isChecked())
        self.assertFalse(box.boxes["parking.sessions"].isEnabled())
        self.assertEqual(box.request(), ("/modules/profile", {"profile": "PARKING"}))


class DeveloperAndPaymentsTests(Base):
    answers = {
        "/developer/summary": {"counts": {"captures": 5, "sessions": 3}},
        ("POST", "/developer/captures/bulk-delete"): {"removed": 2},
        "/payments/health": {"active_mobile_provider": "clickpesa", "providers": {"clickpesa": {"mode": "LIVE"}}},
        ("POST", "/payments/reconcile"): {"checked": 1},
        ("POST", "/fees/quote"): {"duration_seconds": 5400, "due": 1500, "currency": "TZS", "breakdown": ["2 blocks"]},
    }

    def test_developer_delete_sends_confirmed_ids(self):
        box = at.DeveloperDataBox()
        box.refresh()
        self.assertIn("Captures: 5", box.counts.text())
        box.capture_ids.setText("7, 8")
        box.delete("captures")
        self.assertIn(("POST", "/developer/captures/bulk-delete", {"ids": [7, 8], "confirm": True}), self.api.calls)
        self.assertEqual(box.capture_ids.text(), "")

    def test_provider_box_checks_pending(self):
        box = at.ProviderHealthBox()
        box.refresh()
        self.assertGreater(box.form.rowCount(), 2)
        box.reconcile()
        self.assertIn(("POST", "/payments/reconcile", {}), self.api.calls)
        self.assertIn("Checked", box.status.text())

    def test_tariff_quote(self):
        box = at.TariffQuoteBox()
        box.quote()
        sent = [c for c in self.api.calls if c[1] == "/fees/quote"][0][2]
        self.assertEqual(set(sent), {"entry_time", "exit_time", "car_type"})
        self.assertIn("1500 TZS", box.result.text())
        self.assertIn("1 h 30 min", box.result.text())


if __name__ == "__main__":
    unittest.main()
