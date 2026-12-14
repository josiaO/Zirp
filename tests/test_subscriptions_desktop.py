"""Desktop dialogs for subscription plans and applications render and send the right fields (offscreen Qt)."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

_APP = QApplication.instance() or QApplication([])

from app.desktop import subscriptions_ui as ui  # noqa: E402


class PlanDialogTests(unittest.TestCase):
    def test_new_plan_payload_and_live_example(self):
        d = ui.PlanEditDialog(access_plans=[{"id": 2, "name": "VIP", "kind": "VIP"}])
        d.name.setText("VIP")
        d.access.setCurrentIndex(d.access.findData(2))
        d.price.setValue(150000)
        d.max_units.setValue(24)
        d.length.setText("3:5, 12:15")
        d.cars.setText("2:10")
        body = d.payload()
        self.assertEqual(body["access_plan_id"], 2)
        self.assertEqual(body["unit"], "MONTH")
        self.assertEqual(body["length_discounts"], "3:5, 12:15")
        self.assertIn("2,754,000", d.preview.text())          # 12 months, 2 cars: 3.6M -15 % -10 %

    def test_bad_discount_is_shown_not_raised(self):
        d = ui.PlanEditDialog()
        d.price.setValue(1000)
        d.length.setText("1:50")
        self.assertIn("⚠", d.preview.text())

    def test_edit_dialog_loads_existing_plan(self):
        plan = {"id": 5, "name": "Season", "description": "Any day", "access_plan_id": None, "unit": "WEEK",
                "price_per_unit": 20000, "currency": "TZS", "min_units": 2, "max_units": 8,
                "length_discounts_text": "4:5", "car_discounts_text": "", "online": False, "enabled": True, "sort_order": 3}
        d = ui.PlanEditDialog(plan=plan)
        body = d.payload()
        self.assertEqual((body["unit"], body["min_units"], body["max_units"], body["online"]), ("WEEK", 2, 8, False))


class ApproveDialogTests(unittest.TestCase):
    def test_staff_can_change_plan_and_cars(self):
        application = {"reference": "AP-1", "requested_plan_id": 2, "plates": ["T100AAA", "T200BBB"]}
        plans = [{"id": 1, "name": "Season", "price_per_unit": 80000, "currency": "TZS", "unit_label": "month", "enabled": True},
                 {"id": 2, "name": "VIP", "price_per_unit": 150000, "currency": "TZS", "unit_label": "month", "enabled": True}]
        d = ui.ApproveDialog(None, application, plans)
        self.assertEqual(d.payload()["plan_id"], 2)
        d.plan.setCurrentIndex(d.plan.findData(1))
        d.plates.setPlainText("T100AAA\n\n")
        self.assertEqual(d.payload(), {"plan_id": 1, "plates": ["T100AAA"], "note": ""})


if __name__ == "__main__":
    unittest.main()
