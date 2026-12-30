import json
from datetime import datetime, date, time
from typing import Any
from uuid import UUID
from pydantic import BaseModel, EmailStr, Field, field_validator

from core.encryption import decrypt_text


def _check_bcrypt_bytes(v: str) -> str:
    if len(v.encode("utf-8")) > 72:
        raise ValueError("Password must not exceed 72 bytes")
    return v


def _check_strong_password(v: str) -> str:
    v = _check_bcrypt_bytes(v)
    if len(v) < 8:
        raise ValueError("Password must be at least 8 characters")
    return v


def _strip_non_empty(v: str) -> str:
    s = v.strip()
    if not s:
        raise ValueError("Value must not be empty")
    return s


# --- Webhook Payloads ---

class CalendlyWebhookPayload(BaseModel):
    event: str = Field(..., alias="event")
    payload: dict = Field(...)


class PubSubPushMessage(BaseModel):
    data: str | None = None
    message_id: str | None = Field(None, alias="messageId")
    publish_time: str | None = Field(None, alias="publishTime")


class PubSubPushBody(BaseModel):
    message: PubSubPushMessage
    subscription: str | None = None


# --- AI Parsed Intake ---

class IntakeSummary(BaseModel):
    chief_complaint: str
    current_medications: list[str]
    allergies: list[str]
    past_medical_history: str
    past_surgical_history: str
    family_history: str
    social_history: str
    additional_notes: str
    completeness_score: int = Field(ge=0, le=100)
    missing_fields: list[str]


# --- API Schemas: Auth ---

class LoginRequest(BaseModel):
    email: EmailStr
    password: str

    @field_validator("password")
    @classmethod
    def check_pw_len(cls, v: str) -> str:
        return _check_bcrypt_bytes(v)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


# --- API Schemas: Patient ---

class PatientOut(BaseModel):
    id: UUID
    full_name: str
    email: str
    phone: str | None
    medical_history: str | None = None
    created_at: datetime

    @field_validator("medical_history", mode="before")
    @classmethod
    def decrypt_history(cls, v: Any) -> str | None:
        if not v:
            return None
        return decrypt_text(str(v))

    model_config = {"from_attributes": True}


# --- API Schemas: Appointment ---

class AppointmentOut(BaseModel):
    doctor_id: UUID | None = None
    clinical_service_id: UUID | None = None
    ends_at: datetime | None = None
    intake_state: str | None = None
    id: UUID
    patient_id: UUID
    calendly_event_uuid: str
    scheduled_at: datetime
    status: str
    warning_sent_at: datetime | None
    reminder_sent_at: datetime | None
    auto_cancelled_at: datetime | None
    overridden_by_doctor_at: datetime | None
    override_reason: str | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AppointmentDetailOut(AppointmentOut):
    patient: "PatientOut | None" = None
    intake_submission: "IntakeSubmissionOut | None" = None


class AppointmentOverrideRequest(BaseModel):
    action: str
    reason: str | None = None


class AppointmentCompleteRequest(BaseModel):
    prescription_text: str
    checklist_tests: list[str] = []


# --- API Schemas: Intake ---

class IntakeSubmissionOut(BaseModel):
    id: UUID
    appointment_id: UUID
    raw_reply_text: str
    structured_summary: dict
    completeness_score: int
    missing_fields: list[str]
    summary_doc_url: str | None
    ai_processed_at: datetime
    ai_provider: str | None
    ai_model_version: str

    model_config = {"from_attributes": True}

    @field_validator("raw_reply_text", mode="before")
    @classmethod
    def _decrypt_reply(cls, v):
        if isinstance(v, str) and v.startswith("enc:"):
            from core.encryption import decrypt_text
            return decrypt_text(v)
        return v

    @field_validator("structured_summary", mode="before")
    @classmethod
    def _parse_summary(cls, v):
        if isinstance(v, dict):
            return v
        if isinstance(v, str):
            if v.startswith("enc:"):
                from core.encryption import decrypt_json
                return decrypt_json(v)
            try:
                parsed = json.loads(v)
                return parsed if isinstance(parsed, dict) else {"raw": parsed}
            except json.JSONDecodeError:
                return {"raw": v}
        return {}


# --- API Schemas: Briefing ---

class DailyBriefingOut(BaseModel):
    id: UUID
    date: date
    content: dict
    sheet_url: str | None
    sent_at: datetime | None

    model_config = {"from_attributes": True}


# --- API Schemas: Audit ---

class AuditLogOut(BaseModel):
    id: UUID
    actor_type: str
    action: str
    entity_type: str
    entity_id: UUID
    metadata: dict | None = Field(default=None, validation_alias="details")
    created_at: datetime

    model_config = {"from_attributes": True, "populate_by_name": True}


# --- API Schemas: Settings ---

class ClinicSettingsOut(BaseModel):
    id: UUID
    warning_hours_before: int
    reminder_hours_before: int
    compliance_threshold_pct: int
    daily_cron_time: str
    dry_run_mode: bool
    calendly_webhook_ok: bool | None = None
    gmail_watch_expiration: datetime | None = None

    model_config = {"from_attributes": True}


class ClinicSettingsUpdate(BaseModel):
    warning_hours_before: int | None = Field(None, ge=1, le=168)
    reminder_hours_before: int | None = Field(None, ge=1, le=168)
    compliance_threshold_pct: int | None = Field(None, ge=0, le=100)
    daily_cron_time: str | None = None
    dry_run_mode: bool | None = None


# --- API Schemas: Cron ---

class CronRunOut(BaseModel):
    id: UUID
    date: date
    created_at: datetime
    status: str | None = None


# --- API Schemas: Dashboard ---

class DashboardTodayOut(BaseModel):
    appointments: list[AppointmentOut]
    total: int
    pending_intake: int
    compliant: int
    warned: int
    auto_cancelled: int
    gmail_watch_healthy: bool
    gmail_watch_expiration: datetime | None
    last_cron_run: datetime | None


# --- API Schemas: WebhookEvent ---

class WebhookEventOut(BaseModel):
    id: UUID
    source: str
    dedupe_key: str
    event_type: str
    processed_at: datetime | None
    error_message: str | None

    model_config = {"from_attributes": True}


# --- Paginated ---

class PaginatedResponse(BaseModel):
    items: list
    total: int
    page: int
    page_size: int


# --- Doctor (public profile) ---

class DoctorOut(BaseModel):
    id: UUID
    full_name: str
    specialty: str | None
    bio: str | None
    price_per_visit: int | None
    email: str

    model_config = {"from_attributes": True}


# --- Clinical Services, TimeSlots & Service Records ---

class ClinicalServiceOut(BaseModel):
    id: UUID
    name: str
    department: str
    duration: str
    fee: int
    prep_instructions: str | None = None
    is_active: bool = True

    model_config = {"from_attributes": True}


class ClinicalServiceCreateRequest(BaseModel):
    name: str
    department: str
    duration: str = "45 min"
    fee: int = Field(ge=0, default=150)
    prep_instructions: str | None = None
    is_active: bool = True


class TimeSlotOut(BaseModel):
    id: UUID
    doctor_id: UUID
    date: date
    start_time: time
    end_time: time
    is_booked: bool

    model_config = {"from_attributes": True}


class ServiceRecordCreateRequest(BaseModel):
    clinical_service_id: UUID
    booking_date: date
    time_slot: str
    doctor_id: UUID | None = None
    notes: str | None = None


class ServiceRecordOut(BaseModel):
    id: UUID
    patient_id: UUID
    appointment_id: UUID | None = None
    clinical_service_id: UUID | None = None
    doctor_id: UUID | None = None
    service_name: str
    department: str
    booking_date: date
    time_slot: str
    status: str
    notes: str | None = None
    result_summary: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


# --- Staff Auth ---

class StaffLoginRequest(BaseModel):
    email: EmailStr
    password: str

    @field_validator("password")
    @classmethod
    def check_pw_len(cls, v: str) -> str:
        return _check_bcrypt_bytes(v)


class StaffTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    doctor_id: UUID | None = None
    full_name: str | None = None


# --- Staff User Management ---

class StaffUserOut(BaseModel):
    id: UUID
    email: str
    role: str
    doctor_id: UUID | None
    full_name: str
    created_at: datetime

    model_config = {"from_attributes": True}


class StaffUserCreateRequest(BaseModel):
    email: EmailStr
    password: str
    role: str
    doctor_id: UUID | None = None
    full_name: str

    _clean_name = field_validator("full_name")(_strip_non_empty)
    _check_pw = field_validator("password")(_check_strong_password)


class StaffUserUpdateRequest(BaseModel):
    password: str | None = None
    role: str | None = None
    doctor_id: UUID | None = None
    full_name: str | None = None

    @field_validator("password")
    @classmethod
    def check_opt_pw(cls, v: str | None) -> str | None:
        return _check_strong_password(v) if v is not None else v


# --- Intake Summary (shared) ---

class IntakeSummaryOut(BaseModel):
    appointment_id: UUID
    chief_complaint: str
    current_medications: list[str]
    allergies: list[str]
    past_medical_history: str
    past_surgical_history: str
    family_history: str
    social_history: str
    additional_notes: str
    completeness_score: int
    missing_fields: list[str]
    ai_provider: str | None
    ai_model_version: str
    ai_processed_at: datetime


# --- Prescription ---

class PrescriptionCreateRequest(BaseModel):
    medication_name: str
    dosage: str | None = None
    frequency: str | None = None
    duration: str | None = None
    notes: str | None = None


class PrescriptionOut(BaseModel):
    id: UUID
    appointment_id: UUID
    doctor_id: UUID | None
    medication_name: str | None = None
    dosage: str | None = None
    frequency: str | None = None
    duration: str | None = None
    prescription_text: str | None = None
    checklist_tests: list[str] | None = None
    status: str
    notes: str | None = None
    storage_url: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class PrescriptionOutWithDoctor(PrescriptionOut):
    doctor: "DoctorOut | None" = None


# --- System Health ---

class SystemHealthOut(BaseModel):
    calendly_webhook_configured: bool
    calendly_24h_processed: int
    calendly_24h_failed: int
    gmail_watch_active: bool
    gmail_watch_expiration: datetime | None
    postgres_connected: bool
    ai_openrouter: str
    ai_nim: str
    ai_groq: str
    ai_cerebras: str
    ai_provider_distribution: dict[str, int]
    last_sheets_sync_at: datetime | None
    last_sheets_sync_ok: bool
    last_sheets_sync_error: str | None
    recent_cron_runs: list["CronRunOut"]
    http_metrics: dict | None = None
    gmail_watch_health: dict | None = None


# --- Appointment list with doctor & optional patient ---

class AppointmentDoctorOut(AppointmentOut):
    ref_code: str | None = None
    doctor: "DoctorOut | None" = None
    patient: "PatientOut | None" = None


# --- Doctor management (admin) ---

class DoctorCreateRequest(BaseModel):
    full_name: str
    specialty: str | None = None
    bio: str | None = None
    price_per_visit: int | None = None
    email: EmailStr
    calendly_event_type_uri: str | None = None

    _clean_name = field_validator("full_name")(_strip_non_empty)


class DoctorUpdateRequest(BaseModel):
    full_name: str | None = None
    specialty: str | None = None
    bio: str | None = None
    price_per_visit: int | None = None
    email: EmailStr | None = None
    calendly_event_type_uri: str | None = None


# --- Patient auth ---

class PatientLoginRequest(BaseModel):
    email: EmailStr
    password: str

    @field_validator("password")
    @classmethod
    def check_pw_len(cls, v: str) -> str:
        return _check_bcrypt_bytes(v)


class PatientTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    patient_id: UUID
    full_name: str


class PatientMagicLinkRequest(BaseModel):
    email: EmailStr


class PatientMagicVerifyRequest(BaseModel):
    email: EmailStr
    code: str


class MagicLinkSentResponse(BaseModel):
    sent: bool = True
    message: str = "If an account with that email exists, a one-time login code has been emailed."


# --- Patient appointment (frontend-compatible shape) ---

class PatientAppointmentOut(BaseModel):
    intake_state: str | None = None
    doctor_id: UUID | None = None
    clinical_service_id: UUID | None = None
    scheduled_at: datetime | None = None
    clinic_timezone: str | None = None
    id: UUID
    kind: str = "consult"
    title: str
    provider: str
    dept: str
    day_offset: int
    time: str
    duration: str = "45 min"
    location: str = "In-clinic"
    status: str
    note: str | None = None
    ref_code: str | None = None
    has_record: bool = False
    record_id: UUID | None = None
    prescription_id: UUID | None = None
    created_at: datetime


# --- Checklists ---

class ChecklistItemOut(BaseModel):
    id: UUID | None = None
    label: str
    done: bool = False
    value: str | None = None
    placeholder: str | None = None
    required: bool = False
    position: int = 0

    model_config = {"from_attributes": True}


class ChecklistOut(BaseModel):
    appointment_id: UUID | None = None
    id: UUID
    title: str
    assigned_for: str
    due_date: datetime | None = None
    submitted: bool
    submitted_at: datetime | None = None
    items: list[ChecklistItemOut] = []

    model_config = {"from_attributes": True}


class ChecklistSubmitRequest(BaseModel):
    items: list[dict] = []


class ChecklistCreateRequest(BaseModel):
    title: str
    assigned_for: str | None = None
    due_date: datetime | None = None
    items: list[dict] = []


# --- Patient registration & booking ---

class PatientRegisterRequest(BaseModel):
    email: EmailStr
    password: str
    full_name: str
    phone: str | None = None

    _clean_name = field_validator("full_name")(_strip_non_empty)
    _check_pw = field_validator("password")(_check_strong_password)


class PatientBookAppointmentRequest(BaseModel):
    request_id: UUID | None = None
    slot_id: UUID | None = None
    doctor_id: UUID | None = None
    clinical_service_id: UUID | None = None
    scheduled_date: date
    time_slot: str
    service_type: str = "consult"
    duration: str = "45 min"
    notes: str | None = None


class PatientRescheduleRequest(BaseModel):
    slot_id: UUID | None = None
    scheduled_date: date
    time_slot: str
