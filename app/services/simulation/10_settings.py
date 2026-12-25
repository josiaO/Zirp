from __future__ import annotations

PRINTER_KEY = "ticket_printer"
PRINTER_FIELDS = ("printer_adapter", "printer_name")

def parking_settings(db: Session) -> dict:
    cached = db.info.get("smartpark.parking_settings") if hasattr(db, "info") else None
    if isinstance(cached, dict):
        return dict(cached)
    row = db.get(SiteSetting, "parking")
    merged = dict(DEFAULT_PARKING_SETTINGS)
    if row and isinstance(row.value, dict):
        merged.update(row.value)
    # Each computer prints on its own printer: what was chosen on one says nothing about another.
    own = db.get(SiteSetting, own_key(PRINTER_KEY))
    if own is not None and isinstance(own.value, dict):
        merged.update({key: own.value[key] for key in PRINTER_FIELDS if key in own.value})
    # Physical lanes must wait for the passage sensor and require a usable
    # receipt before opening.  The development profile intentionally retains
    # the simulator defaults so fixture tests and commissioning remain usable.
    if str(getattr(app_settings, "deployment_profile", "DEVELOPMENT") or "DEVELOPMENT").upper() != "DEVELOPMENT":
        merged["receipt_required_before_open"] = True
        merged["receipt_policy"] = "REQUIRE_TAKEN_BEFORE_OPEN"
        merged["passage_sensing"] = "WAIT_FOR_PASSAGE"
    policy = resolve_receipt_policy(merged)
    merged["receipt_policy"] = policy
    merged["receipt_required_before_open"] = policy_requires_taken(policy)
    if hasattr(db, "info"):
        db.info["smartpark.parking_settings"] = dict(merged)
    return merged

def fixed_parking_rules() -> dict[str, str]:
    """Rules an installed site can't switch off, so the screen says so instead of
    offering a choice that changes nothing."""
    if str(getattr(app_settings, "deployment_profile", "DEVELOPMENT") or "DEVELOPMENT").upper() == "DEVELOPMENT":
        return {}
    return {
        "receipt_policy": "REQUIRE_TAKEN_BEFORE_OPEN",
        "exit_requires_payment": True,
    }

def check_pay_prompt(text: str) -> str:
    """The words with {amount} and {currency} filled in, or ValueError."""
    try:
        return str(text).format(amount="1000", currency="TZS")
    except (KeyError, IndexError, ValueError, AttributeError):
        raise ValueError("Text on the exit display: only {amount} and {currency} can be filled in.") from None

def save_parking_settings(db: Session, payload: dict) -> dict:
    if payload.get("pay_prompt"):
        check_pay_prompt(payload["pay_prompt"])
    current = parking_settings(db)
    keys = set(DEFAULT_PARKING_SETTINGS) | {"receipt_policy"}
    for key in keys:
        if key in payload and payload[key] is not None:
            current[key] = payload[key]
    if "receipt_policy" in payload and payload["receipt_policy"]:
        current["receipt_policy"] = str(payload["receipt_policy"]).strip().upper()
        current["receipt_required_before_open"] = policy_requires_taken(current["receipt_policy"])
    elif "receipt_required_before_open" in payload:
        current["receipt_policy"] = (
            "REQUIRE_TAKEN_BEFORE_OPEN" if payload["receipt_required_before_open"] else "PRINT_AND_OPEN"
        )
    if current.get("printer_name") and str(current.get("printer_adapter") or "simulated") == "simulated":
        current["printer_adapter"] = "system"
    if not current.get("printer_name") and str(current.get("printer_adapter") or "") in {"system", "usb", "a4", "thermal"}:
        current["printer_adapter"] = "simulated"
    row = db.get(SiteSetting, "parking")
    before = row.value if row is not None and isinstance(row.value, dict) else {}
    # The site's row keeps the printer from before every computer had its own; those that never chose one still use it.
    shared = {key: value for key, value in current.items() if key not in PRINTER_FIELDS}
    shared.update({key: before[key] for key in PRINTER_FIELDS if key in before})
    if row is None:
        db.add(SiteSetting(key="parking", value=shared))
    else:
        row.value = shared
    if any(payload.get(key) is not None for key in PRINTER_FIELDS):
        own, chosen = db.get(SiteSetting, own_key(PRINTER_KEY)), {key: current[key] for key in PRINTER_FIELDS}
        if own is None:
            db.add(SiteSetting(key=own_key(PRINTER_KEY), value=chosen))
        else:
            own.value = chosen
    db.commit()
    if hasattr(db, "info"):
        db.info.pop("smartpark.parking_settings", None)
    return parking_settings(db)
