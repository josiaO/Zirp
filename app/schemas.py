from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


KNOWN_CAMERA_ADAPTERS = frozenset({
    "hvx", "qy", "native", "rtsp", "ipcam", "dahua", "hikvision", "onvif", "simulated",
})


def _check_camera_adapter(value):
    """Reject unknown adapter ids instead of silently treating them as HVX/QY."""
    if value is None:
        return value
    key = str(value).strip().lower()
    if not key:
        return key
    if key not in KNOWN_CAMERA_ADAPTERS:
        raise ValueError(f"Unknown camera adapter {value!r}. Use one of: {', '.join(sorted(KNOWN_CAMERA_ADAPTERS))}")
    return key


class LoginRequest(BaseModel):
    username: str
    password: str
    code: str = Field(default="", max_length=64)   # two-step sign-in, when it is on


class LoginResponse(BaseModel):
    token: str
    access_token: str
    token_type: str = "bearer"
    username: str
    must_change_password: bool = False
    permissions: list[str]
    navigation: list[dict] = []
    modules: dict = {}


class CameraCreate(BaseModel):
    name: str
    ip_address: str
    sdk_port: int = Field(default=30000, ge=1, le=65535)
    username: str = "admin"
    password: str = "admin"
    gate_id: int | None = None
    lane_direction: str = "ENTRY"
    controller_ip: str = ""
    display_ip: str = ""
    rtsp_url: str = ""
    adapter_id: str = "hvx"

    @field_validator("adapter_id")
    @classmethod
    def _known_adapter(cls, value):
        return _check_camera_adapter(value)
    connection_mode: str = "DIRECT"
    ffmpeg_profile: str = "LOW_LATENCY_LAN"
    rtsp_transport: str = "TCP"
    allow_insecure_tls: bool = False
    stream_profiles: dict | None = None
    recognition_mode: str = ""
    vendor: str = ""
    model_name: str = ""
    serial: str = ""
    timezone: str = ""
    camera_type: str = ""


class CameraImportItem(BaseModel):
    ip_address: str
    adapter_id: str = "rtsp"

    @field_validator("adapter_id")
    @classmethod
    def _known_adapter(cls, value):
        return _check_camera_adapter(value)
    name: str | None = None
    lane_direction: str = "ENTRY"


class CameraImport(BaseModel):
    ips: list[str] | None = None
    cameras: list[CameraImportItem] | None = None
    scan_lan: bool = False
    username: str = "admin"
    password: str = "admin"
    connect: bool = False


class CameraUpdate(BaseModel):
    name: str | None = None
    ip_address: str | None = None
    sdk_port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = None
    password: str | None = None
    gate_id: int | None = None
    lane_direction: str | None = None
    controller_ip: str | None = None
    display_ip: str | None = None
    rtsp_url: str | None = None
    adapter_id: str | None = None

    @field_validator("adapter_id")
    @classmethod
    def _known_adapter(cls, value):
        return _check_camera_adapter(value)
    connection_mode: str | None = None
    ffmpeg_profile: str | None = None
    rtsp_transport: str | None = None
    allow_insecure_tls: bool | None = None
    stream_profiles: dict | None = None
    enabled: bool | None = None
    recognition_mode: str | None = None
    vendor: str | None = None
    model_name: str | None = None
    serial: str | None = None
    timezone: str | None = None
    camera_type: str | None = None


class CameraFramingUpdate(BaseModel):
    detect_roi: str = ""
    detect_zoom: float = Field(default=1.0, ge=1.0, le=4.0)
    detect_width: int | None = None  # recognition decode width; None keeps the current one
    # Capture distance: minimum plate width in pixels before the car is read
    # (bigger = closer to the camera). 0 = site default; None keeps the current one.
    capture_plate_width: int | None = Field(default=None, ge=0, le=600)


class GateCreate(BaseModel):
    name: str
    mode: str = "COMMISSIONING"
    enabled: bool = True


class GateUpdate(BaseModel):
    name: str | None = None
    mode: str | None = None
    enabled: bool | None = None


class ManualGateCommand(BaseModel):
    reason: str
    side: str | None = None
    dry_run: bool = False
    led_text: str | None = None
    action: str = "open"


class LedWrite(BaseModel):
    text: str
    dry_run: bool = False


class FeeQuoteRequest(BaseModel):
    entry_time: datetime
    exit_time: datetime | None = None
    car_type: str = "Car1"


class SessionCreate(BaseModel):
    plate: str
    gate_id: int | None = None
    camera_id: int | None = None
    car_type: str = "Car1"


class StreamProfilesUpdate(BaseModel):
    ffmpeg_profile: str | None = None
    rtsp_transport: str | None = None
    live_role: str | None = None
    detect_source: str | None = None
    ai_fps: float | None = Field(default=None, ge=1, le=15)
    stream_profiles: dict | None = None


class PlateEngineCorrection(BaseModel):
    image_ref: str = ""
    predicted: str = ""
    corrected: str = ""
    country: str = ""


class ModelPackRequest(BaseModel):
    directory: str = ""


class FusionRequest(BaseModel):
    native_plate: str = ""
    native_confidence: float = 0.0
    local_plate: str = ""
    local_confidence: float = 0.0
    operator_plate: str = ""
    mode: str = "HYBRID"


class UserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=80)
    full_name: str = ""
    password: str = Field(min_length=10)
    status: str = "ACTIVE"
    roles: list[str] = Field(default_factory=lambda: ["Operator"])


class UserUpdate(BaseModel):
    full_name: str | None = None
    password: str | None = Field(default=None, min_length=10)
    status: str | None = None
    roles: list[str] | None = None


class SimEntryRequest(BaseModel):
    plate: str
    gate_id: int
    side: str = "ENTRY"


class SimExitRequest(BaseModel):
    plate: str
    gate_id: int
    side: str = "EXIT"


class PaymentConfirm(BaseModel):
    method: str = "KIOSK_CASH"
    amount: float | None = None
    # A client-generated id for this one payment. With it, a retry after a lost
    # response is recognised as the same payment even when a partial amount
    # already changed the balance.
    request_id: str | None = Field(default=None, min_length=8, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")


class ExitQrScanRequest(BaseModel):
    raw_scan: str = Field(min_length=8, max_length=1024)
    gate_id: int
    camera_id: int | None = None
    lane_id: int | None = None
    site_id: int | None = None


class PublicPaymentIntentRequest(BaseModel):
    """Public 'pay by phone' request. Amount is a string so money never passes through float."""
    token: str
    phone: str = ""
    method: str | None = None       # MOBILE_MONEY (default) or BANK
    provider: str | None = None
    network: str | None = None
    amount: str | None = None


class AIIncidentSummaryRequest(BaseModel):
    """Ask the optional AI reviewer to summarise stored captures. Facts come from the ledger."""
    capture_ids: list[int] | None = None
    plate: str | None = None
    limit: int = Field(default=30, ge=1, le=100)
    question: str | None = Field(default=None, max_length=300)


class PlateCorrection(BaseModel):
    plate: str = ""
    capture_id: int | None = None
    confirm: bool = False


class ParkingSettingsUpdate(BaseModel):
    receipt_required_before_open: bool | None = None
    receipt_policy: str | None = None
    exit_requires_payment: bool | None = None
    pay_prompt: str | None = None
    printer_adapter: str | None = None
    printer_name: str | None = None
    payment_exit_grace_seconds: int | None = Field(default=None, ge=0, le=7200)
    passage_timeout_seconds: int | None = Field(default=None, ge=0, le=3600)
    stranded_entry_minutes: int | None = Field(default=None, ge=0, le=1440)
    ticket_left_alert_seconds: int | None = Field(default=None, ge=0, le=600)
    paper_low_alert: bool | None = None
    kiosk_cash_enabled: bool | None = None


class SitePolicyUpdate(BaseModel):
    name: str | None = None
    timezone: str | None = None
    locale: str | None = None
    language: str | None = None
    currency: str | None = None
    currency_precision: int | None = None
    date_format: str | None = None
    time_format: str | None = None
    distance_units: str | None = None
    plate_normalization: str | None = None
    plate_validation: str | None = None
    tax_behavior: str | None = None
    branding: str | None = None
    support_contacts: str | None = None
    public_base_url: str | None = None
    capacity: int | None = Field(default=None, ge=0, le=100_000)
    long_stay_hours: int | None = Field(default=None, ge=1, le=720)


class MigrationFlagsUpdate(BaseModel):
    media_gateway_enabled: bool | None = None
    media_gateway_camera_ids: list[int] | str | None = None
    fastalpr_new_pipeline_enabled: bool | None = None
    webrtc_live_enabled: bool | None = None
    native_alpr_enabled: bool | None = None
    live_view_provider: str | None = None
    recognition_pipeline: str | None = None


class DeveloperSettingsUpdate(BaseModel):
    developer_mode: bool | None = None
    logging_enabled: bool | None = None
    printing_enabled: bool | None = None
    gate_opening_enabled: bool | None = None
    automatic_gate_opening_enabled: bool | None = None
    recognition_enabled: bool | None = None
    capture_enabled: bool | None = None
    camera_connections_enabled: bool | None = None
    destructive_tools_enabled: bool | None = None


class DeveloperDeleteRequest(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)
    confirm: bool = False


class CameraOnboardProbe(BaseModel):
    ip_address: str
    username: str = "admin"
    password: str = "admin"
    sdk_port: int | None = Field(default=None, ge=1, le=65535)
    rtsp_url: str = ""


class CameraOnboardTest(BaseModel):
    ip_address: str
    username: str = "admin"
    password: str = "admin"
    adapter_id: str = "rtsp"

    @field_validator("adapter_id")
    @classmethod
    def _known_adapter(cls, value):
        return _check_camera_adapter(value)
    sdk_port: int = Field(default=30000, ge=1, le=65535)
    rtsp_url: str = ""
    duration_seconds: float = Field(default=8.0, ge=0.2, le=60)


class AccessPlanCreate(BaseModel):
    name: str
    kind: str = "MONTHLY"
    auto_open: bool = True
    print_receipt: bool = False
    enabled: bool = True
    notes: str = ""


class AccessPlanUpdate(BaseModel):
    name: str | None = None
    kind: str | None = None
    auto_open: bool | None = None
    print_receipt: bool | None = None
    enabled: bool | None = None
    notes: str | None = None


class VehicleCreate(BaseModel):
    plate: str
    owner_name: str = ""
    plan_id: int | None = None
    group_id: int | None = None
    enabled: bool = True
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    notes: str = ""


class TariffEditorUpdate(BaseModel):
    currency: str | None = None
    day_start: str | None = None
    day_end: str | None = None
    free_day_minutes: float | None = None
    free_night_minutes: float | None = None
    day_block_minutes: float | None = None
    night_block_minutes: float | None = None
    day_block_fee: int | None = None
    night_block_fee: int | None = None
    day_max: int | None = None
    night_max: int | None = None
    daily_wrap_fee: int | None = None
    active: bool | None = None


class VehicleBulkCreate(BaseModel):
    vehicles: list[VehicleCreate]


class VehicleBulkDelete(BaseModel):
    ids: list[int]


class BackupSettingsUpdate(BaseModel):
    reminder_days: int | None = None
    cloud_enabled: bool | None = None
    cloud_url: str | None = None
    cloud_token: str | None = None
    cloud_interval_hours: int | None = None
    copy_enabled: bool | None = None
    copy_folder: str | None = Field(default=None, max_length=400)
    copy_user: str | None = Field(default=None, max_length=200)
    copy_password: str | None = Field(default=None, max_length=300)


class VehicleUpdate(BaseModel):
    plate: str | None = None
    owner_name: str | None = None
    plan_id: int | None = None
    group_id: int | None = None
    enabled: bool | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    notes: str | None = None


class ModuleProfileApply(BaseModel):
    profile: str


class ModuleEnablement(BaseModel):
    enabled: list[str]
    profile: str | None = None


class ZoneCreate(BaseModel):
    site_id: int = 1
    name: str


class LaneCreate(BaseModel):
    name: str
    gate_id: int | None = None
    zone_id: int | None = None
    direction: str = "ENTRY"
    bidirectional: bool = False


class OnboardingStep(BaseModel):
    step: int = 0
    use_case: str | None = None
    optional_modules: list[str] | None = None
    activate: bool = False
    topology: dict | None = None
    site: dict | None = None
    hardware: dict | None = None
    recognition_mode: str | None = None
    recognition_defaults: dict | None = None
    user: dict | None = None
    health_ok: bool | None = None
    skip: bool = False


class RecognitionScopeUpdate(BaseModel):
    gate_id: int | None = None
