"""Site identity and locale. Product defaults are not Tanzania-specific."""

from __future__ import annotations

from typing import Any


DEFAULT_SITE_ID = 1

# What Settings -> Site offers, and how Python writes it.
DATE_FORMATS = {"DD MMM YYYY": "%d {mon} %Y", "DD/MM/YYYY": "%d/%m/%Y", "MM/DD/YYYY": "%m/%d/%Y", "YYYY-MM-DD": "%Y-%m-%d"}
TIME_FORMATS = {"HH:mm": "%H:%M", "HH:mm:ss": "%H:%M:%S", "hh:mm a": "%I:%M {ampm}"}

DEFAULT_SITE_POLICY: dict[str, Any] = {
    "site_id": DEFAULT_SITE_ID,
    "name": "Parking Site",
    # Short code unique among the operator's sites, and the ISO country of
    # operation. Empty until set in the setup wizard or Settings.
    "site_code": "",
    "country": "",
    "timezone": "UTC",
    "locale": "en",
    "language": "en",
    "currency": "USD",
    "currency_precision": 2,
    "date_format": "DD MMM YYYY",
    "time_format": "HH:mm",
    # True once the two formats were saved by a version that uses them. Older
    # versions stored a format nobody had chosen and printed another one.
    "formats_chosen": False,
    "distance_units": "metric",
    "plate_normalization": "ALNUM_UPPER",
    "plate_validation": "NONE",
    "tax_behavior": "NONE",
    "branding": "",
    "support_contacts": "",
    "public_base_url": "",
    # Parking spaces; 0 = not set, and then only the number of cars is shown.
    "capacity": 0,
    # A casual car inside longer than this is listed as "entry without exit".
    "long_stay_hours": 24,
}

# Named validators a site may opt into. NONE is the product default.
PLATE_VALIDATION_POLICIES = ("NONE", "TZ", "KE", "ZA", "AE", "CUSTOM")
PLATE_NORMALIZATION_POLICIES = ("ALNUM_UPPER", "UPPER_STRIP", "AS_READ")
SUPPORTED_LANGUAGES = ("en", "sw", "ar", "fr", "pt")
