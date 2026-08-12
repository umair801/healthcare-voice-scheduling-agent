"""
Appointment slot-finding and booking, split into a pure function
(find_next_available -- no I/O, fully unit-testable against a fake list
of existing appointments) and an async wrapper that fetches real data
from Supabase and commits through core/database.py's audited,
idempotent write path.

Confirmation-before-commit: build_pending_appointment() never writes
anything. It only produces a PendingAppointment plus the exact sentence
the agent is allowed to speak (Appointment.speakable_confirmation-style,
via speakable_offer below). commit() is the only method that touches
core/database.py, and it is only ever called after
core/confirmation_parser.parse_confirmation() has returned "yes" --
see agents/conversation_agent.py.
"""
from datetime import datetime, timedelta, time
from typing import Optional
from uuid import uuid4
import structlog

from core.enums import AuditAction
from core.models import Appointment
from core.graph_state import PendingAppointment
from core.database import supabase, write_with_audit, prefixed_table

logger = structlog.get_logger()

SLOT_MINUTES = 30
BUSINESS_START_HOUR = 9
BUSINESS_END_HOUR = 17
SEARCH_HORIZON_DAYS = 14

# Statuses that occupy a slot; cancelled/no-show appointments free it back up
BLOCKING_STATUSES = {"pending_confirmation", "confirmed", "completed"}


class AppointmentSetterAgent:
    def find_next_available(
        self,
        existing_appointments: list[dict],
        after: datetime,
        days_to_search: int = SEARCH_HORIZON_DAYS,
    ) -> Optional[tuple[datetime, datetime]]:
        """
        Pure function: walks forward from `after` in SLOT_MINUTES
        increments within business hours, skipping any slot that
        overlaps an existing appointment with a blocking status.
        existing_appointments is a list of dicts with start_time/end_time
        (ISO strings or datetimes) and status -- shaped like rows already
        filtered to a single provider by the caller.
        """
        busy_windows = []
        for appt in existing_appointments:
            if appt.get("status") not in BLOCKING_STATUSES:
                continue
            start = self._as_datetime(appt["start_time"])
            end = self._as_datetime(appt["end_time"])
            busy_windows.append((start, end))

        cursor = self._round_up_to_slot(after)
        horizon = after + timedelta(days=days_to_search)

        while cursor < horizon:
            day_start = cursor.replace(
                hour=BUSINESS_START_HOUR, minute=0, second=0, microsecond=0
            )
            day_end = cursor.replace(
                hour=BUSINESS_END_HOUR, minute=0, second=0, microsecond=0
            )

            if cursor < day_start:
                cursor = day_start
            if cursor >= day_end:
                cursor = day_start + timedelta(days=1)
                continue

            slot_end = cursor + timedelta(minutes=SLOT_MINUTES)
            if slot_end > day_end:
                cursor = day_start + timedelta(days=1)
                continue

            if not self._overlaps_any(cursor, slot_end, busy_windows):
                return (cursor, slot_end)

            cursor += timedelta(minutes=SLOT_MINUTES)

        return None

    @staticmethod
    def _as_datetime(value) -> datetime:
        if isinstance(value, datetime):
            return value
        return datetime.fromisoformat(value)

    @staticmethod
    def _round_up_to_slot(dt: datetime) -> datetime:
        discard = timedelta(
            minutes=dt.minute % SLOT_MINUTES,
            seconds=dt.second,
            microseconds=dt.microsecond,
        )
        rounded = dt - discard
        if discard:
            rounded += timedelta(minutes=SLOT_MINUTES)
        return rounded

    @staticmethod
    def _overlaps_any(
        start: datetime, end: datetime, busy_windows: list[tuple[datetime, datetime]]
    ) -> bool:
        for busy_start, busy_end in busy_windows:
            if start < busy_end and end > busy_start:
                return True
        return False

    # ------------------------------------------------------------------
    # Confirmation-before-commit
    # ------------------------------------------------------------------

    def build_pending_appointment(
        self,
        provider_id: str,
        provider_name: str,
        start_time: datetime,
        end_time: datetime,
    ) -> PendingAppointment:
        """
        Produces a proposal only. Nothing here reaches the database.
        idempotency_key is generated now (not at commit time) so that if
        the caller says "yes" and a retry/duplicate turn fires the commit
        path twice, write_with_audit's idempotency check collapses it to
        a single write rather than double-booking.
        """
        return PendingAppointment(
            provider_id=provider_id,
            provider_name=provider_name,
            start_time=start_time,
            end_time=end_time,
            idempotency_key=str(uuid4()),
        )

    def speakable_offer(self, pending: PendingAppointment) -> str:
        """
        The single sentence proposing a slot. No other appointment or
        patient data is included -- this is the "new fact being offered",
        analogous to Appointment.speakable_confirmation used at commit.
        """
        return (
            f"I have an opening with {pending.provider_name} on "
            f"{pending.start_time.strftime('%A, %B %d at %I:%M %p')}. "
            f"Would that work for you?"
        )

    def speakable_booked(self, pending: PendingAppointment) -> str:
        return (
            f"You're all set with {pending.provider_name} on "
            f"{pending.start_time.strftime('%A, %B %d at %I:%M %p')}."
        )

    # ------------------------------------------------------------------
    # Commit (only called after explicit caller confirmation)
    # ------------------------------------------------------------------

    async def fetch_existing_appointments(self, provider_id: str) -> list[dict]:
        result = (
            supabase.table(prefixed_table("appointments"))
            .select("start_time,end_time,status")
            .eq("provider_id", provider_id)
            .execute()
        )
        return result.data or []

    async def commit(
        self,
        patient_id: str,
        pending: PendingAppointment,
        call_session_id: str,
        referral_id: Optional[str] = None,
    ) -> dict:
        appointment = Appointment(
            patient_id=patient_id,
            provider_id=pending.provider_id,
            start_time=pending.start_time,
            end_time=pending.end_time,
            referral_id=referral_id,
            call_session_id=call_session_id,
            idempotency_key=pending.idempotency_key,
        )
        record = appointment.model_dump(mode="json")

        written = await write_with_audit(
            table="appointments",
            record=record,
            action=AuditAction.CREATE,
            agent_action="appointment_setter_agent.commit",
            call_session_id=call_session_id,
            idempotency_key=pending.idempotency_key,
        )

        logger.info(
            "appointment_committed",
            call_session_id=call_session_id,
            appointment_id=written.get("id"),
            provider_id=pending.provider_id,
        )
        return written


# Singleton instance
appointment_setter_agent = AppointmentSetterAgent()
