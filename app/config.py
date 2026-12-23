from __future__ import annotations

from pathlib import Path
import os
import platform
import socket
import uuid
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.branding import PRODUCT_NAME


def default_data_dir() -> Path:
    if platform.system() == "Windows":
        base = Path(os.getenv("PROGRAMDATA", Path.home()))
        return base / "SmartParkEdge"
    return Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "smartpark-edge"


def install_directory() -> Path:
    return Path(os.environ.get("SMARTPARK_HOME") or Path(__file__).resolve().parents[1]).resolve()


# Stand-in path when zirp.env exists but this account may not read it.
UNREADABLE_ENV_FILE_NAME = "zirp.env.not-readable-by-this-account"


def env_file_location() -> Path:
    r"""Where the site's settings file lives.

    Per-machine installs keep one settings file outside the versioned program
    folder so upgrades and rollbacks never lose it:
    ``%ProgramData%\SmartParkEdge\config\zirp.env``. ``SMARTPARK_ENV_FILE``
    overrides; older installs keep ``<install>\.env``.
    """
    explicit = os.environ.get("SMARTPARK_ENV_FILE")
    if explicit:
        return Path(explicit).expanduser().resolve()
    machine = default_data_dir() / "config" / "zirp.env"
    readable = _readable_file(machine)
    if readable:
        return machine
    if readable is None:
        # It exists but this Windows account may not read it: on a Site Server
        # or an Edge Node zirpctl restricts config\ to SYSTEM and Administrators
        # because zirp.env can hold payment keys. The desktop needs none of it
        # (it talks to the Site Service), so it starts without the file rather
        # than falling back to a stale <install>\.env or failing at import.
        return default_data_dir() / UNREADABLE_ENV_FILE_NAME
    return install_directory() / ".env"


def _readable_file(path: Path) -> bool | None:
    """True: a readable file. False: no such file. None: there, but access is denied."""
    try:
        with open(path, "rb"):
            return True
    except FileNotFoundError:
        return False
    except PermissionError:
        return None
    except OSError:
        # NotADirectoryError, a folder of that name, a share that is down:
        # treat as absent, as is_file() did.
        return False


def default_node_id() -> str:
    """Return a stable per-computer identity for shared-site ownership.

    A cloned Windows installation can retain the same hostname on two lane
    PCs. Persisting the gate assignment under hostname alone then makes the
    two PCs overwrite each other's scope, which releases and reconnects live
    camera sessions every few seconds. The explicit SMARTPARK_NODE_ID setting
    remains the supported override for administrators.
    """
    hostname = socket.gethostname().strip() or "smartpark-node"
    machine_id = ""
    if platform.system() == "Windows":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                machine_id = str(winreg.QueryValueEx(key, "MachineGuid")[0] or "")
        except Exception:
            machine_id = ""
    else:
        try:
            machine_id = Path("/etc/machine-id").read_text(encoding="utf-8").strip()
        except Exception:
            machine_id = ""
    if not machine_id:
        machine_id = str(uuid.getnode())
    import hashlib

    suffix = hashlib.sha256(f"{hostname}:{machine_id}".encode("utf-8")).hexdigest()[:12]
    return f"{hostname}-{suffix}"


_made_dirs: set[str] = set()


def _ensure_dir(path: Path) -> None:
    """Create a folder once per process. These properties are read on every
    media write; a filesystem call each time showed up as event-loop stalls."""
    key = str(path)
    if key in _made_dirs:
        return
    path.mkdir(parents=True, exist_ok=True)
    _made_dirs.add(key)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SMARTPARK_", env_file=env_file_location(), extra="ignore")

    app_name: str = PRODUCT_NAME
    app_version: str = "0.3.0"
    site_name: str = "Parking Site"
    # Language printed on the entry ticket: "en", "sw", or "both" (labels side
    # by side, e.g. "ENTRY / KUINGIA", and each instruction in both languages).
    ticket_language: Literal["en", "sw", "both"] = "both"
    api_host: str = "127.0.0.1"
    api_port: int = 8760
    # Optional TLS listener for Android kiosks (0 = off). Blank cert/key: a self-signed
    # pair is created under <data dir>/kiosk-tls; kiosks are enrolled with its pin.
    kiosk_tls_port: int = 0
    kiosk_tls_host: str = "0.0.0.0"
    kiosk_tls_cert: str = ""
    kiosk_tls_key: str = ""
    database_url: str | None = None
    node_id: str = default_node_id()
    node_role: Literal["SERVER", "CLIENT"] = "SERVER"
    shared_media_dir: Path | None = None
    # The Site Server serves long-lived live streams plus short camera/plate
    # polls. Keep enough checked-out connections for those request bursts, but
    # still rely on bounded sessions and the route-level module cache.
    db_pool_size: int = 10
    db_max_overflow: int = 20
    # PostgreSQL link to the Site Server: fail fast so a dead or slow link
    # cannot hang a lane (Phase 5). 0 disables a server-side timeout.
    db_pool_timeout_seconds: float = 5.0
    db_connect_timeout_seconds: int = 5
    db_statement_timeout_ms: int = 15000
    db_idle_in_transaction_timeout_ms: int = 60000
    db_keepalives_idle_seconds: int = 10
    db_keepalives_interval_seconds: int = 5
    db_keepalives_count: int = 3
    # "", disable, prefer, require, verify-ca, verify-full ("" = psycopg default)
    db_sslmode: str = ""
    # Where camera credentials live: auto (= dpapi on Windows, db elsewhere),
    # dpapi, file, memory, or db (legacy raw column).
    secrets_backend: str = "auto"
    hvx_host_url: str = "http://127.0.0.1:8765"
    # Default for cameras without a per-camera mode. Generic RTSP cameras are
    # always software-only (they have no native reader); QY/HVX cameras use
    # their native plate read verified by FastALPR.
    alpr_mode: str = "HYBRID"
    alpr_engine: str = "fastalpr"
    live_idle_seconds: float = 20.0
    # Polling only reads the SDK host's latest frame; it is not a frame queue.
    # Keep it close to the default display cadence without busy-spinning.
    live_sdk_interval_seconds: float = 0.06
    snapshot_cache_seconds: float = 0.05
    stale_stream_seconds: float = 2.5
    stream_read_timeout_seconds: float = 3.0
    # Bounded AI admission cadence. Decoders preserve source cadence; these
    # values are the one sampling clock used before inference.
    detect_fps: float = 8.0
    recognition_sample_fps: float = 8.0
    # Latest-frame OCR latency budget. The frame mailbox remains bounded; this
    # only prevents a valid read from being rejected while inference finishes
    # on a busy Windows CPU.
    recognition_stale_frame_ms: float = 2000.0
    # Alarm when the p95 age of frames entering recognition exceeds this.
    recognition_frame_age_alarm_ms: float = 300.0
    # Site default width for the recognition DETECT decode (960/1280/1600/1920);
    # cameras can override it in their framing. Display streams are separate.
    recognition_detect_width: int = 960
    # After a plate is confirmed, OCR stops. A detector-only check at this
    # interval notices the vehicle leaving without reading the plate again.
    recognition_departure_check_seconds: float = 1.0
    ffmpeg_profile: str = "LOW_LATENCY_LAN"
    rtsp_transport: str = "TCP"
    camera_event_poll_seconds: float = 0.25
    parking_event_poll_seconds: float = 0.1
    # A queued recognition event older than this may still be stored as
    # evidence, but it must not drive an automatic barrier decision: the car
    # it describes has very likely left the lane already.
    outbox_max_action_age_seconds: float = 20.0
    # Pipeline watchdog (fresh frames, database, HVX host). 0 disables it.
    pipeline_watchdog_seconds: float = 30.0
    watchdog_frame_stale_seconds: float = 10.0
    # Public receipt page entry photo: off (default) | blurred | full.
    # Signed-in operators always see the original. See app/services/receipt_privacy.py.
    public_receipt_photo: str = "off"
    local_alpr_cooldown_seconds: float = 0.5
    recognition_max_concurrency: int = 4
    recognition_model_threads: int = 0
    alpr_cpu_threads: int = 2
    recognition_absence_reset_seconds: float = 0.6
    # Native HVX callbacks can report the same vehicle under several image IDs
    # while it remains over the trigger line. Keep those callbacks in one visit
    # instead of turning each image ID into another persisted capture.
    native_repeat_window_seconds: float = 8.0
    # The same plate read again at the same camera this soon after it was last
    # seen is the same car: no second record. 0 switches this off.
    capture_repeat_gap_seconds: float = 30.0
    recognition_worker_stall_seconds: float = 5.0
    live_plate_fresh_seconds: float = 4.0
    # Direct/MJPEG preview is independent from recognition_sample_fps.
    live_mjpeg_fps: float = 15.0
    # Production: pin this PC to one gate (entry+exit). 0/unset = operator chooses.
    recognition_gate_id: int | None = None
    deployment_profile: str = "DEVELOPMENT"
    recognition_all_gates_enabled: bool = False
    mediamtx_browser_base_url: str = ""
    entry_dedupe_seconds: float = 2.0
    entry_dedupe_similarity: float = 0.85
    coil_gpio_index: int = 1
    coil_active_value: int = 1
    coil_poll_indexes: str = "1,2,3,4,5,6,7"
    media_retention_days: int = 14
    log_level: str = "INFO"
    log_max_bytes: int = 5_000_000
    log_backup_count: int = 8
    gate_command_timeout_seconds: float = 3.0
    # HVX snapshot requests are asynchronous; wait for the matching callback
    # before falling back to a live frame that may belong to another moment.
    capture_event_wait_seconds: float = 1.5
    hvx_vendor_dir: str | None = None
    request_timeout_seconds: float = 4.0
    hvx_connect_http_timeout_seconds: float = 20.0
    camera_tcp_probe_seconds: float = 1.0
    rtsp_probe_timeout_seconds: float = 5.0
    alpr_timeout_seconds: float = 15.0
    # Shared fast cache (a local Redis service installed with Zirp). Empty
    # means "use this process's memory only". PostgreSQL stays the truth.
    redis_url: str = ""
    # Reads per car: one read, and a second only when the first was unread
    # or below ``read_budget_confident``. A car is the stream of camera
    # triggers on one lane until it has been quiet for ``read_budget_quiet_seconds``
    # (or ``read_budget_max_seconds`` have passed).
    read_budget_enabled: bool = True
    read_budget_confident: float = 0.90
    read_budget_quiet_seconds: float = 4.0
    read_budget_max_seconds: float = 20.0
    # Search a camera event picture only inside the camera's own plate
    # region (OcxConfig's recognition area, padded). Off by default: the
    # camera's area usually ends above a close car's plate, and on one site
    # it dropped readable plates. The capture calibration still decides
    # which plates are read. Settings -> Recognition can switch it on.
    camera_region_search: bool = False
    alpr_country: str = ""
    alpr_csf: float = 0.918
    alpr_detector_confidence: float = 0.26
    alpr_crop_padding_ratio: float = 0.18
    alpr_ocr_target_width: int = 320
    # Wait for a useful plate size. The legacy fallback setting is retained
    # for configuration compatibility, but arrival admission never OCRs a far
    # plate merely because a timer elapsed.
    alpr_min_capture_plate_width_px: int = 64
    # Zirp's own vehicle trigger. virtual_loop_enabled: fire at the capture
    # width while the car moves (not only when it stops). capture_trigger:
    #   zirp      Zirp commands the camera snapshot when the virtual loop fires
    #   external  another system triggers the cameras; Zirp only reads (and
    #             measures its own trigger in shadow) - for a site still run by
    #             a legacy system
    #   both      Zirp commands snapshots and also reads external events
    virtual_loop_enabled: bool = True
    capture_trigger: Literal["zirp", "external", "both"] = "zirp"
    virtual_loop_detect_seconds: float = 0.25
    # Run the plate detector only when the live picture moves (or a plate was
    # seen in the last few seconds, or 2 s passed). See app/services/motion_gate.py.
    # Settings -> Recognition switches it.
    virtual_loop_motion_gate: bool = True
    virtual_loop_max_plate_fraction: float = 0.40
    alpr_capture_far_fallback_seconds: float = 0.0
    # Legacy site-wide recognition zone, the same for every camera. Removed:
    # each camera now has its own capture calibration
    # (app/services/capture_calibration.py). Kept as a setting name so old
    # .env files still load; "off" = the detector sees the whole picture.
    alpr_detect_roi: str = "off"
    alpr_min_ocr_confidence: float = 0.40
    alpr_min_ocr_confidence_shaped: float = 0.28
    alpr_save_debug_frames: bool = False
    default_hvx_sdk_port: int = 30000
    bootstrap_username: str = "admin"
    bootstrap_password: str = ""
    mobile_money_webhook_secret: str = ""
    # --- External payment providers (Phase 2 §8) -------------------------
    # Which provider backs the public "pay by phone" flow. simulated keeps the
    # legacy instant path; flutterwave / clickpesa create PENDING intents that
    # only become SUCCEEDED after server-side verification.
    payments_mobile_provider: str = "simulated"
    # Browser-triggered fake payments are for explicit development only. A real
    # deployment must never let a public receipt URL mint SUCCEEDED ledger rows.
    allow_public_simulated_payments: bool = False
    # ClickPesa has no sandbox. A live collection is refused unless BOTH flags
    # below are set explicitly by the operator (LIVE_PROVIDER_CONFIRMATION_REQUIRED).
    payments_live_provider_confirmation_required: bool = True
    payments_live_provider_confirmed: bool = False
    payments_reconcile_seconds: float = 60.0
    payments_intent_expiry_minutes: int = 30
    payments_http_timeout_seconds: float = 8.0
    flutterwave_secret_key: str = ""          # FLWSECK_TEST-... by default
    flutterwave_secret_hash: str = ""         # webhook verif-hash / signature secret
    flutterwave_base_url: str = "https://api.flutterwave.com/v3"
    flutterwave_allow_live_keys: bool = False
    flutterwave_customer_email: str = "payments@smartpark.local"
    flutterwave_default_network: str = ""     # Airtel | Tigo | Halopesa | Vodafone | ""
    clickpesa_client_id: str = ""
    clickpesa_api_key: str = ""
    clickpesa_checksum_key: str = ""
    clickpesa_base_url: str = "https://api.clickpesa.com/third-parties"
    clickpesa_live_enabled: bool = False
    # Comma-separated hostnames that a public tunnel/reverse proxy forwards to
    # this Site Service. Requests arriving on those hosts may only reach the
    # narrow public payment surface (see app/services/public_ingress.py).
    public_ingress_hosts: str = ""
    # Networks that may open the sign-in page and staff screens. Empty: private
    # addresses (LAN) only. This computer always may.
    admin_networks: str = ""
    # Optional cloud AI review (Codex §9). Off by default; never a gate authority.
    ai_enabled: bool = False
    ai_provider: str = "gemini"
    ai_model: str = "gemini-3.5-flash-lite"
    ai_timeout_seconds: float = 4.0
    ai_max_concurrency: int = 2
    ai_daily_request_cap: int = 200
    ai_min_interval_seconds: float = 2.0  # per camera
    ai_low_confidence_below: float = 0.75  # trigger a second opinion under this
    ai_send_vehicle_image: bool = False  # only the plate crop unless explicitly allowed
    ai_vehicle_image_max_px: int = 640
    # Free-tier Gemini may use submitted content to improve Google products.
    # Real (non-simulated) imagery is only sent once a deployment accepts that.
    ai_data_treatment_accepted: bool = False
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    default_camera_password: str = "admin"
    gate_physical_control_enabled: bool = True
    board_tcp_port: int = 5000
    board_tcp_timeout_seconds: float = 1.5
    board_tcp_frame: str = "stx_open"   # "udp7e_open": the site's loop boards (UDP 8000)
    # Ground-loop boards (BoardIn/BoardOut, the camera's controller_ip) push
    # car-come / car-go datagrams to this PC. See app/services/loop_board.py.
    loop_board_enabled: bool = True
    loop_board_bind: str = "0.0.0.0"
    loop_board_port: int = 8000
    led_udp_port: int = 6666
    led_udp_local_port: int = 8881
    gpio_index: int = 0
    gpio_pulse_ms: int = 500
    fee_currency: str = "TZS"
    fee_car_type: str = "Car1"
    printer_adapter: str = "simulated"
    printer_name: str = ""
    printer_escpos_host: str = ""
    printer_escpos_port: int = 9100
    public_base_url: str = ""
    printer_width_dots: int = 384
    printer_qr_mode: str = "auto"
    # Realtime default: MediaMTX is preferred when installed. Registry code
    # automatically falls back to the legacy direct path when the sidecar is
    # unavailable, so fresh installs get WebRTC without losing compatibility.
    media_gateway_enabled: bool = True
    media_gateway_camera_ids: str = ""
    fastalpr_new_pipeline_enabled: bool = True
    webrtc_live_enabled: bool = True
    native_alpr_enabled: bool = True
    live_view_provider: str = "MEDIAMTX"
    recognition_pipeline: str = "FASTALPR_NEW"
    # IANA name. Tariff day/night boundaries and displayed times are site-local.
    # Manual barrier-open alerts. Recipients and thresholds are a site setting
    # ("alerts", edited in the UI); provider credentials stay here (env/.env).
    manual_open_capture_window_seconds: float = 120.0
    manual_open_uncommanded_window_seconds: float = 8.0
    alerts_poll_seconds: float = 5.0
    alerts_max_attempts: int = 8
    alerts_photo_link_hours: int = 24
    alerts_http_timeout_seconds: float = 8.0
    # E-mail: "resend", "smtp", or "" = a mail server if one is set, else Resend.
    alerts_email_provider: str = ""
    alerts_resend_api_key: str = ""
    alerts_email_from_name: str = ""
    alerts_smtp_host: str = ""
    alerts_smtp_port: int = 587
    alerts_smtp_username: str = ""
    alerts_smtp_password: str = ""
    alerts_smtp_from: str = ""
    # "starttls", "ssl" or "none"; "" = by the port and the older switch below.
    alerts_smtp_security: str = ""
    alerts_smtp_starttls: bool = True
    alerts_smtp_verify_certificate: bool = True
    # Text messages: Africa's Talking, or any provider with an HTTP API.
    # {to}, {message} and {sender} are filled into the JSON body.
    alerts_sms_provider: str = "africastalking"
    alerts_sms_custom_url: str = ""
    alerts_sms_custom_token: str = ""         # the whole Authorization header
    alerts_sms_custom_body: str = '{"to": "{to}", "message": "{message}", "from": "{sender}"}'
    alerts_africastalking_username: str = ""
    alerts_africastalking_api_key: str = ""
    alerts_africastalking_sender_id: str = ""
    alerts_africastalking_base_url: str = "https://api.africastalking.com/version1/messaging"
    alerts_webhook_secret: str = ""
    alerts_lan_addresses: str = ""            # LAN hosts alerts may be sent to (app/services/outbound.py)
    site_timezone: str = "Africa/Dar_es_Salaam"
    site_locale: str = "en"
    site_language: str = "en"
    plate_normalization: str = "ALNUM_UPPER"
    plate_validation: str = "NONE"
    recognition_consensus_window_seconds: float = 2.0
    recognition_high_confidence: float = 0.92
    recognition_medium_confidence: float = 0.75

    @field_validator("deployment_profile")
    @classmethod
    def _deployment_profile(cls, value: str) -> str:
        value = value.upper()
        if value not in {"DEVELOPMENT", "PRODUCTION"}:
            raise ValueError("deployment_profile must be DEVELOPMENT or PRODUCTION")
        return value

    @field_validator("mediamtx_browser_base_url")
    @classmethod
    def _browser_base(cls, value: str) -> str:
        from urllib.parse import urlsplit

        if value:
            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError("MediaMTX browser base must be an HTTP(S) URL without credentials, query or fragment")
        return value

    @field_validator("api_port", "default_hvx_sdk_port", "board_tcp_port", "led_udp_port", "printer_escpos_port")
    @classmethod
    def _port_range(cls, value: int) -> int:
        port = int(value)
        if not 1 <= port <= 65535:
            raise ValueError(f"Invalid SMARTPARK port {port}; expected 1-65535")
        return port

    @field_validator("detect_fps", "live_mjpeg_fps")
    @classmethod
    def _video_fps_range(cls, value: float) -> float:
        fps = float(value)
        if not 1.0 <= fps <= 30.0:
            raise ValueError("SmartPark video FPS values must be between 1 and 30")
        return fps

    @field_validator("recognition_sample_fps")
    @classmethod
    def _recognition_sample_fps(cls, value: float) -> float:
        fps = float(value)
        if not 1.0 <= fps <= 10.0:
            raise ValueError("SMARTPARK_RECOGNITION_SAMPLE_FPS must be between 1 and 10")
        return fps

    @field_validator("recognition_stale_frame_ms")
    @classmethod
    def _recognition_stale_frame_ms(cls, value: float) -> float:
        milliseconds = float(value)
        if not 250.0 <= milliseconds <= 10000.0:
            raise ValueError("SMARTPARK_RECOGNITION_STALE_FRAME_MS must be between 250 and 10000")
        return milliseconds

    @field_validator("recognition_max_concurrency", "alpr_cpu_threads")
    @classmethod
    def _recognition_concurrency(cls, value: int) -> int:
        workers = int(value)
        if not 1 <= workers <= 8:
            raise ValueError("Recognition concurrency and ALPR CPU threads must be between 1 and 8")
        return workers

    @field_validator("recognition_model_threads")
    @classmethod
    def _model_threads(cls, value: int) -> int:
        if not 0 <= value <= 32:
            raise ValueError("recognition_model_threads must be 0 (automatic CPU budget) or 1-32")
        return value

    @field_validator("recognition_gate_id", mode="before")
    @classmethod
    def _optional_gate_id(cls, value):
        if value in (None, "", 0, "0"):
            return None
        return int(value)

    @field_validator(
        "recognition_absence_reset_seconds",
        "native_repeat_window_seconds",
        "parking_event_poll_seconds",
        "recognition_departure_check_seconds",
        "recognition_worker_stall_seconds",
        "live_plate_fresh_seconds",
        "entry_dedupe_seconds",
    )
    @classmethod
    def _positive_runtime_seconds(cls, value: float) -> float:
        seconds = float(value)
        if seconds <= 0:
            raise ValueError("SmartPark runtime timing values must be greater than 0")
        return seconds

    @field_validator("entry_dedupe_similarity")
    @classmethod
    def _dedupe_similarity(cls, value: float) -> float:
        score = float(value)
        if not 0.5 <= score <= 1.0:
            raise ValueError("SMARTPARK_ENTRY_DEDUPE_SIMILARITY must be between 0.5 and 1")
        return score

    @field_validator("recognition_consensus_window_seconds")
    @classmethod
    def _consensus_window(cls, value: float) -> float:
        seconds = float(value)
        if not 0.2 <= seconds <= 30.0:
            raise ValueError("SMARTPARK_RECOGNITION_CONSENSUS_WINDOW_SECONDS must be between 0.2 and 30")
        return seconds

    @field_validator(
        "alpr_detector_confidence",
        "alpr_crop_padding_ratio",
        "alpr_min_ocr_confidence",
        "alpr_min_ocr_confidence_shaped",
    )
    @classmethod
    def _alpr_fraction(cls, value: float) -> float:
        score = float(value)
        if not 0.0 <= score <= 1.0:
            raise ValueError("ALPR detector/crop ratios must be between 0 and 1")
        return score

    @field_validator("alpr_ocr_target_width", "alpr_min_capture_plate_width_px")
    @classmethod
    def _alpr_crop_width(cls, value: int) -> int:
        width = int(value)
        if not 24 <= width <= 1024:
            raise ValueError("SmartPark ALPR pixel widths must be between 24 and 1024")
        return width

    @field_validator("alpr_capture_far_fallback_seconds")
    @classmethod
    def _alpr_far_fallback(cls, value: float) -> float:
        seconds = float(value)
        if not 0.0 <= seconds <= 10.0:
            raise ValueError("SMARTPARK_ALPR_CAPTURE_FAR_FALLBACK_SECONDS must be between 0 and 10")
        return seconds

    @field_validator("alpr_detect_roi")
    @classmethod
    def _alpr_detect_roi(cls, value: str) -> str:
        raw = str(value or "").strip()
        if raw.lower() in {"", "off", "none", "full"}:
            return "off"
        parts = [item.strip() for item in raw.replace(";", ",").split(",") if item.strip()]
        if len(parts) != 4:
            raise ValueError("SMARTPARK_ALPR_DETECT_ROI must be off or x1,y1,x2,y2")
        x1, y1, x2, y2 = (float(item) for item in parts)
        if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
            raise ValueError("SMARTPARK_ALPR_DETECT_ROI coordinates must be 0-1 with x1<x2 and y1<y2")
        if (x2 - x1) < 0.08 or (y2 - y1) < 0.08:
            raise ValueError("SMARTPARK_ALPR_DETECT_ROI must cover at least 8% of the frame")
        return f"{x1:g},{y1:g},{x2:g},{y2:g}"

    @field_validator("recognition_high_confidence", "recognition_medium_confidence")
    @classmethod
    def _confidence_range(cls, value: float) -> float:
        score = float(value)
        if not 0.0 <= score <= 1.0:
            raise ValueError("Recognition confidence thresholds must be between 0 and 1")
        return score

    @field_validator("alpr_mode")
    @classmethod
    def _alpr_mode(cls, value: str) -> str:
        chosen = str(value or "FASTALPR_ONLY").upper()
        allowed = {
            "NATIVE_ONLY", "NATIVE_WITH_LOCAL_VERIFY", "HYBRID",
            "LOCAL_ONLY", "FASTALPR_ONLY", "LOCAL", "FASTALPR",
        }
        if chosen not in allowed:
            raise ValueError(f"Invalid SMARTPARK_ALPR_MODE {value!r}")
        return chosen

    @field_validator("log_level")
    @classmethod
    def _log_level(cls, value: str) -> str:
        chosen = str(value or "INFO").upper()
        if chosen not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"Invalid SMARTPARK_LOG_LEVEL {value!r}")
        return chosen

    @field_validator("rtsp_transport")
    @classmethod
    def _rtsp_transport(cls, value: str) -> str:
        chosen = str(value or "TCP").upper()
        if chosen not in {"TCP", "UDP", "AUTO"}:
            raise ValueError(f"Invalid SMARTPARK_RTSP_TRANSPORT {value!r}")
        return chosen

    @field_validator("gate_command_timeout_seconds", "request_timeout_seconds", "live_idle_seconds")
    @classmethod
    def _positive_seconds(cls, value: float) -> float:
        seconds = float(value)
        if seconds <= 0:
            raise ValueError("SMARTPARK timeout/idle values must be greater than 0")
        return seconds

    @property
    def data_dir(self) -> Path:
        p = default_data_dir()
        _ensure_dir(p)
        return p

    @property
    def media_dir(self) -> Path:
        p = self.shared_media_dir or self.data_dir / "media"
        _ensure_dir(p)
        return p

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            from sqlalchemy.engine import make_url

            url = make_url(self.database_url)
            filename = url.database
            if url.get_backend_name() == "sqlite" and filename and filename != ":memory:" and not filename.startswith("file:"):
                path = Path(filename)
                if not path.is_absolute():
                    # Built by hand: SQLAlchemy 2.1 (what the installer ships)
                    # percent-encodes the drive colon ("C%3A/..."), which
                    # Alembic's config parser then trips over.
                    from urllib.parse import urlencode

                    query = urlencode(dict(url.query), doseq=True)
                    absolute = (install_directory() / path).as_posix()
                    return f"{url.drivername}:///{absolute}" + (f"?{query}" if query else "")
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'smartpark.db').as_posix()}"

    @model_validator(mode="after")
    def validate_node_topology(self):
        if self.node_role == "CLIENT":
            if not str(self.database_url or "").startswith(("postgresql://", "postgresql+psycopg://")):
                raise ValueError("A lane client requires the server PostgreSQL database URL")
            if not self.recognition_gate_id or self.recognition_gate_id < 1:
                raise ValueError("A lane client requires its own SMARTPARK_RECOGNITION_GATE_ID")
            if self.shared_media_dir is None:
                raise ValueError("A lane client requires SMARTPARK_SHARED_MEDIA_DIR for shared vehicle evidence")
        return self


settings = Settings()
