from enum import Enum


class Language(str, Enum):
    ENGLISH = "en"
    SPANISH = "es"


class CallerType(str, Enum):
    NEW_PATIENT = "new_patient"
    EXISTING_PATIENT = "existing_patient"
    UNKNOWN = "unknown"


class CallDirection(str, Enum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class CallStatus(str, Enum):
    INITIATED = "initiated"
    IN_PROGRESS = "in_progress"
    IDENTITY_VERIFIED = "identity_verified"
    IDENTITY_FAILED = "identity_failed"
    APPOINTMENT_OFFERED = "appointment_offered"
    APPOINTMENT_BOOKED = "appointment_booked"
    TRANSFERRED = "transferred"
    ESCALATED = "escalated"
    COMPLETED = "completed"
    FAILED = "failed"
    ABANDONED = "abandoned"
    WRONG_NUMBER = "wrong_number"


# ------------------------------------------------------------------
# EHR-pattern data layer enums
# ------------------------------------------------------------------

class AppointmentStatus(str, Enum):
    PENDING_CONFIRMATION = "pending_confirmation"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    NO_SHOW = "no_show"


class ReferralStatus(str, Enum):
    RECEIVED = "received"
    UNDER_REVIEW = "under_review"
    LINKED_TO_APPOINTMENT = "linked_to_appointment"
    CLOSED = "closed"


class InsuranceVerificationStatus(str, Enum):
    NOT_VERIFIED = "not_verified"
    PENDING = "pending"
    VERIFIED = "verified"
    VERIFICATION_FAILED = "verification_failed"


class FieldAccessLevel(str, Enum):
    """
    Governs whether a field can be read back verbatim by a voice agent,
    or only written and referenced indirectly (e.g. "insurance on file").
    Enforced in core/database.py, not left to agent prompt discipline.
    """
    READ_WRITE = "read_write"          # e.g. appointment time, provider name
    WRITE_ONLY = "write_only"          # e.g. address, insurance plan, policy number
    READ_MASKED = "read_masked"        # e.g. DOB read back as confirmation only, never full record


class AuditAction(str, Enum):
    CREATE = "create"
    UPDATE = "update"
    READ_SENSITIVE = "read_sensitive"   # logged even though sensitive fields are never spoken aloud
    DELETE = "delete"


class EscalationReason(str, Enum):
    URGENT_SYMPTOM = "urgent_symptom"
    CALLER_REQUESTED_HUMAN = "caller_requested_human"
    IDENTITY_VERIFICATION_FAILED = "identity_verification_failed"
    REPEATED_MISUNDERSTANDING = "repeated_misunderstanding"
    TECHNICAL_FAILURE = "technical_failure"


class TurnState(str, Enum):
    """
    Six states in the turn-taking / barge-in state machine. See
    core/turn_state_machine.py for the transition table and
    docs/state_machine.md for the diagram (mirrored in the Phase 7 README).
    """
    IDLE = "idle"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"
    LISTENING = "listening"
    PROCESSING = "processing"


class TurnEvent(str, Enum):
    """Events that drive transitions in the turn-taking state machine."""
    AGENT_STARTED_SPEAKING = "agent_started_speaking"
    AGENT_FINISHED_SPEAKING = "agent_finished_speaking"
    CALLER_STARTED_TALKING = "caller_started_talking"
    CALLER_FINISHED_TALKING = "caller_finished_talking"
    INTERRUPT_HANDLED = "interrupt_handled"
    PROCESSING_STARTED = "processing_started"
    PROCESSING_COMPLETE = "processing_complete"
    SILENCE_TIMEOUT = "silence_timeout"
    ERROR = "error"


class VoicemailPolicy(str, Enum):
    """
    Controls what an outbound call is permitted to leave on voicemail.
    MINIMAL is the only policy used for PHI-bearing calls (see Phase 5).
    """
    MINIMAL = "minimal"   # callback number + first name only
    NONE = "none"         # hang up, no voicemail, retry later


class ReminderCallOutcome(str, Enum):
    """
    Outcome of a single outbound appointment-reminder call attempt. See
    notifications/outbound_reminder_caller.py.

    DEFERRED_QUIET_HOURS and FAILED are known at the moment
    place_reminder_call() returns (the REST call to Twilio was either
    never made, or was made and rejected). INITIATED means Twilio
    accepted the call request; whether it eventually becomes
    ANSWERED_BY_HUMAN or LEFT_VOICEMAIL is only known later, when Twilio's
    answering-machine detection resolves and hits the /voice/reminder-call
    webhook in api/voice_router.py -- these two are recorded there, not
    by place_reminder_call itself.
    """
    DEFERRED_QUIET_HOURS = "deferred_quiet_hours"
    INITIATED = "initiated"
    ANSWERED_BY_HUMAN = "answered_by_human"
    LEFT_VOICEMAIL = "left_voicemail"
    FAILED = "failed"
