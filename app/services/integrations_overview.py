"""One status card for each connection to the outside, for the desktop and the portal."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.config import settings

READY, ATTENTION, OFF = "ready", "attention", "off"


def money_badge(mode: str) -> dict[str, str]:
    """Whether a driver's real money can move now. *mode* is the ClickPesa mode."""
    provider = str(settings.payments_mobile_provider or "simulated").lower()
    if provider == "test":
        return {"id": "test", "label": "TEST MONEY: nobody is charged, the exit still opens"}
    if provider != "clickpesa":
        return {"id": "off", "label": "OFF: phones can't pay"}
    if mode == "LIVE":
        return {"id": "live", "label": "LIVE: real money"}
    if mode == "MOCK":
        return {"id": "test", "label": "TEST: test server, no real money"}
    return {"id": "off", "label": "OFF: phones can't pay"}


def _money(db: Session) -> dict[str, Any]:
    from app.api.payment_settings import payment_settings_view

    view = payment_settings_view(db)
    badge = view["badge"]
    text = {"live": "Drivers pay with ClickPesa.",
            "test": "Phones can be tried out. Nobody is charged, and the exit still opens."}.get(badge["id"])
    if not text and view["payments_mobile_provider"] != "clickpesa":
        return {"id": "payments", "title": "Mobile money", "badge": badge, "state": OFF, "text": "Drivers pay cash or at a kiosk."}
    text = text or view["reason"] or "ClickPesa is chosen but not finished."
    return {"id": "payments", "title": "Mobile money", "badge": badge,
            "state": {"live": READY, "test": ATTENTION}.get(badge["id"], ATTENTION), "text": text}


def cards(db: Session) -> list[dict[str, Any]]:
    from app.services import public_access
    from app.services.alerts import active_recipients, alert_settings, provider_status
    from app.services.email_sender import missing

    alerts, ready = alert_settings(db), provider_status()
    people = active_recipients(alerts)
    used = {row["channel"] for row in people}

    def channel(name: str, title: str, done: str, todo: str) -> dict[str, Any]:
        state = READY if ready[name] else ATTENTION if name in used else OFF
        return {"id": name, "title": title, "state": state,
                "text": done if ready[name] else f"{todo} Somebody should get alerts this way." if name in used else todo}

    empty = missing()
    if not alerts["enabled"]:
        who = {"state": OFF, "text": "Alerts are switched off. Security messages are still sent."}
    elif not people:
        who = {"state": ATTENTION, "text": "Nobody receives alerts yet."}
    elif lacking := sorted(name for name in used if not ready.get(name)):
        who = {"state": ATTENTION, "text": f"{len(people)} on the list, but {' and '.join(lacking)} is not set up."}
    else:
        who = {"state": READY, "text": f"{len(people)} {'person or system receives' if len(people) == 1 else 'people or systems receive'} alerts."}
    return [
        _money(db),
        {"id": "access", "title": "Internet access", **public_access.summary(db)},
        channel("email", "E-mail", "Set up. Send a test to be sure.", f"Not set up: \"{empty}\" is empty."),
        channel("sms", "SMS", "Set up. Send a test to be sure.", "Not set up."),
        {"id": "alerts", "title": "Alert recipients", **who},
    ]
