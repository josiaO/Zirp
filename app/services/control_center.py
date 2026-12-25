"""Every setting of the product, each with exactly one home.

Before this, a setting lived on a screen, in ``zirp.env`` (edited with a text
editor on the server) or in a hidden API. This registry covers all of them and
a test fails when a new setting is added without a home here:

* ``FIELDS``    edited under Settings -> Integrations or Settings -> Advanced;
* ``ELSEWHERE`` has its own screen; the search points there, never edits it;
* ``LOCKED``    decided by the setup wizard, or a safety interlock;
* ``RETIRED``   read by nothing any more; kept so old files still load.

Where a value is kept (``scope``):

* ``site``   in the site database, so every Zirp PC uses it;
* ``server`` on this server: secrets in its secret store (``integration_secrets``),
  and values needed before the database opens in its ``zirp.env``;
* ``flags``  the existing video/recognition flags row.

One rule decides which value counts: the screen wins, ``zirp.env`` is the
install default. A value that no longer validates is ignored, never a reason
not to start. ``SMARTPARK_IGNORE_SAVED_SETTINGS=1`` starts without the saved
values if one of them ever stops a service.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import typing
from dataclasses import dataclass
from typing import Any

from app.config import settings
from app.services.settings_help import HELP

log = logging.getLogger("smartpark")
KEY = "advanced"
IGNORE_ENV = "SMARTPARK_IGNORE_SAVED_SETTINGS"


@dataclass(frozen=True)
class Group:
    id: str
    area: str                    # integrations | advanced
    title: str
    note: str
    test: str = ""               # what the Test button does
    test_to: str = ""            # what to type for the test ("" = nothing)
    presets: tuple = ()          # {"label", "note", "values"}: fills in several settings at once


@dataclass(frozen=True)
class Field:
    name: str
    group: str
    label: str
    help: str = ""
    scope: str = "site"
    live: bool = False           # used on the next read; otherwise after a restart
    choices: tuple = ()
    low: float | None = None
    high: float | None = None
    caution: str = ""            # asked before saving
    when: tuple = ()             # ("other_setting", value): shown only with that choice
    hidden: bool = False         # still obeyed, but replaced by another setting on the screen


def _mail_server(label: str, host: str, port: int, security: str, note: str) -> dict[str, Any]:
    return {"label": label, "note": note, "values": {
        "alerts_email_provider": "smtp", "alerts_smtp_host": host, "alerts_smtp_port": port, "alerts_smtp_security": security}}


MAIL_PRESETS = (
    _mail_server("Gmail", "smtp.gmail.com", 587, "starttls",
                 "User name: your whole Gmail address. Password: an app password from myaccount.google.com/apppasswords. "
                 "Google offers it only when 2-Step Verification is on."),
    _mail_server("Microsoft 365", "smtp.office365.com", 587, "starttls",
                 "User name: the whole address. Your Microsoft 365 administrator must allow \"Authenticated SMTP\" for this mailbox. "
                 "Microsoft is phasing out this kind of sign-in, so for a new setup Resend is the safer choice."),
    _mail_server("Zoho Mail, free or personal", "smtp.zoho.com", 465, "ssl",
                 "User name: the whole address. With two-factor sign-in on, make an app password in your Zoho account. "
                 "Outside the US, use the server name shown in Zoho Mail's settings."),
    _mail_server("Zoho Mail, paid with your own domain", "smtppro.zoho.com", 465, "ssl",
                 "User name: the whole address. With two-factor sign-in on, make an app password in your Zoho account. "
                 "Outside the US, use the server name shown in Zoho Mail's settings."),
)

GROUPS = (
    Group("email", "integrations", "E-mail", "How Zirp sends e-mail. Who receives it is under Alert recipients.",
          "Send a test e-mail", "E-mail address", MAIL_PRESETS),
    Group("sms", "integrations", "SMS", "Text messages for alerts. Who receives them is under Alert recipients.",
          "Send a test SMS", "Phone number"),
    Group("webhook", "integrations", "Webhook", "Sends alerts to your own system, signed so it can trust them. "
          "The addresses are under Alert recipients.", "Send a test webhook", "https:// address"),
    Group("delivery", "integrations", "Delivery", "Shared by every alert channel."),
    Group("ai", "integrations", "AI second opinion", "Optional. Asks a cloud model about uncertain plates. "
          "It never opens a barrier, and parking works without it. The answers are on the Detections page.",
          "Test the AI"),
    Group("printer", "integrations", "Network printer", "For a receipt printer with its own network address. "
          "Choose it under Parking rules, where USB and Windows printers are too.", "Print a test ticket"),
    Group("payments", "integrations", "Payment timing", "ClickPesa keys are under Mobile money."),
    Group("public", "integrations", "Network and kiosk ports", "How phones and kiosks reach this server. The guide is under Internet access."),
    Group("plates", "advanced", "Plate reading", "Each camera's zone and trigger line are set in its calibration."),
    Group("capture", "advanced", "Captures and repeats", "When reads count as the same car, and how long photos are kept."),
    Group("video", "advanced", "Video", "Defaults for every camera."),
    Group("pipeline", "advanced", "Video and recognition engine", "Switches for the engine itself."),
    Group("cameras", "advanced", "Camera connections", "Defaults for adding and talking to cameras."),
    Group("gates", "advanced", "Gates and loops", "Barrier outputs and ground-loop boards."),
    Group("system", "advanced", "System", "Logs, watchdogs and the shared cache."),
    Group("database", "advanced", "Database link", "How long Zirp waits for PostgreSQL. The address is set by the setup wizard."),
)

_S = {"low": 0.0, "high": 600.0}


def _f(name, label, help="", **options) -> tuple:
    return name, label, help, options


def _fields(group: str, *rows, **shared) -> list[Field]:
    return [Field(name=name, group=group, label=label, help=help, **{**shared, **options})
            for name, label, help, options in rows]


FIELDS: dict[str, Field] = {field.name: field for field in (
    *_fields("email",
        _f("alerts_email_provider", "Send e-mail with",
           choices=(("resend", "Resend (recommended)"), ("smtp", "Normal mail server (SMTP)"))),
        _f("alerts_resend_api_key", "Resend API key", "From resend.com/api-keys. It starts with re_", scope="server",
           when=("alerts_email_provider", "resend")),
        _f("alerts_smtp_from", "From address", "For example: parking@yourdomain.com"),
        _f("alerts_email_from_name", "From name", "Shown next to the address"),
        _f("alerts_smtp_host", "Mail server", "For example: smtp.gmail.com", when=("alerts_email_provider", "smtp")),
        _f("alerts_smtp_port", "Port", "Usually 587 for STARTTLS, 465 for SSL", low=1, high=65535, when=("alerts_email_provider", "smtp")),
        _f("alerts_smtp_security", "Security", when=("alerts_email_provider", "smtp"),
           choices=(("starttls", "STARTTLS"), ("ssl", "SSL"), ("none", "None (not encrypted)"))),
        _f("alerts_smtp_starttls", "Encrypt with STARTTLS", hidden=True),
        _f("alerts_smtp_verify_certificate", "Check the server's certificate", when=("alerts_email_provider", "smtp"),
           caution="Without this check another computer could pose as the mail server and read the password."),
        _f("alerts_smtp_username", "User name", when=("alerts_email_provider", "smtp")),
        _f("alerts_smtp_password", "Password", scope="server", when=("alerts_email_provider", "smtp")),
        live=True),
    *_fields("sms",
        _f("alerts_sms_provider", "Provider", "Custom works with any provider that accepts a web request.",
           choices=(("africastalking", "Africa's Talking"), ("custom", "Custom (any HTTP API)"))),
        _f("alerts_africastalking_username", "Africa's Talking user name", when=("alerts_sms_provider", "africastalking")),
        _f("alerts_africastalking_api_key", "Africa's Talking API key", scope="server", when=("alerts_sms_provider", "africastalking")),
        _f("alerts_africastalking_sender_id", "Sender name", "Must be registered with the provider. Used by both choices."),
        _f("alerts_africastalking_base_url", "Africa's Talking address", when=("alerts_sms_provider", "africastalking")),
        _f("alerts_sms_custom_url", "Custom: address", "https:// address that accepts a POST", when=("alerts_sms_provider", "custom")),
        _f("alerts_sms_custom_token", "Custom: Authorization header", "Sent as is, for example: Bearer abc123", scope="server",
           when=("alerts_sms_provider", "custom")),
        _f("alerts_sms_custom_body", "Custom: message (JSON)", "{to}, {message} and {sender} are filled in", when=("alerts_sms_provider", "custom")),
        live=True),
    *_fields("webhook",
        _f("alerts_webhook_secret", "Signing key", "Your system checks the X-Zirp-Signature header with it", scope="server", live=True)),
    *_fields("delivery",
        _f("alerts_lan_addresses", "Devices on this network", "Names or numbers separated by commas; empty: internet only",
           caution="Zirp will send requests to these devices on your own network."),
        _f("alerts_http_timeout_seconds", "Give up on one attempt after (seconds)", low=1, high=60),
        _f("alerts_max_attempts", "Attempts before giving up", low=1, high=50),
        _f("alerts_poll_seconds", "Check for waiting alerts every (seconds)", low=1, high=300),
        _f("alerts_photo_link_hours", "Photo link works for (hours)", low=1, high=720),
        live=True),
    *_fields("ai",
        _f("ai_enabled", "Use AI second opinions"),
        _f("gemini_api_key", "Gemini API key", scope="server"),
        _f("ai_model", "Model"),
        _f("gemini_base_url", "Gemini address"),
        _f("ai_data_treatment_accepted", "Allow real photos to be sent",
           "The provider may use pictures sent on a free plan to improve its products.",
           caution="Photos of plates will leave this site and go to the AI provider."),
        _f("ai_send_vehicle_image", "Send the whole car, not only the plate",
           caution="Whole-vehicle photos will leave this site and go to the AI provider."),
        _f("ai_vehicle_image_max_px", "Largest picture sent (pixels)", low=128, high=2048),
        _f("ai_low_confidence_below", "Ask when a read is below", low=0, high=1),
        _f("ai_daily_request_cap", "Most questions a day", low=0, high=100000),
        _f("ai_min_interval_seconds", "Shortest time between questions, per camera (seconds)", **_S),
        _f("ai_timeout_seconds", "Give up after (seconds)", low=1, high=60),
        _f("ai_max_concurrency", "Questions at the same time", low=1, high=16),
        live=True),
    *_fields("printer",
        _f("printer_escpos_host", "Printer address", "Empty: not used"),
        _f("printer_escpos_port", "Port", low=1, high=65535),
        _f("printer_width_dots", "Print width (dots)", "384 for 58 mm paper, 576 for 80 mm", low=200, high=1200),
        _f("printer_qr_mode", "QR code", choices=(("auto", "Automatic"), ("native", "Printer draws it"), ("raster", "Sent as a picture"))),
        live=True),
    *_fields("payments",
        _f("payments_reconcile_seconds", "Check unfinished payments every (seconds)", low=5, high=3600),
        _f("payments_intent_expiry_minutes", "A payment request expires after (minutes)", low=1, high=1440),
        _f("payments_http_timeout_seconds", "Give up on the provider after (seconds)", low=1, high=60),
        _f("mobile_money_webhook_secret", "Practice-payment callback key", scope="server"),
        ),
    *_fields("public",
        _f("public_ingress_hosts", "Public host names",
           "Names a tunnel forwards here, separated by commas. They reach the payment pages only.", live=True),
        _f("admin_networks", "Networks for staff screens", "For example 192.168.1.0/24. Empty: this site's private network"),
        _f("kiosk_tls_port", "Secure port for Android kiosks", "0 switches it off", low=0, high=65535),
        _f("kiosk_tls_host", "Secure port listens on"),
        _f("kiosk_tls_cert", "Certificate file", "Empty: Zirp makes its own"),
        _f("kiosk_tls_key", "Certificate key file"),
        scope="server"),
    *_fields("plates",
        _f("alpr_mode", "Who reads the plates", "Cameras without their own setting use this",
           choices=(("HYBRID", "Camera and Zirp together"), ("FASTALPR_ONLY", "Zirp only"), ("NATIVE_ONLY", "Camera only"),
                    ("NATIVE_WITH_LOCAL_VERIFY", "Camera, checked by Zirp"))),
        _f("alpr_detector_confidence", "Find a plate from confidence", low=0.05, high=1),
        _f("alpr_min_ocr_confidence", "Accept characters from confidence", low=0.05, high=1),
        _f("alpr_min_ocr_confidence_shaped", "Same, when the text looks like a plate", low=0.05, high=1),
        _f("recognition_high_confidence", "High confidence from", low=0.05, high=1),
        _f("recognition_medium_confidence", "Medium confidence from", low=0.05, high=1),
        _f("alpr_csf", "Reader contrast factor", low=0.05, high=2),
        _f("alpr_crop_padding_ratio", "Margin given to the reader", low=0, high=1),
        _f("alpr_ocr_target_width", "Plate width given to the reader (pixels)", low=24, high=1024),
        _f("virtual_loop_detect_seconds", "Look for a car at the trigger line every (seconds)", low=0.1, high=5),
        _f("virtual_loop_max_plate_fraction", "Ignore a plate wider than this part of the picture", low=0.05, high=1),
        _f("alpr_timeout_seconds", "Give up on one picture after (seconds)", low=1, high=60),
        _f("alpr_save_debug_frames", "Keep pictures for debugging", "Fills the disk; switch off afterwards"),
        ),
    *_fields("capture",
        _f("capture_repeat_gap_seconds", "Same plate again within this time is the same car (seconds)",
           "Counted from when it was last seen. 0 stores every read.", live=True, low=0, high=300),
        _f("native_repeat_window_seconds", "Camera repeats belong to one visit for (seconds)", low=1, high=120),
        _f("entry_dedupe_seconds", "Look-alike entries within (seconds)", low=0.5, high=60),
        _f("entry_dedupe_similarity", "Look-alike from similarity", low=0.5, high=1),
        _f("capture_event_wait_seconds", "Wait for the camera's own picture (seconds)", low=0.1, high=10),
        _f("recognition_consensus_window_seconds", "Compare reads within (seconds)", low=0.2, high=30),
        _f("recognition_absence_reset_seconds", "The lane is empty after (seconds)", low=0.1, high=30),
        _f("recognition_departure_check_seconds", "Check that a car left every (seconds)", low=0.2, high=30),
        _f("local_alpr_cooldown_seconds", "Pause between Zirp's own reads (seconds)", low=0, high=30),
        _f("live_plate_fresh_seconds", "Show a plate as current for (seconds)", low=1, high=60),
        _f("outbox_max_action_age_seconds", "An older read never opens a barrier (seconds)", low=1, high=120),
        _f("record_retention_days", "Keep plate reads and their photos for (days)", low=30, high=3650,
           caution="Older ones are deleted for good. Visits and payments stay."),
        _f("media_retention_days", "Keep loose photos for (days)", "Photos that belong to no plate read", low=1, high=3650,
           caution="Loose photos older than this are deleted for good."),
        ),
    *_fields("video",
        _f("detect_fps", "Pictures searched a second", low=1, high=30),
        _f("recognition_sample_fps", "Pictures given to recognition a second", low=1, high=30),
        _f("recognition_detect_width", "Picture width for recognition", choices=((960, "960"), (1280, "1280"), (1600, "1600"), (1920, "1920"))),
        _f("live_mjpeg_fps", "Live view pictures a second", low=1, high=30),
        _f("ffmpeg_profile", "Stream profile"),
        _f("rtsp_transport", "Stream transport", choices=(("TCP", "TCP"), ("UDP", "UDP"), ("AUTO", "Automatic"))),
        _f("mediamtx_browser_base_url", "Live video address for browsers", "Empty: worked out automatically"),
        _f("stale_stream_seconds", "A picture is old after (seconds)", low=0.5, high=60),
        _f("stream_read_timeout_seconds", "Give up on a silent stream after (seconds)", low=0.5, high=60),
        _f("snapshot_cache_seconds", "Reuse a still for (seconds)", low=0, high=10),
        _f("recognition_stale_frame_ms", "Drop pictures older than (ms)", low=100, high=30000),
        _f("recognition_frame_age_alarm_ms", "Warn when pictures are older than (ms)", low=50, high=30000),
        ),
    *_fields("pipeline",
        _f("media_gateway_enabled", "Shared video gateway (MediaMTX)"),
        _f("media_gateway_camera_ids", "Only these cameras use the gateway", "Camera numbers separated by commas; empty is all"),
        _f("live_view_provider", "Live view", choices=(("MEDIAMTX", "Video gateway"), ("DIRECT_LEGACY", "Straight from the camera"))),
        _f("webrtc_live_enabled", "Low-delay live view (WebRTC)"),
        _f("native_alpr_enabled", "Use plates read by the cameras"),
        _f("fastalpr_new_pipeline_enabled", "Zirp reads plates from live video"),
        scope="flags", caution="This changes how live video and plate reading run on every lane."),
    *_fields("cameras",
        _f("default_camera_password", "Password tried for new cameras", scope="server"),
        _f("default_hvx_sdk_port", "Camera SDK port", low=1, high=65535),
        _f("hvx_host_url", "Camera SDK service address"),
        _f("request_timeout_seconds", "Wait for a camera answer (seconds)", low=0.5, high=60),
        _f("hvx_connect_http_timeout_seconds", "Wait for a camera to connect (seconds)", low=1, high=120),
        _f("camera_tcp_probe_seconds", "Wait when looking for a camera (seconds)", low=0.2, high=30),
        _f("rtsp_probe_timeout_seconds", "Wait when testing a stream (seconds)", low=1, high=60),
        _f("camera_event_poll_seconds", "Collect camera events every (seconds)", low=0.05, high=5),
        _f("parking_event_poll_seconds", "Collect parking events every (seconds)", low=0.05, high=5),
        ),
    *_fields("gates",
        _f("gate_physical_control_enabled", "Zirp may move the barriers",
           "Off: everything is recorded, no barrier moves.",
           caution="This decides whether real barriers move."),
        _f("gpio_index", "Barrier output number", low=0, high=15, caution="A wrong output can move another device."),
        _f("gpio_pulse_ms", "Barrier pulse (ms)", low=50, high=5000, caution="This changes the signal sent to the barrier."),
        _f("board_tcp_port", "Barrier board port", low=1, high=65535),
        _f("board_tcp_frame", "Barrier board command", caution="This changes the command sent to the barrier."),
        _f("board_tcp_timeout_seconds", "Wait for the barrier board (seconds)", low=0.2, high=30),
        _f("loop_board_enabled", "Listen to ground-loop boards"),
        _f("loop_board_bind", "Loop boards: listen on"),
        _f("loop_board_port", "Loop boards: port", low=1, high=65535),
        _f("coil_gpio_index", "Loop input number", low=0, high=15),
        _f("coil_active_value", "Loop input when a car is there", low=0, high=1),
        _f("coil_poll_indexes", "Loop inputs to watch", "Numbers separated by commas"),
        _f("led_udp_port", "Display board port", low=1, high=65535),
        _f("led_udp_local_port", "Display board: local port", low=1, high=65535),
        _f("manual_open_capture_window_seconds", "Link a hand opening to a car within (seconds)", **_S),
        _f("manual_open_uncommanded_window_seconds", "A barrier moving on its own: allow (seconds)", **_S),
        ),
    *_fields("system",
        _f("log_level", "Log detail", choices=tuple((v, v.title()) for v in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")), scope="server"),
        _f("log_max_bytes", "Log file size (bytes)", scope="server", low=100000, high=500000000),
        _f("log_backup_count", "Old log files kept", scope="server", low=1, high=100),
        _f("pipeline_watchdog_seconds", "Check cameras and services every (seconds)", "0 switches it off", low=0, high=3600),
        _f("watchdog_frame_stale_seconds", "Restart a camera without pictures after (seconds)", low=2, high=600),
        _f("recognition_worker_stall_seconds", "Recognition is stuck after (seconds)", low=1, high=120),
        _f("recognition_max_concurrency", "Pictures read at the same time", low=1, high=32),
        _f("recognition_model_threads", "Processor threads for recognition", "0 is automatic", low=0, high=64),
        ),
    *_fields("database",
        _f("db_pool_size", "Connections kept open", low=1, high=100),
        _f("db_max_overflow", "Extra connections when busy", low=0, high=200),
        _f("db_pool_timeout_seconds", "Wait for a free connection (seconds)", low=0.5, high=120),
        _f("db_connect_timeout_seconds", "Wait to connect (seconds)", low=1, high=120),
        _f("db_statement_timeout_ms", "Longest query (ms)", "0 is no limit", low=0, high=600000),
        _f("db_idle_in_transaction_timeout_ms", "Longest idle transaction (ms)", "0 is no limit", low=0, high=3600000),
        _f("db_keepalives_idle_seconds", "Check a quiet link after (seconds)", low=1, high=600),
        _f("db_keepalives_interval_seconds", "Then every (seconds)", low=1, high=600),
        _f("db_keepalives_count", "Lost checks before reconnecting", low=1, high=20),
        _f("db_sslmode", "Encryption", choices=(("", "Default"), ("disable", "Off"), ("prefer", "Prefer"), ("require", "Required"),
                                               ("verify-ca", "Verify authority"), ("verify-full", "Verify fully"))),
        scope="server"),
)}

_SITE, _MONEY, _PARKING = "Settings → Site", "Settings → Integrations → Mobile money", "Settings → Parking rules"
_RECOGNITION, _TICKETS = "Settings → Recognition", "Settings → Tickets"
ELSEWHERE: dict[str, str] = {
    **dict.fromkeys(("site_name", "site_timezone", "site_language", "site_locale", "fee_currency", "plate_validation",
                     "plate_normalization", "public_base_url", "alpr_country"), _SITE),
    **dict.fromkeys(("payments_mobile_provider", "clickpesa_client_id", "clickpesa_api_key", "clickpesa_checksum_key",
                     "clickpesa_base_url", "clickpesa_live_enabled", "clickpesa_bank_enabled",
                     "payments_live_provider_confirmed"), _MONEY),
    **dict.fromkeys(("printer_adapter", "printer_name"), _PARKING),
    "fee_car_type": "Settings → Tariffs",
    "ticket_language": _TICKETS,
    **dict.fromkeys(("capture_trigger", "public_receipt_photo", "read_budget_enabled", "read_budget_confident",
                     "read_budget_quiet_seconds", "read_budget_max_seconds", "camera_region_search",
                     "virtual_loop_motion_gate"), _RECOGNITION),
}

_WIZARD, _SAFETY = "Chosen in the setup wizard", "Safety rule, always on"
LOCKED: dict[str, str] = {
    **dict.fromkeys(("node_id", "node_role", "database_url", "shared_media_dir", "recognition_gate_id",
                     "recognition_all_gates_enabled", "deployment_profile", "api_host", "api_port", "secrets_backend"), _WIZARD),
    **dict.fromkeys(("bootstrap_username", "bootstrap_password"), "Used once, for the first sign-in"),
    **dict.fromkeys(("app_name", "app_version"), "Part of the program"),
    **dict.fromkeys(("hvx_vendor_dir", "redis_url"), "Set by the installer"),
    **dict.fromkeys(("ai_provider", "alpr_engine"), "Only one is included with Zirp"),
    "payments_live_provider_confirmation_required": _SAFETY,
    "allow_public_simulated_payments": "Development only: would let anyone mark a visit as paid",
}

RETIRED: frozenset[str] = frozenset({
    "live_idle_seconds", "live_sdk_interval_seconds", "alpr_cpu_threads", "gate_command_timeout_seconds",
    "virtual_loop_enabled", "alpr_capture_far_fallback_seconds", "alpr_detect_roi",
    # Each camera has its own smallest plate, in its calibration.
    "alpr_min_capture_plate_width_px", "recognition_pipeline",
})

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_URLS = {"alerts_africastalking_base_url", "alerts_sms_custom_url", "gemini_base_url", "hvx_host_url", "mediamtx_browser_base_url"}
# A saved key is sent to its address, so a new address needs the key typed again:
# otherwise anybody who may change settings could have the key sent to themselves.
_KEY_OF_ADDRESS = {
    "alerts_smtp_host": "alerts_smtp_password",
    "alerts_sms_custom_url": "alerts_sms_custom_token",
    "alerts_africastalking_base_url": "alerts_africastalking_api_key",
    "gemini_base_url": "gemini_api_key",
}
_GUARDED = ("alerts_sms_custom_url", "alerts_africastalking_base_url", "gemini_base_url")
_lock = threading.Lock()
_install: dict[str, Any] = {}      # zirp.env / built-in value of every setting this process replaced


# ------------------------------------------------------------- one setting --
def kind_of(name: str) -> str:
    annotation = type(settings).model_fields[name].annotation
    options = [a for a in typing.get_args(annotation) if a is not type(None)] or [annotation]
    for kind in (bool, int, float):
        if options[0] is kind:
            return {bool: "bool", int: "int", float: "float"}[kind]
    return "text"


def is_secret(name: str) -> bool:
    from app.env_tool import is_secret as looks_secret

    return name in FIELDS and FIELDS[name].scope == "server" and (looks_secret(name) or name == "alerts_sms_custom_token") \
        and name != "kiosk_tls_key"        # a file path


# Tuning that costs nothing if it is wrong for a while. Everything else asks for the password.
_TUNING = {"plates", "capture", "video", "printer", "system"}


def needs_password(name: str) -> bool:
    """Whether changing this setting needs the password again (app/services/step_up.py)."""
    field = FIELDS.get(name)
    return field is None or is_secret(name) or bool(field.caution) or field.group not in _TUNING


def clean(name: str, value: Any) -> Any:
    """The value in its own type, or ValueError with words for the screen."""
    field = FIELDS[name]
    kind = kind_of(name)
    if kind == "bool":
        if isinstance(value, bool):
            return value
        word = str(value).strip().lower()
        if word in {"1", "true", "yes", "on"}:
            return True
        if word in {"0", "false", "no", "off"}:
            return False
        raise ValueError(f"{field.label}: choose on or off")
    if kind in {"int", "float"}:
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{field.label}: enter a number") from None
        if number != number or number in (float("inf"), float("-inf")) or (kind == "int" and number != int(number)):
            raise ValueError(f"{field.label}: enter a {'whole ' if kind == 'int' else ''}number")
        if (field.low is not None and number < field.low) or (field.high is not None and number > field.high):
            raise ValueError(f"{field.label}: must be between {field.low:g} and {field.high:g}")
        value = int(number) if kind == "int" else number
    else:
        value = str(value if value is not None else "").strip()
        if _CONTROL.search(value):
            raise ValueError(f"{field.label}: must be a single line of text")
        if len(value) > 2000:
            raise ValueError(f"{field.label}: too long")
        if name in _URLS and value and not re.match(r"^https?://[^\s/]+", value):
            raise ValueError(f"{field.label}: must start with http:// or https://")
    if name == "alerts_smtp_from" and value and not re.search(r"[^@\s<]+@[^@\s>]+\.[^@\s>]+", value):
        raise ValueError("From address: write a full e-mail address, for example parking@yourdomain.com")
    if name in {"alerts_email_provider", "alerts_smtp_security"} and value == "":
        return value                   # not chosen yet
    if field.choices and value not in [choice for choice, _ in field.choices]:
        raise ValueError(f"{field.label}: choose one of {', '.join(label for _, label in field.choices)}")
    if name == "alerts_sms_custom_body" and value:
        from app.services.alerts import custom_sms_body

        custom_sms_body(value, "+255700000000", "test", "Zirp")
    if name == "admin_networks":
        from app.services.public_ingress import parse_networks

        parse_networks(value)
    if value != "":
        from app.env_tool import validate

        value = validate(name, value if kind != "text" else str(value))
    return value


def _together(values: dict[str, Any]) -> None:
    """Rules between settings, checked on what would be in force after saving."""
    port, security = values["alerts_smtp_port"], values["alerts_smtp_security"]
    if values["alerts_email_provider"] == "smtp" and values["alerts_smtp_host"]:
        if port == 465 and security != "ssl":
            raise ValueError("Port 465 is for SSL. Choose SSL as the security, or port 587 with STARTTLS.")
        if port == 587 and security == "ssl":
            raise ValueError("Port 587 is for STARTTLS. Choose STARTTLS as the security, or port 465 with SSL.")
    if float(values["recognition_medium_confidence"]) > float(values["recognition_high_confidence"]):
        raise ValueError("Medium confidence can't be higher than high confidence.")
    if values["alerts_sms_provider"] == "custom" and str(values["alerts_sms_custom_url"] or "").startswith("http://"):
        if values["alerts_sms_custom_token"]:
            raise ValueError("The custom SMS address must start with https:// when a key is sent with it.")


def _addresses(wanted: dict[str, Any], changes: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> None:
    from app.services import outbound

    for name, key in _KEY_OF_ADDRESS.items():
        value = wanted.get(name)
        if not value or value == default_of(name) or outbound.same_host(value, before[name]):
            continue
        if before[key] and after[key] and not str(changes.get(key) or "").strip():
            raise ValueError(f"{FIELDS[name].label}: type the {FIELDS[key].label} again too. It would be sent to the new address.")
    for host in str(wanted.get("alerts_lan_addresses") or "").replace(";", ",").split(","):
        if host.strip() and not re.fullmatch(r"[A-Za-z0-9._:\[\]-]+", host.strip()):
            raise ValueError("Devices on this network: write only names or numbers, separated by commas.")
    if wanted.get("gemini_base_url") and not wanted["gemini_base_url"].startswith("https://"):
        raise ValueError("Gemini address: must start with https:// because the key is sent with every question.")
    for name in _GUARDED:
        if wanted.get(name):
            try:
                with outbound.lan_also(after["alerts_lan_addresses"]):
                    outbound.check_when_saving(wanted[name])
            except outbound.OutboundRefused as exc:
                raise ValueError(f"{FIELDS[name].label}: {exc}") from exc


def _video_rules(switches: dict[str, Any]) -> None:
    """On an installed server the video service refuses to start without these."""
    from app.services.flags import validate_media_configuration

    if not validate_media_configuration(switches)["valid"]:
        raise ValueError("An installed Zirp needs the shared video gateway, and the live view through it. "
                         "Without them the video service does not start.")


# ---------------------------------------------------------------- reading --
def stored(db) -> dict[str, Any]:
    from app.models import SiteSetting

    row = db.get(SiteSetting, KEY)
    found = row.value if row is not None and isinstance(row.value, dict) else {}
    return {name: value for name, value in found.items() if name in FIELDS and FIELDS[name].scope == "site"}


def _flags_stored(db) -> set[str]:
    from app.models import SiteSetting

    row = db.get(SiteSetting, "migration")
    return set(row.value) if row is not None and isinstance(row.value, dict) else set()


def install_value(name: str) -> Any:
    return _install.get(name, getattr(settings, name))


def in_force(db) -> dict[str, Any]:
    """Every editable setting with the value that is saved (or the install default)."""
    from app.services.flags import flags

    saved, switches = stored(db), flags(db)
    result = {}
    for name, field in FIELDS.items():
        value = switches[name] if field.scope == "flags" else saved.get(name, install_value(name))
        if isinstance(value, list):
            value = ",".join(str(item) for item in value)
        result[name] = value
    if not result["alerts_email_provider"]:        # nobody chose yet: show what is really used
        from app.services.email_sender import provider

        result["alerts_email_provider"] = provider(result)
    if not result["alerts_smtp_security"]:
        from app.services.email_sender import security

        result["alerts_smtp_security"] = security(result)
    return result


def default_of(name: str) -> Any:
    """The built-in value. ("" for the e-mail choice: a mail server if one is set, else Resend.)"""
    return type(settings).model_fields[name].get_default(call_default_factory=True)


def view(db) -> dict[str, Any]:
    from app.services.integration_secrets import fingerprint

    values, saved, switched = in_force(db), stored(db), _flags_stored(db)
    rows = []
    for name, field in FIELDS.items():
        secret = is_secret(name)
        value, default = values[name], default_of(name)
        if field.hidden:
            continue
        if name == "alerts_email_provider":
            default = value if name not in saved else "resend"
        elif name == "alerts_smtp_security":
            default = value if name not in saved else "starttls"
        source = "screen" if name in saved or (field.scope == "flags" and name in switched) else (
            "default" if value == default else "secret store" if secret else "server file")
        rows.append({
            "name": name, "group": field.group, "label": field.label, "help": field.help,
            "more": HELP[name], "when": list(field.when), "kind": kind_of(name),
            "choices": [{"value": v, "label": label} for v, label in field.choices],
            "low": field.low, "high": field.high, "secret": secret, "set": bool(value) if secret else None,
            "fingerprint": fingerprint(value) if secret else None,
            "value": None if secret else value, "default": None if secret else default,
            "changed": value != default, "source": source, "scope": field.scope,
            "restart": not field.live and field.scope != "flags", "caution": field.caution,
            "waiting": not field.live and field.scope != "flags" and value != getattr(settings, name),
            "overridden": field.scope == "server" and _env_key(name) in os.environ,
        })
    return {
        "groups": [vars(group) for group in GROUPS], "fields": rows,
        "elsewhere": [{"name": name, "home": home} for name, home in sorted(ELSEWHERE.items())],
        "locked": [{"name": name, "reason": reason} for name, reason in sorted(LOCKED.items())],
        "ignored_at_start": bool(os.environ.get(IGNORE_ENV)),
    }


def _env_key(name: str) -> str:
    from app.env_tool import env_key

    return env_key(name)


# ---------------------------------------------------------------- writing --
def save(db, changes: dict[str, Any], *, confirmed: bool = False, env_path=None) -> list[str]:
    """Validate everything first, then store. ``None`` goes back to the default.

    An empty secret means "keep the stored one"; ``None`` removes it. Returns
    the names that changed.
    """
    from app.models import SiteSetting

    unknown = [name for name in changes if name not in FIELDS]
    if unknown:
        where = ELSEWHERE.get(unknown[0]) or LOCKED.get(unknown[0]) or "not a setting"
        raise ValueError(f"{unknown[0]} can't be changed here ({where}).")
    before = in_force(db)
    wanted: dict[str, Any] = {}
    for name, value in changes.items():
        if value is None:
            if FIELDS[name].scope == "flags" and name not in _flags_stored(db):
                continue
            wanted[name] = None
        elif is_secret(name) and str(value).strip() == "":
            continue
        else:
            value = clean(name, value)
            if value != before[name]:
                wanted[name] = value
    if wanted.get("alerts_smtp_port") is not None:
        # The security shown may only follow from the old port; keep what the person saw.
        wanted.setdefault("alerts_smtp_security", before["alerts_smtp_security"])
    after = {**before, **{n: (default_of(n) if v is None else v) for n, v in wanted.items()}}
    if not wanted:
        return []
    _together(after)
    _addresses(wanted, changes, before, after)
    if any(FIELDS[n].scope == "flags" for n in wanted):
        _video_rules(after)
    if wanted.get("alerts_smtp_security") == "none":
        cautions = ["Security: without encryption anybody on the way can read the mail password. "
                    "Only for a mail server on your own network."]
    else:
        cautions = []
    cautions += [f"{FIELDS[n].label}: {FIELDS[n].caution}" for n in wanted if FIELDS[n].caution and after[n] != before[n]
                and not (n == "alerts_smtp_verify_certificate" and after[n])]
    if cautions and not confirmed:
        raise NeedsConfirmation(cautions)

    site = {n: v for n, v in wanted.items() if FIELDS[n].scope == "site"}
    server = {n: v for n, v in wanted.items() if FIELDS[n].scope == "server"}
    switches = {n: after[n] for n in wanted if FIELDS[n].scope == "flags"}
    if server:
        # The file first: when it can't be written nothing else has changed.
        from app.env_tool import env_file_path, write_env

        write_env(env_file_path(env_path), {
            _env_key(n): None if v is None else ("1" if v is True else "0" if v is False else str(v)) for n, v in server.items()})
    if site:
        row = db.get(SiteSetting, KEY)
        body = {**(row.value if row is not None and isinstance(row.value, dict) else {}), **site}
        body = {n: v for n, v in body.items() if v is not None}
        if row is None:
            db.add(SiteSetting(key=KEY, value=body))
        else:
            row.value = body
        db.commit()
    if switches:
        from app.services.flags import save_flags

        save_flags(db, switches)
    for name, value in server.items():
        if FIELDS[name].live:
            setattr(settings, name, default_of(name) if value is None else value)
        else:
            # Shown as saved, used after the restart.
            _install[name] = default_of(name) if value is None else value
    apply(db)
    return sorted(wanted)


class NeedsConfirmation(Exception):
    def __init__(self, cautions: list[str]):
        super().__init__("; ".join(cautions))
        self.cautions = cautions


def apply(db, *, starting: bool = False) -> list[str]:
    """Put the saved values into this process.

    At the start every value; later only those that are safe to change while
    running. Never raises: a bad row must not stop a lane.
    """
    if os.environ.get(IGNORE_ENV):
        return []
    try:
        saved = stored(db)
    except Exception:
        log.warning("saved settings could not be read; using the install values", exc_info=True)
        return []
    changed = []
    with _lock:
        for name, field in FIELDS.items():
            if field.scope != "site" or not (starting or field.live):
                continue
            if name not in saved and name not in _install:
                continue
            _install.setdefault(name, getattr(settings, name))
            value = _install[name]
            if name in saved:
                try:
                    value = clean(name, saved[name])
                except ValueError as exc:
                    log.warning("saved setting ignored: %s", exc)
            if getattr(settings, name) != value:
                setattr(settings, name, value)
                changed.append(name)
    if "ai_daily_request_cap" in changed:
        from app.services import ai_review          # counts against a cap it read when it was imported

        ai_review._budget.cap = int(settings.ai_daily_request_cap or 0)
    return changed


def load_at_start(service: str) -> None:
    """Called once by each service, before it starts its cameras and loops."""
    from app.db import SessionLocal
    from app.services import integration_secrets

    integration_secrets.start(service, move=service == "site-service")
    try:
        with SessionLocal() as db:
            changed = apply(db, starting=True)
            from app.services.developer import apply_log_level

            apply_log_level(db)
        if changed:
            log.info("%s: settings from the screen: %s", service, ", ".join(changed))
    except Exception:
        log.warning("%s: saved settings not loaded; using the install values", service, exc_info=True)
