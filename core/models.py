from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime, date
from uuid import uuid4

from core.enums import (
    Language,
    CallerType,
    CallDirection,
    CallStatus,
    AppointmentStatus,
    ReferralStatus,
    InsuranceVerificationStatus,
    AuditAction,
    EscalationReason,
)


# ------------------------------------------------------------------
# Core EHR-pattern entities
# ------------------------------------------------------------------

class Patient(BaseModel):
    """
    Minimal patient record. Address and insurance are stored on separate
    models (Insurance) rather than inlined here, so the field-level access
    rule (write-only, never read back) is enforced structurally by which
    model an agent is allowed to call .get_speakable() on, not by convention.
    """
    id: str = Field(default_factory=lambda: str(uuid4()))
    first_name: str
    last_name: str
    date_of_birth: date
    phone_number: str
    email: Optional[str] = None
    language: Language = Language.ENGLISH
    address_line: Optional[str] = None       # write-only, see FieldAccessLevel
    city: Optional[str] = None               # write-only
    state: Optional[str] = None              # write-only
    zip_code: Optional[str] = None           # write-only
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    def identity_match(self, first_name: str, last_name: str, dob: date) -> bool:
        """Two-field identity check used at call start. See Phase 3."""
        return (
            self.first_name.strip().lower() == first_name.strip().lower()
            and self.last_name.strip().lower() == last_name.strip().lower()
            and self.date_of_birth == dob
        )


class InsuranceRecord(BaseModel):
    """
    Write-only from the voice agent's perspective. The agent may confirm
    "yes, we have insurance on file" but must never read payer name,
    policy number, or group number aloud. See core/database.py get_speakable_fields.
    """
    id: str = Field(default_factory=lambda: str(uuid4()))
    patient_id: str
    payer_name: Optional[str] = None
    policy_number: Optional[str] = None
    group_number: Optional[str] = None
    verification_status: InsuranceVerificationStatus = InsuranceVerificationStatus.NOT_VERIFIED
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class Provider(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    name: str
    specialty: str
    accepts_new_patients: bool = True
    created_at: datetime = Field(default_factory=datetime.utcnow)


class Referral(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    patient_id: str
    referring_provider_name: Optional[str] = None
    referral_reason: Optional[str] = None
    status: ReferralStatus = ReferralStatus.RECEIVED
    appointment_id: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class Appointment(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    patient_id: str
    provider_id: str
    start_time: datetime
    end_time: datetime
    status: AppointmentStatus = AppointmentStatus.PENDING_CONFIRMATION
    referral_id: Optional[str] = None
    call_session_id: Optional[str] = None
    idempotency_key: str = Field(default_factory=lambda: str(uuid4()))
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    def speakable_confirmation(self, provider_name: str) -> str:
        """
        The ONLY sentence the agent is allowed to build for a booking
        confirmation. Confirms the new fact being committed, nothing else.
        See Phase 3 confirmation-before-commit rule.
        """
        return (
            f"Booking you with {provider_name} on "
            f"{self.start_time.strftime('%A, %B %d at %I:%M %p')}. Is that right?"
        )


class CallSession(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    call_sid: str
    phone_number: str
    patient_id: Optional[str] = None
    caller_type: CallerType = CallerType.UNKNOWN
    direction: CallDirection = CallDirection.INBOUND
    language: Language = Language.ENGLISH
    status: CallStatus = CallStatus.INITIATED
    escalation_reason: Optional[EscalationReason] = None
    transcript: Optional[str] = None
    call_summary: Optional[str] = None
    started_at: datetime = Field(default_factory=datetime.utcnow)
    ended_at: Optional[datetime] = None
    duration_seconds: Optional[int] = None


# ------------------------------------------------------------------
# Audit
# ------------------------------------------------------------------

class AuditLogEntry(BaseModel):
    """
    Append-only. Every write to patients, insurance_records, appointments,
    or referrals produces exactly one row here, with before/after state,
    which agent/action performed it, and the call session it happened on.
    Never updated or deleted after creation.
    """
    id: str = Field(default_factory=lambda: str(uuid4()))
    entity_table: str
    entity_id: str
    action: AuditAction
    agent_action: str                          # e.g. "appointment_setter_agent.book"
    call_session_id: Optional[str] = None
    before_state: Optional[dict] = None
    after_state: Optional[dict] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class WebhookIntakePayload(BaseModel):
    call_sid: str
    phone_number: str
    first_name: str
    last_name: str
    reason_for_calling: str
    language: Language
    timestamp: datetime = Field(default_factory=datetime.utcnow)
