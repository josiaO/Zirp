"""Settings → Tickets: paper width, language, the site's own lines, and the preview."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.infrastructure.hardware.printers import ReceiptDocument, escpos_bytes, receipt_html, ticket_layout
from app.services.ticket_settings import validate


def _doc(**options) -> ReceiptDocument:
    document = ReceiptDocument(
        site_name="Harbour Park", plate="T482ABC", entry_time="18 Nov 2026 14:38 EAT", entry_gate="1# Entry",
        public_reference="8Q7K-4M2P", public_url="", payment_instructions="", body_text="", qr_payload="",
        rate="45m free · TZS 1,000/hr", language=options.pop("language", "both"),
    )
    for key, value in options.items():
        setattr(document, key, value)
    return document


def _text_lines(data: bytes) -> list[bytes]:
    """Printed text of each line, without the ESC/GS codes in front of it."""
    out = []
    for line in data.split(b"\n"):
        text = line.split(b"\x1ba")[-1]
        if text[:1] in (b"\x00", b"\x01"):
            text = text[1:]
        if text.startswith((b"\x1b", b"\x1d")):
            continue
        out.append(text)
    return out


def test_58mm_ticket_fits_32_columns():
    data = escpos_bytes(_doc(paper_width_mm=58, header_lines=["Plot 12, Ohio Street, Dar es Salaam"],
                             footer_lines=["Thank you for parking with us"], help_phone="0712 345 678"))
    for text in _text_lines(data):
        assert len(text) <= 32, text


def test_wide_lines_wrap_at_half_the_columns_on_58mm():
    layout = ticket_layout(_doc(paper_width_mm=58, site_name="Mlimani City Shopping Centre Parking"))
    site = [line for line in layout if line.size == "wide"]
    assert site and all(len(line.text) <= 16 for line in site)
    # The bilingual reference is longer than 16 characters: it prints at normal size instead.
    ref = next(line for line in layout if "8Q7K-4M2P" in line.text)
    assert ref.size == ""


def test_custom_lines_and_help_phone_are_printed_in_place():
    data = escpos_bytes(_doc(header_lines=["Plot 12, Ohio Street"], footer_lines=["Asante kwa kuegesha nasi"],
                             help_phone="0712 345 678", language="sw"))
    assert data.index(b"Harbour Park") < data.index(b"Plot 12, Ohio Street") < data.index(b"T 482 ABC")
    assert b"Msaada: 0712 345 678" in data
    assert data.index(b"Msaada") < data.index(b"Asante kwa kuegesha nasi") < data.rindex(b"\x1dV\x00")


def test_toggles_hide_rate_gate_reference_and_exit_note():
    data = escpos_bytes(_doc(language="en", show_rate=False, show_gate=False, show_reference=False, show_exit_note=False))
    for hidden in (b"RATE", b"GATE", b"8Q7K-4M2P", b"Scan it at the exit"):
        assert hidden not in data
    assert b"T 482 ABC" in data and b"to pay" in data


def test_preview_html_matches_the_printed_lines():
    document = _doc(language="en", footer_lines=["Open 24 hours"])
    page = receipt_html(document)
    assert "width:48ch" in page and "T 482 ABC" in page and "Open 24 hours" in page
    assert "<script" not in page
    assert "width:32ch" in receipt_html(_doc(paper_width_mm=58))


def test_validation_rejects_what_would_not_print():
    with pytest.raises(ValueError):
        validate({"paper_width_mm": 76})
    for feed in (0, 4, 81, "far"):
        with pytest.raises(ValueError):
            validate({"cut_feed_mm": feed})
    with pytest.raises(ValueError):
        validate({"ticket_size": "huge"})
    assert validate({"ticket_size": "large"})["ticket_size"] == "large" and validate({})["ticket_size"] == "small"
    assert validate({"cut_feed_mm": 45})["cut_feed_mm"] == 45 and validate({})["cut_feed_mm"] == 30
    with pytest.raises(ValueError):
        validate({"language": "fr"})
    with pytest.raises(ValueError):
        validate({"header_lines": ["a", "b", "c", "d"]})
    with pytest.raises(ValueError):
        validate({"footer_lines": ["x" * 49]})
    with pytest.raises(ValueError):
        validate({"help_phone": "call me maybe"})
    with pytest.raises(ValueError):
        validate({"show_rate": "yes"})
    with pytest.raises(ValueError):
        validate({"logo": "x"})
    ok = validate({"header_lines": "  Plot 12 \n\n TIN 123-456-789 ", "paper_width_mm": "58"})
    assert ok["header_lines"] == ["Plot 12", "TIN 123-456-789"] and ok["paper_width_mm"] == 58


class TicketSettingsApiTests(unittest.TestCase):
    def setUp(self):
        from app.api_main import app, ensure_roles
        from app.db import Base, get_db
        from app.models import Role, User, UserRole
        from app.security import hash_password

        self.app = app
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        Session = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)

        def override_get_db():
            db = Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        with Session() as db:
            ensure_roles(db)
            role = db.scalar(select(Role).where(Role.name == "Admin")) or db.scalar(select(Role).where(Role.name == "Supervisor"))
            user = User(username="boss", full_name="Boss", password_hash=hash_password("correct-horse"))
            db.add(user)
            db.flush()
            db.add(UserRole(user_id=user.id, role_id=role.id))
            db.commit()
        self.client = TestClient(app)
        r = self.client.post("/auth/login", json={"username": "boss", "password": "correct-horse"})
        self.assertEqual(r.status_code, 200, r.text)
        self.headers = {"Authorization": f"Bearer {r.json()['token']}"}

    def tearDown(self):
        self.client.close()
        self.app.dependency_overrides.clear()
        self.engine.dispose()

    def test_defaults_then_save_then_preview(self):
        r = self.client.get("/settings/ticket", headers=self.headers)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["paper_width_mm"], 80)
        r = self.client.patch("/settings/ticket", headers=self.headers, json={
            "paper_width_mm": 58, "language": "sw", "footer_lines": ["Karibu tena"], "help_phone": "0712 345 678",
        })
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["paper_width_mm"], 58)
        page = self.client.get("/settings/ticket/preview", headers=self.headers)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Karibu tena", page.text)
        self.assertIn("Changanua kwa simu", page.text)
        self.assertIn("width:32ch", page.text)
        draft = self.client.post("/settings/ticket/preview", headers=self.headers, json={"paper_width_mm": 80, "language": "en"})
        self.assertEqual(draft.status_code, 200)
        self.assertIn("Scan with your phone", draft.text)
        # The draft was not saved.
        self.assertEqual(self.client.get("/settings/ticket", headers=self.headers).json()["paper_width_mm"], 58)

    def test_bad_values_are_422_and_anonymous_is_refused(self):
        r = self.client.patch("/settings/ticket", headers=self.headers, json={"paper_width_mm": 76})
        self.assertEqual(r.status_code, 422)
        self.assertIn(self.client.get("/settings/ticket").status_code, (401, 403))
        self.assertIn(self.client.get("/settings/ticket/preview").status_code, (401, 403))
