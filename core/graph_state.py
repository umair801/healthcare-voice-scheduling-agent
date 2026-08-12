"""
Per-call conversational state, distinct from TurnStateMachine (which
tracks audio-level turn-taking: who has the floor right now). This
tracks conversation-level progress: has the caller been identified,
is there a pending appointment awaiting confirmation, etc.

One instance lives inside agents/conversation_agent.py's
ConversationAgent, itself held by the MediaStreamSession for the
duration of a call.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from core.enums import Language, CallerType, EscalationReason
from core.models import Patient


@dataclass
class PendingAppointment:
    """
    An appointment that has been proposed to the caller but not yet
    written to the EHR. Nothing in here touches core/database.py until
    the caller explicitly confirms -- see agents/conversation_agent.py
    _handle_confirmation_turn.
    """
    provider_id: str
    provider_name: str
    start_time: datetime
    end_time: datetime
    idempotency_key: str


# Stages are conversation-level, not the six audio-level TurnStates.
# One caller "turn" (one pass through TurnState LISTENING -> PROCESSING)
# can move the stage forward by at most one step.
STAGE_GREETING = "greeting"
STAGE_IDENTITY = "identity"
STAGE_AWAITING_CONFIRMATION = "awaiting_confirmation"
STAGE_BOOKED = "booked"
STAGE_ESCALATED = "escalated"
# Terminal, like STAGE_ESCALATED, but ends in a hangup rather than a
# transfer -- there is no human staff action needed for a caller who
# dialed the wrong number. See core/wrong_number.py and Phase 6.
STAGE_WRONG_NUMBER = "wrong_number"


@dataclass
class CallGraphState:
    call_session_id: str
    phone_number: str
    language: Language = Language.ENGLISH
    stage: str = STAGE_GREETING

    patient: Optional[Patient] = None
    caller_type: CallerType = CallerType.UNKNOWN
    identity_attempts: int = 0

    pending_appointment: Optional[PendingAppointment] = None
    escalation_reason: Optional[EscalationReason] = None

    # Phase 6: consecutive turns with no usable caller input -- either a
    # no-speech watchdog timeout (silence) or STT returning an empty/
    # unusable transcript despite VAD detecting speech (garbled audio).
    # Reset to 0 the moment a turn produces real, actionable transcript.
    # See agents/conversation_agent.py handle_no_input.
    consecutive_no_input_count: int = 0
