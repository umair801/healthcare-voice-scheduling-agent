"""
Turn-taking / barge-in state machine.

    idle -> speaking -> interrupted -> listening -> processing -> speaking

This is pure Python with no I/O: it holds no Twilio connection, no audio
buffer, no ElevenLabs stream. integrations/twilio_media_stream.py drives
this machine with events (VAD onset, VAD silence, TTS start/stop) and
reacts to the resulting state by calling out to Twilio/ElevenLabs. Keeping
the transition logic here, decoupled from I/O, is what makes it possible
to unit test barge-in behavior without a live phone call (see
tests/test_turn_state_machine.py).

Design intent for the six states:

- idle: call connected, nobody has spoken yet.
- speaking: agent's TTS audio is actively being streamed to the caller.
- interrupted: VAD detected caller speech while agent was speaking. This
  state exists only long enough to stop the TTS stream and flush any
  buffered audio frames that haven't reached Twilio yet -- it is not a
  place the machine lingers. On INTERRUPT_HANDLED it moves to listening.
- listening: caller has the floor. VAD is running, buffering caller audio
  for STT.
- processing: caller finished talking (VAD silence timeout), audio is
  being transcribed and the agent graph is generating a response. No
  audio streams to the caller in this state.
"""
import structlog
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from core.enums import TurnState, TurnEvent

logger = structlog.get_logger()


# ------------------------------------------------------------------
# Transition table: (current_state, event) -> next_state
#
# Any (state, event) pair not in this table is an invalid transition.
# The machine raises rather than silently ignoring it, because a missed
# transition in a voice call means dead air or talking over the caller --
# exactly the bugs this state machine exists to make impossible.
# ------------------------------------------------------------------

TRANSITIONS: dict[tuple[TurnState, TurnEvent], TurnState] = {
    (TurnState.IDLE, TurnEvent.AGENT_STARTED_SPEAKING): TurnState.SPEAKING,
    (TurnState.IDLE, TurnEvent.CALLER_STARTED_TALKING): TurnState.LISTENING,

    (TurnState.SPEAKING, TurnEvent.CALLER_STARTED_TALKING): TurnState.INTERRUPTED,
    (TurnState.SPEAKING, TurnEvent.AGENT_FINISHED_SPEAKING): TurnState.LISTENING,
    (TurnState.SPEAKING, TurnEvent.ERROR): TurnState.LISTENING,

    (TurnState.INTERRUPTED, TurnEvent.INTERRUPT_HANDLED): TurnState.LISTENING,

    (TurnState.LISTENING, TurnEvent.CALLER_FINISHED_TALKING): TurnState.PROCESSING,
    (TurnState.LISTENING, TurnEvent.SILENCE_TIMEOUT): TurnState.PROCESSING,
    (TurnState.LISTENING, TurnEvent.ERROR): TurnState.LISTENING,

    (TurnState.PROCESSING, TurnEvent.PROCESSING_COMPLETE): TurnState.SPEAKING,
    (TurnState.PROCESSING, TurnEvent.CALLER_STARTED_TALKING): TurnState.INTERRUPTED,
    (TurnState.PROCESSING, TurnEvent.ERROR): TurnState.LISTENING,
}


@dataclass
class TurnEventLogEntry:
    state_before: TurnState
    event: TurnEvent
    state_after: TurnState
    timestamp: datetime = field(default_factory=datetime.utcnow)


class InvalidTurnTransition(Exception):
    def __init__(self, state: TurnState, event: TurnEvent):
        self.state = state
        self.event = event
        super().__init__(
            f"No transition defined for event '{event.value}' in state '{state.value}'"
        )


class TurnStateMachine:
    """
    One instance per active call. integrations/twilio_media_stream.py
    holds one of these per WebSocket connection and calls .handle(event)
    as VAD and TTS events occur.
    """

    def __init__(self, call_session_id: str):
        self.call_session_id = call_session_id
        self.state: TurnState = TurnState.IDLE
        self.history: list[TurnEventLogEntry] = []

    def handle(self, event: TurnEvent) -> TurnState:
        key = (self.state, event)
        next_state = TRANSITIONS.get(key)

        if next_state is None:
            logger.error(
                "invalid_turn_transition",
                call_session_id=self.call_session_id,
                state=self.state.value,
                turn_event=event.value,
            )
            raise InvalidTurnTransition(self.state, event)

        self.history.append(
            TurnEventLogEntry(
                state_before=self.state,
                event=event,
                state_after=next_state,
            )
        )

        logger.info(
            "turn_state_transition",
            call_session_id=self.call_session_id,
            from_state=self.state.value,
            turn_event=event.value,
            to_state=next_state.value,
        )

        self.state = next_state
        return self.state

    def is_speaking(self) -> bool:
        return self.state == TurnState.SPEAKING

    def must_stop_tts(self) -> bool:
        """
        True exactly when the caller has just barged in and any in-flight
        TTS stream must be cancelled immediately -- this is the flag
        integrations/twilio_media_stream.py checks on every VAD onset
        event before deciding whether there is anything to stop.
        """
        return self.state == TurnState.INTERRUPTED
