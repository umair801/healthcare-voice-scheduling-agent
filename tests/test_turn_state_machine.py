"""
Phase 2 tests: turn-taking / barge-in state machine.

Pure logic tests, no Twilio/ElevenLabs/network required. These prove the
exact transition sequence claimed in the README diagram:

    idle -> speaking -> interrupted -> listening -> processing -> speaking

and that an out-of-order event (e.g. trying to process a caller turn while
still idle) is rejected loudly rather than silently ignored.
"""
import pytest

from core.enums import TurnState, TurnEvent
from core.turn_state_machine import TurnStateMachine, InvalidTurnTransition


def test_idle_to_speaking():
    machine = TurnStateMachine("call-1")
    assert machine.state == TurnState.IDLE

    machine.handle(TurnEvent.AGENT_STARTED_SPEAKING)
    assert machine.state == TurnState.SPEAKING


def test_barge_in_interrupts_mid_speech():
    """
    The core requirement from the job post: the agent must stop speaking
    mid-sentence when the caller starts talking, not finish its sentence
    first. This test proves the state machine transitions to INTERRUPTED
    the instant CALLER_STARTED_TALKING fires while SPEAKING, with no
    intermediate "finish current sentence" state possible.
    """
    machine = TurnStateMachine("call-2")
    machine.handle(TurnEvent.AGENT_STARTED_SPEAKING)
    assert machine.state == TurnState.SPEAKING

    machine.handle(TurnEvent.CALLER_STARTED_TALKING)
    assert machine.state == TurnState.INTERRUPTED
    assert machine.must_stop_tts() is True


def test_barge_in_can_interrupt_during_processing_too():
    """
    Caller can also barge in while the agent is still 'thinking'
    (processing the previous turn, before TTS has started). This matters
    because with an LLM in the loop, processing latency is nonzero and a
    caller who starts talking during that gap must still be heard, not
    ignored until the agent's queued response starts playing.
    """
    machine = TurnStateMachine("call-3")
    machine.handle(TurnEvent.AGENT_STARTED_SPEAKING)
    machine.handle(TurnEvent.AGENT_FINISHED_SPEAKING)
    machine.handle(TurnEvent.CALLER_FINISHED_TALKING)
    assert machine.state == TurnState.PROCESSING

    machine.handle(TurnEvent.CALLER_STARTED_TALKING)
    assert machine.state == TurnState.INTERRUPTED


def test_full_round_trip_matches_readme_diagram():
    machine = TurnStateMachine("call-4")
    sequence = [
        (TurnEvent.AGENT_STARTED_SPEAKING, TurnState.SPEAKING),
        (TurnEvent.CALLER_STARTED_TALKING, TurnState.INTERRUPTED),
        (TurnEvent.INTERRUPT_HANDLED, TurnState.LISTENING),
        (TurnEvent.CALLER_FINISHED_TALKING, TurnState.PROCESSING),
        (TurnEvent.PROCESSING_COMPLETE, TurnState.SPEAKING),
    ]
    for event, expected_state in sequence:
        machine.handle(event)
        assert machine.state == expected_state

    assert len(machine.history) == 5
    assert machine.history[0].state_before == TurnState.IDLE
    assert machine.history[-1].state_after == TurnState.SPEAKING


def test_invalid_transition_raises_not_silently_ignored():
    machine = TurnStateMachine("call-5")
    # Cannot go straight from IDLE to PROCESSING; there's no caller
    # utterance to process yet. This must raise, not silently no-op,
    # because a silent no-op here would mean the agent graph gets
    # invoked with no transcript.
    with pytest.raises(InvalidTurnTransition):
        machine.handle(TurnEvent.CALLER_FINISHED_TALKING)


def test_silence_timeout_also_reaches_processing():
    """Caller never speaks after the agent's prompt; the no-speech
    watchdog (integrations/twilio_media_stream.py) fires SILENCE_TIMEOUT
    rather than CALLER_FINISHED_TALKING, but lands in the same PROCESSING
    state so the re-prompt logic (Phase 6) is just another agent reply."""
    machine = TurnStateMachine("call-6")
    machine.handle(TurnEvent.AGENT_STARTED_SPEAKING)
    machine.handle(TurnEvent.AGENT_FINISHED_SPEAKING)
    assert machine.state == TurnState.LISTENING

    machine.handle(TurnEvent.SILENCE_TIMEOUT)
    assert machine.state == TurnState.PROCESSING


def test_error_from_speaking_recovers_to_listening():
    machine = TurnStateMachine("call-7")
    machine.handle(TurnEvent.AGENT_STARTED_SPEAKING)
    machine.handle(TurnEvent.ERROR)
    assert machine.state == TurnState.LISTENING
