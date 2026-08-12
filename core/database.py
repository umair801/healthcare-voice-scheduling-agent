import structlog
from typing import Optional, Any
from datetime import datetime

from supabase import create_client, Client
from core.config import get_settings
from core.enums import FieldAccessLevel, AuditAction

logger = structlog.get_logger()
settings = get_settings()


def get_supabase_client() -> Client:
    """Return an authenticated Supabase client."""
    client = create_client(
        settings.supabase_url,
        settings.supabase_service_key,
    )
    return client


supabase: Client = get_supabase_client()


# ------------------------------------------------------------------
# Table namespacing
#
# The Supabase project backing this deployment ("agai_portfolio") is
# shared across multiple AgAI portfolio projects, not dedicated to this
# one -- so every table this project touches is namespaced with a prefix
# matching its subdomain (see FRONTEND_URL: healthscheduler.datawebify.com)
# to avoid colliding with another project's "patients" or "appointments"
# table in the same database.
#
# Everywhere else in this codebase (FIELD_ACCESS_RULES keys, read_governed/
# write_with_audit call sites, tests, audit_log.entity_table) uses the
# unprefixed LOGICAL table name -- "patients", "appointments", etc. This
# is the single place that logical name becomes the actual Supabase table
# name. Any new direct supabase.table(...) call site must go through
# prefixed_table() rather than hardcoding the prefix inline.
# ------------------------------------------------------------------

TABLE_PREFIX = "healthscheduler_"


def prefixed_table(logical_name: str) -> str:
    return f"{TABLE_PREFIX}{logical_name}"


# ------------------------------------------------------------------
# Field-level access rules
#
# This table is the single source of truth for what a voice agent is
# permitted to say aloud. It is enforced here in the data layer, not left
# to prompt instructions, so a prompt-injection or a model mistake cannot
# cause insurance or address data to be read back over the phone.
# ------------------------------------------------------------------

FIELD_ACCESS_RULES: dict[str, dict[str, FieldAccessLevel]] = {
    "patients": {
        "id": FieldAccessLevel.WRITE_ONLY,
        "first_name": FieldAccessLevel.READ_WRITE,
        "last_name": FieldAccessLevel.READ_WRITE,
        "date_of_birth": FieldAccessLevel.READ_MASKED,   # used to confirm match, never recited
        "phone_number": FieldAccessLevel.WRITE_ONLY,
        "email": FieldAccessLevel.WRITE_ONLY,
        "language": FieldAccessLevel.READ_WRITE,
        "address_line": FieldAccessLevel.WRITE_ONLY,
        "city": FieldAccessLevel.WRITE_ONLY,
        "state": FieldAccessLevel.WRITE_ONLY,
        "zip_code": FieldAccessLevel.WRITE_ONLY,
    },
    "insurance_records": {
        "payer_name": FieldAccessLevel.WRITE_ONLY,
        "policy_number": FieldAccessLevel.WRITE_ONLY,
        "group_number": FieldAccessLevel.WRITE_ONLY,
        "verification_status": FieldAccessLevel.READ_WRITE,  # "insurance on file: verified" is fine
    },
    "appointments": {
        "start_time": FieldAccessLevel.READ_WRITE,
        "end_time": FieldAccessLevel.READ_WRITE,
        "status": FieldAccessLevel.READ_WRITE,
        "provider_id": FieldAccessLevel.READ_WRITE,
    },
    "referrals": {
        "referring_provider_name": FieldAccessLevel.READ_WRITE,
        "referral_reason": FieldAccessLevel.WRITE_ONLY,  # clinical detail, not repeated verbatim
        "status": FieldAccessLevel.READ_WRITE,
    },
}


def get_speakable_fields(table: str, record: dict[str, Any]) -> dict[str, Any]:
    """
    Filter a record down to only the fields an agent is allowed to speak.
    WRITE_ONLY fields are dropped entirely. READ_MASKED fields are dropped
    too (they exist for internal match-confirmation logic, e.g.
    Patient.identity_match, not for TTS output). Any field not present in
    FIELD_ACCESS_RULES for a governed table is dropped by default (fail
    closed, not fail open).
    """
    rules = FIELD_ACCESS_RULES.get(table)
    if rules is None:
        # Ungoverned table: pass through (e.g. providers, call_sessions,
        # which contain no PHI beyond what's already been spoken by the caller).
        return record

    return {
        field: value
        for field, value in record.items()
        if rules.get(field) == FieldAccessLevel.READ_WRITE
    }


def assert_no_write_only_leak(table: str, spoken_text: str, record: dict[str, Any]) -> None:
    """
    Defense-in-depth check called before any TTS payload is sent to
    ElevenLabs. Raises if a write-only value appears verbatim in text
    the agent is about to speak. Cheap string containment check, not a
    substitute for get_speakable_fields, but catches accidental leaks
    where a value was concatenated into a prompt by mistake.
    """
    rules = FIELD_ACCESS_RULES.get(table, {})
    for field, level in rules.items():
        if level == FieldAccessLevel.READ_WRITE:
            continue
        value = record.get(field)
        if value and isinstance(value, str) and len(value) >= 4 and value in spoken_text:
            logger.error(
                "write_only_field_leak_blocked",
                table=table,
                field=field,
            )
            raise ValueError(
                f"Refusing to speak: field '{field}' on '{table}' is "
                f"{level.value} and appeared in outgoing speech text."
            )


# ------------------------------------------------------------------
# Idempotent, audited writes
# ------------------------------------------------------------------

async def write_with_audit(
    table: str,
    record: dict[str, Any],
    action: AuditAction,
    agent_action: str,
    call_session_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    before_state: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Single choke point for all writes to governed EHR tables.

    - Idempotent: if idempotency_key is provided and a row with that key
      already exists in the table, the existing row is returned unchanged
      and no duplicate write or duplicate audit entry is created. This is
      what prevents a Twilio webhook retry from double-booking a slot.
    - Auditable: every successful write produces exactly one row in
      audit_log with before/after state, which agent action performed it,
      and the call session it happened on.
    """
    if idempotency_key:
        existing = (
            supabase.table(prefixed_table(table))
            .select("*")
            .eq("idempotency_key", idempotency_key)
            .limit(1)
            .execute()
        )
        if existing.data:
            logger.info(
                "write_skipped_idempotent",
                table=table,
                idempotency_key=idempotency_key,
            )
            return existing.data[0]

    result = supabase.table(prefixed_table(table)).upsert(record).execute()
    written = result.data[0] if result.data else record

    audit_entry = {
        "entity_table": table,
        "entity_id": written.get("id", record.get("id")),
        "action": action.value,
        "agent_action": agent_action,
        "call_session_id": call_session_id,
        "before_state": before_state,
        "after_state": get_speakable_fields(table, written) | {
            k: "***redacted***" for k in written if k not in get_speakable_fields(table, written)
        },
        "created_at": datetime.utcnow().isoformat(),
    }
    # Audit log stores a redacted after_state for governed tables so the
    # audit trail itself never becomes a second place PHI leaks from,
    # while still proving *that* a write happened and *what shape* it had.
    supabase.table(prefixed_table("audit_log")).insert(audit_entry).execute()

    logger.info(
        "write_with_audit_complete",
        table=table,
        entity_id=audit_entry["entity_id"],
        action=action.value,
        agent_action=agent_action,
    )

    return written


async def read_governed(table: str, filters: dict[str, Any]) -> Optional[dict[str, Any]]:
    """
    Read a single row from a governed table. Returns the FULL record for
    internal agent logic (e.g. identity_match comparison happens in Python,
    never by asking the LLM to recite the DOB back). Callers must run
    get_speakable_fields() before passing anything from this result into
    a TTS prompt. This function itself does not filter, by design, since
    identity verification legitimately needs the real date_of_birth.
    """
    query = supabase.table(prefixed_table(table)).select("*")
    for field, value in filters.items():
        query = query.eq(field, value)
    result = query.limit(1).execute()
    return result.data[0] if result.data else None
