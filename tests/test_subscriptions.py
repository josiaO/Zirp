"""VIP / VVIP / Season subscriptions: applications, pricing, online payment, gate access.

No real money: a fake ClickPesa provider reports what each test sets. Plates
here are made-up test values.
"""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.domain import subscriptions as sd
from app.domain import vehicle_groups as vg
from app.domain.parking_engine import LanePolicy, PASSAGE_WAIT
from app.models import (
    AccessPlan,
    NotificationDelivery,
    PaymentIntent,
    PaymentTransaction,
    RegisteredVehicle,
    Role,
    Site,
    StaffNotification,
    Subscription,
    SubscriptionApplication,
    SubscriptionPlan,
    Tariff,
    User,
    UserRole,
    VehicleGroup,
)

RULES = {
    "currency": "TZS", "day_start": "00:00:00", "day_end": "23:59:59",
    "free_day_seconds": 2700, "free_night_seconds": 2700, "day_block_seconds": 2700,
    "night_block_seconds": 2700, "day_block_fee": 1000, "night_block_fee": 1000,
    "daily_wrap_fee": 34000, "over_1000_subtract": 1000,
}


class PricingTests(unittest.TestCase):
    def terms(self, **over):
        base = dict(unit=sd.MONTH, price_per_unit=Decimal("150000"), min_units=1, max_units=24,
                    length_tiers=sd.parse_tiers("3:5, 12:15", what="length"),
                    car_tiers=sd.parse_tiers([{"min": 2, "percent": 10}], what="cars"))
        base.update(over)
        return sd.PlanTerms(**base)

    def test_price_grows_with_months_and_cars_and_discounts_apply(self):
        one = sd.quote(self.terms(), units=1, cars=1)
        self.assertEqual(one.total, Decimal("150000"))
        three = sd.quote(self.terms(), units=3, cars=1)
        self.assertEqual(three.total, Decimal("427500"))                   # 450,000 - 5 %
        year_two_cars = sd.quote(self.terms(), units=12, cars=2)
        self.assertEqual(year_two_cars.subtotal, Decimal("3600000"))
        self.assertEqual(year_two_cars.length_percent, Decimal("15"))
        self.assertEqual(year_two_cars.car_percent, Decimal("10"))
        self.assertEqual(year_two_cars.total, Decimal("2754000"))         # 3.6M -15 % -10 %
        self.assertEqual(year_two_cars.length_discount + year_two_cars.car_discount + year_two_cars.total,
                         year_two_cars.subtotal)
        self.assertLess(sd.quote(self.terms(), units=11, cars=1).length_percent, Decimal("15"))

    def test_limits_and_bad_discounts_are_refused(self):
        with self.assertRaises(sd.PricingError):
            sd.quote(self.terms(), units=25, cars=1)
        with self.assertRaises(sd.PricingError):
            sd.quote(self.terms(min_units=3), units=1, cars=1)
        with self.assertRaises(sd.PricingError):
            sd.parse_tiers("1:10", what="length")         # a tier must start at 2+
        with self.assertRaises(sd.PricingError):
            sd.parse_tiers("3:100", what="length")
        with self.assertRaises(sd.PricingError):
            sd.parse_tiers("three:5", what="length")
        with self.assertRaises(sd.PricingError):
            sd.validate_terms(self.terms(price_per_unit=Decimal(0)))

    def test_periods_use_calendar_months_and_renewals_stack(self):
        jan31 = datetime(2026, 1, 31, 9, tzinfo=timezone.utc)
        self.assertEqual(sd.add_units(jan31, sd.MONTH, 1), datetime(2026, 2, 28, 9, tzinfo=timezone.utc))
        self.assertEqual(sd.add_units(jan31, sd.YEAR, 1), datetime(2027, 1, 31, 9, tzinfo=timezone.utc))
        self.assertEqual(sd.add_units(jan31, sd.WEEK, 2), jan31 + timedelta(days=14))
        now = datetime(2026, 5, 1, tzinfo=timezone.utc)
        paid_until = datetime(2026, 6, 15, tzinfo=timezone.utc)
        self.assertEqual(sd.next_start(now, paid_until), paid_until)
        self.assertEqual(sd.next_start(now, now - timedelta(days=1)), now)


class FakeProvider:
    """Stands in for ClickPesa: collection is accepted; status is whatever the test sets."""

    id = "clickpesa"
    method = "MOBILE_MONEY"

    def __init__(self):
        self.answer = {"status": "PENDING"}
        self.counter = 0

    async def create_intent(self, request):
        self.counter += 1
        return {"tx_ref": f"TESTREF{self.counter:04d}", "phone": "+255712000001", "amount": request["amount"],
                "currency": request.get("currency") or "TZS"}

    async def initiate_collection(self, request):
        return {"status": "PENDING", "provider_ref": f"P{self.counter}", "message": "prompt sent"}

    async def query_status(self, ref):
        return {"tx_ref": ref, **self.answer}


class SubscriptionFlowTests(unittest.TestCase):
    def setUp(self):
        from app.api_main import app, ensure_roles
        from app.db import get_db
        from app.security import hash_password
        from app.services import payment_prompt_guard

        payment_prompt_guard.reset()
        from app.services.subscriptions import links_guard

        links_guard().reset()
        self.app = app
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)

        def override():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override
        with self.Session() as db:
            db.add(Site(id=1, name="Site", currency="TZS"))
            db.add(Tariff(site_id=1, name="Car1", car_type="Car1", currency="TZS", rules=RULES, active=True))
            db.add_all([AccessPlan(id=1, site_id=1, name="VIP", kind="VIP", auto_open=True),
                        AccessPlan(id=2, site_id=1, name="VVIP", kind="VVIP", auto_open=True)])
            db.flush()
            ensure_roles(db)
            from app.domain.modules import PROFILE_PARKING_PRO
            from app.services.modules import apply_profile

            apply_profile(db, PROFILE_PARKING_PRO)     # includes the public pay website
            user = User(username="admin", full_name="Office Admin", password_hash=hash_password("correct-horse"))
            db.add(user)
            db.flush()
            db.add(UserRole(user_id=user.id, role_id=db.scalar(select(Role.id).where(Role.name == "Admin"))))
            db.commit()
        self.client = TestClient(app)
        token = self.client.post("/auth/login", json={"username": "admin", "password": "correct-horse"}).json()["token"]
        self.h = {"Authorization": f"Bearer {token}"}
        self.provider = FakeProvider()
        self.patches = [
            patch("app.services.mobile_payments.payment_provider_for", lambda pid: self.provider),
            patch("app.services.mobile_payments.is_external_provider", lambda pid: pid == "clickpesa"),
            patch("app.services.mobile_payments.active_mobile_provider_id", lambda: "clickpesa"),
        ]
        for p in self.patches:
            p.start()
        self.vip = self.make_plan("VIP", access_plan_id=1, price=150000, length="3:5, 12:15", cars="2:10")
        self.vvip = self.make_plan("VVIP", access_plan_id=2, price=300000)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.client.close()
        self.app.dependency_overrides.clear()
        self.engine.dispose()

    # -- helpers --------------------------------------------------------------
    def make_plan(self, name, *, access_plan_id, price, length="", cars=""):
        res = self.client.post("/subscription-plans", headers=self.h, json={
            "name": name, "access_plan_id": access_plan_id, "unit": "MONTH", "price_per_unit": price,
            "min_units": 1, "max_units": 24, "length_discounts": length, "car_discounts": cars,
        })
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def apply(self, **over):
        from app.services.public_ingress import reset_rate_limiter

        reset_rate_limiter()   # each call stands for a different applicant
        body = {"applicant_name": "Test Applicant", "phone": "0712 000 001", "applicant_type": "PERSONAL",
                "has_business_inside": False, "requested_plan_id": self.vip["id"],
                "plates": ["T100TST", "T200TST", "T300TST"], "reason": "I park here every working day."}
        body.update(over)
        return self.client.post("/api/public/subscription-applications", json=body)

    def approve(self, **over):
        res = self.apply()
        self.assertEqual(res.status_code, 200, res.text)
        app_id = self.client.get("/subscription-applications", headers=self.h).json()[0]["id"]
        ok = self.client.post(f"/subscription-applications/{app_id}/approve", headers=self.h, json=over)
        self.assertEqual(ok.status_code, 200, ok.text)
        return res.json(), ok.json()

    def settle_latest(self):
        from app.services.mobile_payments import settle_intent

        with self.Session() as db:
            intent = db.scalar(select(PaymentIntent).order_by(PaymentIntent.id.desc()))
            return asyncio.run(settle_intent(db, intent))

    def entitlement(self, plate):
        from app.services.access import lookup_entitlement

        with self.Session() as db:
            return lookup_entitlement(db, plate, site_id=1, strict=True)

    # -- applications ------------------------------------------------------------
    def test_anyone_may_apply_without_a_business_and_the_mall_is_told(self):
        with self.Session() as db:
            from app.services.alerts import save_alert_settings

            save_alert_settings(db, {"enabled": True, "recipients": [{"channel": "sms", "to": "0713000002"}]})
            db.commit()
        res = self.apply()
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["reference"].startswith("AP-"))
        with self.Session() as db:
            note = db.scalar(select(StaffNotification).where(StaffNotification.kind == "SUBSCRIPTION_APPLICATION"))
            self.assertIn("VIP", note.title)
            self.assertIn("no business inside", note.body)
            self.assertEqual(db.scalar(select(func.count()).select_from(NotificationDelivery)), 1)
        status = self.client.get(f"/api/public/subscription-applications/{res.json()['status_token']}").json()
        self.assertEqual(status["status"], "SUBMITTED")
        self.assertEqual(status["payment_link_token"], "")

    def test_application_validation(self):
        self.assertEqual(self.apply(has_business_inside=True, business_name="").status_code, 400)
        self.assertEqual(self.apply(applicant_type="COMPANY", company_name="").status_code, 400)
        self.assertEqual(self.apply(reason="short").status_code, 400)
        self.assertEqual(self.apply(plates=[]).status_code, 400)
        self.assertEqual(self.apply(phone="12").status_code, 400)
        self.assertEqual(self.apply(website="http://spam").status_code, 400)       # honeypot
        ok = self.apply(has_business_inside=True, business_name="Shop A", business_location="Ground floor")
        self.assertEqual(ok.status_code, 200, ok.text)

    def test_people_can_apply_before_plans_exist_and_the_office_picks_one(self):
        res = self.apply(requested_plan_id=None)
        self.assertEqual(res.status_code, 200, res.text)
        with self.Session() as db:
            note = db.scalar(select(StaffNotification).where(StaffNotification.kind == "SUBSCRIPTION_APPLICATION"))
            self.assertIn("New parking application", note.title)
        app_id = self.client.get("/subscription-applications", headers=self.h).json()[0]["id"]
        refused = self.client.post(f"/subscription-applications/{app_id}/approve", headers=self.h, json={})
        self.assertEqual(refused.status_code, 409)                    # the office must choose a plan
        self.assertIn("Choose an enabled plan", refused.text)
        ok = self.client.post(f"/subscription-applications/{app_id}/approve", headers=self.h,
                              json={"plan_id": self.vvip["id"]})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(self.apply(requested_plan_id=999).status_code, 400)  # unknown plan

    def test_office_only_plans_can_be_applied_for_but_not_bought_online(self):
        desk = self.client.patch(f"/subscription-plans/{self.vvip['id']}", headers=self.h, json={"online": False})
        self.assertEqual(desk.status_code, 200, desk.text)
        pay = [p["name"] for p in self.client.get("/api/public/subscription-plans").json()]
        apply = {p["name"]: p["online"] for p in self.client.get("/api/public/subscription-plans?purpose=apply").json()}
        self.assertEqual(pay, ["VIP"])
        self.assertEqual(apply, {"VIP": True, "VVIP": False})
        self.assertEqual(self.apply(requested_plan_id=self.vvip["id"]).status_code, 200)

    def test_lost_link_is_texted_only_to_the_accounts_own_phone(self):
        from app.services.public_ingress import reset_rate_limiter

        def links_sent():
            with self.Session() as db:
                return [d.text for d in db.scalars(select(NotificationDelivery)).all() if "parking links" in (d.text or "")]

        _, approved = self.approve()
        reset_rate_limiter()
        self.assertEqual(self.client.post("/api/public/subscription-links", json={"phone": "0712 000 001"}).status_code, 200)
        self.assertEqual(links_sent(), [])                     # no public address set: nothing can be sent
        with patch("app.services.receipts.settings.public_base_url", "https://park.example"):
            reset_rate_limiter()
            other = self.client.post("/api/public/subscription-links", json={"phone": "0719 999 999"})
            self.assertEqual(other.status_code, 200)            # same answer for a number with no account
            self.assertEqual(links_sent(), [])
            reset_rate_limiter()
            self.client.post("/api/public/subscription-links", json={"phone": "+255712000001"})
        sent = links_sent()
        self.assertEqual(len(sent), 1)
        self.assertIn(f"https://park.example/m/{approved['portal_token']}", sent[0])
        with self.Session() as db:
            to = db.scalar(select(NotificationDelivery.recipient).where(NotificationDelivery.text == sent[0]))
        self.assertTrue(to.endswith("712000001"))
        with patch("app.services.receipts.settings.public_base_url", "https://park.example"):
            reset_rate_limiter()
            again = self.client.post("/api/public/subscription-links", json={"phone": "0712 000 001"})
        self.assertEqual(again.status_code, 200)                 # same answer...
        self.assertEqual(len(links_sent()), 1)                   # ...but the owner is not texted twice in 10 minutes
        reset_rate_limiter()
        self.assertEqual(self.client.post("/api/public/subscription-links", json={"phone": "12"}).status_code, 400)

    def test_approval_creates_account_but_no_access_until_paid(self):
        applied, approved = self.approve()
        status = self.client.get(f"/api/public/subscription-applications/{applied['status_token']}").json()
        self.assertEqual(status["status"], "APPROVED")
        self.assertEqual(status["payment_link_token"], approved["portal_token"])
        with self.Session() as db:
            group = db.get(VehicleGroup, approved["group_id"])
            self.assertEqual(group.billing, sd.BILLING_SUBSCRIPTION)
            self.assertEqual(group.approved_plan_id, self.vip["id"])
            self.assertEqual(db.scalar(select(func.count()).select_from(RegisteredVehicle)
                                       .where(RegisteredVehicle.group_id == group.id)), 3)
        ent = self.entitlement("T100TST")
        self.assertFalse(ent.registered)                     # approved, not paid: ordinary visitor
        self.assertEqual(ent.kind, "CASUAL")

    def test_declined_application_gets_no_account(self):
        self.apply()
        app_id = self.client.get("/subscription-applications", headers=self.h).json()[0]["id"]
        self.assertEqual(self.client.post(f"/subscription-applications/{app_id}/decline", headers=self.h,
                                          json={"note": ""}).status_code, 409)
        res = self.client.post(f"/subscription-applications/{app_id}/decline", headers=self.h,
                               json={"note": "Spaces are full this quarter"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["status"], "DECLINED")
        with self.Session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(VehicleGroup)), 0)

    def test_payment_link_only_for_approved_accounts(self):
        self.assertEqual(self.client.get("/api/public/subscriptions/" + "x" * 32).status_code, 404)
        self.assertEqual(self.client.get("/api/public/subscriptions/short").status_code, 404)

    # -- online payment -----------------------------------------------------------
    def test_online_payment_verified_once_then_gate_opens_for_paid_cars(self):
        _, approved = self.approve()
        token = approved["portal_token"]
        page = self.client.get(f"/api/public/subscriptions/{token}").json()
        self.assertEqual(sorted(page["account"]["cars"]), ["T100TST", "T200TST", "T300TST"])
        self.assertEqual([p["name"] for p in page["plans"]], ["VIP", "VVIP"])
        quote = self.client.get(f"/api/public/subscriptions/{token}/quote",
                                params={"plan_id": self.vip["id"], "units": 12, "cars": 3}).json()
        self.assertEqual(quote["subtotal"], 5400000)
        self.assertEqual(quote["total"], 4131000)            # 5.4M -15 % -10 %
        pay = self.client.post(f"/api/public/subscriptions/{token}/pay", json={
            "plan_id": self.vip["id"], "units": 12, "cars": 3, "phone": "0712000001", "amount": 1})
        self.assertEqual(pay.status_code, 200, pay.text)
        self.assertEqual(pay.json()["intent"]["amount"], 4131000)  # the browser never sets the amount
        self.assertFalse(self.entitlement("T100TST").registered)     # not paid yet

        self.provider.answer = {"status": "SUCCEEDED", "amount": "4131000", "currency": "TZS",
                                "provider_transaction_id": "CPTX1"}
        first = self.settle_latest()
        self.assertTrue(first["credited"])
        again = self.settle_latest()                              # duplicate webhook / reconcile
        self.assertTrue(again["duplicate"])
        with self.Session() as db:
            txns = db.scalars(select(PaymentTransaction)).all()
            self.assertEqual(len(txns), 1)
            self.assertIsNone(txns[0].session_id)
            self.assertEqual(float(txns[0].amount), 4131000)
            sub = db.scalar(select(Subscription).where(Subscription.state == sd.ACTIVE))
            self.assertEqual(sub.cars, 3)
            self.assertEqual((sub.ends_at - sub.starts_at).days, 365)
        ent = self.entitlement("T200TST")
        self.assertTrue(ent.registered)
        self.assertEqual(ent.kind, "VIP")
        self.assertEqual(ent.plan_name, "VIP")
        account = self.client.get(f"/api/public/subscriptions/{token}").json()["account"]
        self.assertEqual(account["paid_seats"], 3)
        self.assertIsNotNone(account["paid_until"])

    def test_amount_mismatch_never_activates(self):
        _, approved = self.approve()
        token = approved["portal_token"]
        self.client.post(f"/api/public/subscriptions/{token}/pay",
                         json={"plan_id": self.vip["id"], "units": 1, "cars": 1, "phone": "0712000001"})
        self.provider.answer = {"status": "SUCCEEDED", "amount": "1000", "currency": "TZS", "provider_transaction_id": "X"}
        self.assertEqual(self.settle_latest()["status"], "MISMATCH")
        with self.Session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(PaymentTransaction)), 0)
        self.assertFalse(self.entitlement("T100TST").registered)

    def test_failed_payment_marks_subscription_failed(self):
        _, approved = self.approve()
        self.client.post(f"/api/public/subscriptions/{approved['portal_token']}/pay",
                         json={"plan_id": self.vip["id"], "units": 1, "cars": 1, "phone": "0712000001"})
        self.provider.answer = {"status": "FAILED", "error": "insufficient balance"}
        self.settle_latest()
        with self.Session() as db:
            self.assertEqual(db.scalar(select(Subscription.state)), sd.FAILED)

    def test_choosing_another_plan_is_allowed_and_the_mall_is_notified(self):
        _, approved = self.approve()
        self.client.post(f"/api/public/subscriptions/{approved['portal_token']}/pay",
                         json={"plan_id": self.vvip["id"], "units": 1, "cars": 1, "phone": "0712000001"})
        self.provider.answer = {"status": "SUCCEEDED", "amount": "300000", "currency": "TZS", "provider_transaction_id": "V1"}
        self.settle_latest()
        self.assertEqual(self.entitlement("T100TST").kind, "VVIP")
        with self.Session() as db:
            note = db.scalar(select(StaffNotification).where(StaffNotification.kind == "SUBSCRIPTION_PLAN_CHANGED"))
            self.assertIsNotNone(note)
            self.assertIn("VVIP instead of VIP", note.title)
        unread = self.client.get("/staff-notifications", headers=self.h, params={"unread": True}).json()
        self.assertTrue(any(n["kind"] == "SUBSCRIPTION_PLAN_CHANGED" for n in unread))

    def test_cannot_pay_for_more_cars_than_registered(self):
        _, approved = self.approve(plates=["T100TST"])
        res = self.client.get(f"/api/public/subscriptions/{approved['portal_token']}/quote",
                              params={"plan_id": self.vip["id"], "units": 1, "cars": 2})
        self.assertEqual(res.status_code, 400)

    # -- desk payments, renewals, seats -------------------------------------------
    def test_desk_renewal_stacks_after_the_current_period(self):
        _, approved = self.approve()
        gid = approved["group_id"]
        first = self.client.post(f"/vehicle-groups/{gid}/subscriptions", headers=self.h,
                                 json={"plan_id": self.vip["id"], "units": 1, "cars": 1, "method": "CASH"})
        self.assertEqual(first.status_code, 200, first.text)
        second = self.client.post(f"/vehicle-groups/{gid}/subscriptions", headers=self.h,
                                  json={"plan_id": self.vip["id"], "units": 2, "cars": 1, "method": "CASH"})
        self.assertEqual(second.json()["subscription"]["starts_at"], first.json()["subscription"]["ends_at"])
        discounted = self.client.post(f"/vehicle-groups/{gid}/subscriptions", headers=self.h,
                                      json={"plan_id": self.vip["id"], "units": 1, "cars": 1, "amount": 100000})
        self.assertEqual(discounted.status_code, 400)            # a different amount needs a reason
        with self.Session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(PaymentTransaction)), 2)

    def test_paid_cars_decide_how_many_may_be_inside_at_once(self):
        from app.services.access import lookup_entitlement
        from app.services.parking_sessions import start_entry

        _, approved = self.approve()
        gid = approved["group_id"]
        self.client.post(f"/vehicle-groups/{gid}/subscriptions", headers=self.h,
                         json={"plan_id": self.vip["id"], "units": 1, "cars": 2, "method": "CASH"})
        policy = LanePolicy(passage_sensing=PASSAGE_WAIT, subscriber_skip_receipt=True)
        with self.Session() as db:
            for n, plate in enumerate(("T100TST", "T200TST")):
                ent = lookup_entitlement(db, plate, site_id=1, strict=True)
                _, created = start_entry(db, plate=plate, event_id=f"e{n}", site_id=1, parker_kind=ent.kind,
                                         policy=policy, entitlement=ent)
                self.assertTrue(created)
            ent = lookup_entitlement(db, "T300TST", site_id=1, strict=True)
            with self.assertRaises(vg.GroupOccupied):              # only 2 cars paid for
                start_entry(db, plate="T300TST", event_id="e3", site_id=1, parker_kind=ent.kind,
                            policy=policy, entitlement=ent)

    def test_expired_subscription_means_ordinary_visitor(self):
        _, approved = self.approve()
        gid = approved["group_id"]
        self.client.post(f"/vehicle-groups/{gid}/subscriptions", headers=self.h,
                         json={"plan_id": self.vip["id"], "units": 1, "cars": 3, "method": "CASH"})
        from app.services.access import lookup_entitlement

        with self.Session() as db:
            later = datetime.now(timezone.utc) + timedelta(days=40)
            self.assertFalse(lookup_entitlement(db, "T100TST", site_id=1, strict=True, at=later).registered)
            self.assertTrue(lookup_entitlement(db, "T100TST", site_id=1, strict=True).registered)


class PublicIngressTests(unittest.TestCase):
    def test_subscription_routes_are_public_with_limits(self):
        from app.services.public_ingress import PUBLIC_RATE_LIMITS, public_route_category

        tok = "a" * 32
        self.assertEqual(public_route_category("/api/public/subscription-applications", "POST"), "subscription-apply")
        self.assertEqual(public_route_category(f"/api/public/subscription-applications/{tok}", "GET"), "subscription-status")
        self.assertEqual(public_route_category(f"/api/public/subscriptions/{tok}", "GET"), "subscription-account")
        self.assertEqual(public_route_category(f"/api/public/subscriptions/{tok}/quote", "GET"), "subscription-quote")
        self.assertEqual(public_route_category(f"/api/public/subscriptions/{tok}/pay", "POST"), "subscription-pay")
        self.assertIsNone(public_route_category(f"/api/public/subscriptions/{tok}/pay", "GET"))
        self.assertIsNone(public_route_category("/subscription-plans", "POST"))         # staff only
        self.assertIsNone(public_route_category("/subscription-applications", "GET"))
        self.assertEqual(PUBLIC_RATE_LIMITS["subscription-apply"], (10, 600.0))
        self.assertEqual(public_route_category("/api/public/subscription-links", "POST"), "subscription-links")
        self.assertEqual(PUBLIC_RATE_LIMITS["subscription-links"], (3, 600.0))


if __name__ == "__main__":
    unittest.main()
