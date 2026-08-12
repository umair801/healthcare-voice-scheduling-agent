"""
Outbound appointment-reminder calling (Phase 5).

Design note on "local time": the calling-window check applies to the call
RECIPIENT's local time. A full production system would look this up per
patient (from a stored address or a dedicated timezone field), converted
to an IANA zone. This project's EHR-pattern schema does not currently
store a patient timezone (see core/models.py Patient), so as a documented
simplification this module uses the single clinic-wide
settings.clinic_timezone for the calling-window check instead of a real
per-patient lookup. This is called out explicitly in the Phase 7 "Failure
Modes Handled" section: a clinic whose patient panel spans multiple time
zones would need a real per-patient timezone field before this goes to
production.

This module does not decide WHEN to run -- that's a deployment-level
scheduling concern (e.g. a daily Railway cron job would call
find_appointments_needing_reminder() below, then place_reminder_call()
once per result). Keeping "what to call" and "how to place one call
safely" as separate, independently testable functions rather than one
script.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional
import structlog

from core.config import get_settings
from core.calling_window import is_within_calling_window
from core.enums import ReminderCallOutcome
from core.database import supabase, prefixed_table
from integrations.twilio_rest_client import twilio_rest_client

logger = structlog.get_logger()
settings = get_settings()

# Appointments starting between REMINDER_LEAD_HOURS_MIN and
# REMINDER_LEAD_HOURS_MAX from "now" are considered due for a reminder
# call. A window, not a single instant, so a daily job run doesn't miss
# appointments that fall between two consecutive runs.
REMINDER_LEAD_HOURS_MIN = 20
REMINDER_LEAD_HOURS_MAX = 28


class OutboundReminderCaller:
    async def find_appointments_needing_reminder(self, now: Optional[datetime] = None) -> list[dict]:
        now = now or datetime.now(timezone.utc)
        window_start = now + timedelta(hours=REMINDER_LEAD_HOURS_MIN)
        window_end = now + timedelta(hours=REMINDER_LEAD_HOURS_MAX)

        result = (
            supabase.table(prefixed_table("appointments"))
            .select("*")
            .eq("status", "confirmed")
            .gte("start_time", window_start.isoformat())
            .lt("start_time", window_end.isoformat())
            .execute()
        )
        return result.data or []

    def place_reminder_call(
        self,
        patient_phone_number: str,
        appointment_id: str,
        now: Optional[datetime] = None,
    ) -> dict:
        """
        The single quiet-hours choke point for outbound calling: Twilio's
        REST API is not invoked at all when outside the configured
        window, so placing a call at 2am recipient-local time is
        structurally impossible here, not just discouraged by convention.

        Returns {"outcome": ReminderCallOutcome, "call_sid": Optional[str]}.
        """
        now = now or datetime.now(timezone.utc)

        if not is_within_calling_window(
            now,
            settings.clinic_timezone,
            settings.calling_window_start_local,
            settings.calling_window_end_local,
        ):
            logger.info(
                "reminder_call_deferred_quiet_hours",
                appointment_id=appointment_id,
            )
            return {"outcome": ReminderCallOutcome.DEFERRED_QUIET_HOURS, "call_sid": None}

        twiml_url = f"{settings.base_url}/voice/reminder-call?appointment_id={appointment_id}"
        try:
            call_sid = twilio_rest_client.place_outbound_call(patient_phone_number, twiml_url)
        except Exception as e:
            logger.error("reminder_call_failed", appointment_id=appointment_id, error=str(e))
            return {"outcome": ReminderCallOutcome.FAILED, "call_sid": None}

        return {"outcome": ReminderCallOutcome.INITIATED, "call_sid": call_sid}


# Singleton instance
outbound_reminder_caller = OutboundReminderCaller()
