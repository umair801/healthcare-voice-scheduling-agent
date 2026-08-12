"""
Phase 6: integrations/twilio_media_stream.py handling of no-speech
timeout, garbled/unclear STT output, and the non-escalation call-end
(hangup) path, using a fake WebSocket and monkeypatched STT/TTS/Twilio
clients -- no live audio, no network.
"""
import audioop
import base64
import json
import pytest

from fastapi import WebSocketDisconnect

from core.enums import Language, TurnState
import integrations.twilio_media_stream as media_stream_module
from integrations.twilio_media_stream import MediaStreamSession


FRAME_SAMPLES = 160  # 20ms @ 8kHz


def _silent_mulaw_payload() -> str:
    pcm_silence = b"\x00\x00" * FRAME_SAMPLES
    mulaw = audioop.lin2ulaw(pcm_silence, 2)
    return base64.b64encode(mulaw).decode("ascii")


class FakeWebSocket:
    def __init__(self, incoming_events: list[dict]):
        self._incoming = incoming_events
        self._idx = 0
        self.sent: list[dict] = []
        self.closed = False

    async def receive_text(self) -> str:
        if self.closed or self._idx >= len(self._incoming):
            raise WebSocketDisconnect()
        msg = self._incoming[self._idx]
        self._idx += 1
        return json.dumps(msg)

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))

    async def close(self) -> None:
        self.closed = True


async def _fake_synthesize_stream(text, language):
    yield b"\x00\x01\x02\x03"


def _events_with_one_caller_turn() -> list[dict]:
    events = [
        {
            "event": "start",
            "start": {"streamSid": "MZ1", "customParameters": {"fromNumber": "+15125550100", "callSid": "CA1"}},
        },
    ]
    for _ in range(45):
        events.append({"event": "media", "media": {"payload": _silent_mulaw_payload()}})
    return events


# ------------------------------------------------------------------
# Unclear / garbled audio
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_empty_stt_transcript_routes_to_on_no_input_not_on_caller_utterance(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "", Language.ENGLISH  # STT ran, detected a language, but no usable text

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    caller_utterance_calls = []
    no_input_calls = []

    async def _on_caller_utterance(transcript):
        caller_utterance_calls.append(transcript)
        return "should not be reached"

    async def _on_no_input(reason):
        no_input_calls.append(reason)
        return "Sorry, I didn't quite catch that. Could you say that again?"

    ws = FakeWebSocket(_events_with_one_caller_turn())
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-p6-1",
        on_caller_utterance=_on_caller_utterance,
        on_no_input=_on_no_input,
    )

    await session.run()

    assert caller_utterance_calls == [], "Empty transcript must never reach on_caller_utterance"
    assert no_input_calls == ["unclear"]


@pytest.mark.asyncio
async def test_whitespace_only_stt_transcript_is_treated_as_unclear(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "   ", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    no_input_calls = []

    async def _on_no_input(reason):
        no_input_calls.append(reason)
        return "ok"

    ws = FakeWebSocket(_events_with_one_caller_turn())
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-p6-2",
        on_caller_utterance=None,
        on_no_input=_on_no_input,
    )

    await session.run()

    assert no_input_calls == ["unclear"]


@pytest.mark.asyncio
async def test_real_transcript_still_goes_to_on_caller_utterance_not_on_no_input(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "I'd like to book an appointment", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    caller_utterance_calls = []
    no_input_calls = []

    async def _on_caller_utterance(transcript):
        caller_utterance_calls.append(transcript)
        return "ok"

    async def _on_no_input(reason):
        no_input_calls.append(reason)
        return "should not be reached"

    ws = FakeWebSocket(_events_with_one_caller_turn())
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-p6-3",
        on_caller_utterance=_on_caller_utterance,
        on_no_input=_on_no_input,
    )

    await session.run()

    assert caller_utterance_calls == ["I'd like to book an appointment"]
    assert no_input_calls == []


# ------------------------------------------------------------------
# Silence timeout (direct handler test -- bypasses the real asyncio.sleep
# watchdog timer, which is simple scaffolding already covered by the
# arm/cancel unit coverage implicit in the barge-in tests; this tests
# the actual state-machine and callback wiring _handle_no_speech_timeout
# performs once it fires).
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_silence_timeout_transitions_via_silence_timeout_event_and_reprompts(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    no_input_calls = []

    async def _on_no_input(reason):
        no_input_calls.append(reason)
        return "Sorry, I didn't hear anything. How can I help you today?"

    ws = FakeWebSocket([])
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-p6-4",
        on_no_input=_on_no_input,
    )
    # Simulate the state the machine would be in after the initial
    # greeting finished and the watchdog was armed. stream_sid is
    # normally set from Twilio's "start" event; set it directly here
    # since this test calls the handler without going through run().
    session.turn_machine.state = TurnState.LISTENING
    session.stream_sid = "MZ_test"

    await session._handle_no_speech_timeout()

    assert no_input_calls == ["silence"]
    assert session.turn_machine.state == TurnState.LISTENING  # PROCESSING_COMPLETE -> SPEAKING -> back to LISTENING
    media_events_sent = [e for e in ws.sent if e["event"] == "media"]
    assert len(media_events_sent) >= 1


@pytest.mark.asyncio
async def test_silence_timeout_clears_stale_buffered_audio(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _on_no_input(reason):
        return "ok"

    ws = FakeWebSocket([])
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-p6-5",
        on_no_input=_on_no_input,
    )
    session.turn_machine.state = TurnState.LISTENING
    session._caller_audio_buffer = [b"\x00\x00" * 10]  # stale silent frames from before the timeout

    await session._handle_no_speech_timeout()

    assert session._caller_audio_buffer == []


# ------------------------------------------------------------------
# Non-escalation call end (wrong-number hangup)
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_call_end_check_closes_websocket_without_transfer(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "wrong number", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    transfer_calls = []
    monkeypatch.setattr(
        media_stream_module.twilio_rest_client, "transfer_call", lambda *a, **k: transfer_calls.append(a)
    )

    async def _on_caller_utterance(transcript):
        return "I'm sorry for the mix-up. Have a good day."

    ws = FakeWebSocket(_events_with_one_caller_turn())
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-p6-6",
        on_caller_utterance=_on_caller_utterance,
        on_escalation_check=lambda: None,
        on_call_end_check=lambda: True,
    )

    await session.run()

    assert transfer_calls == [], "Wrong-number hangup must never go through the human-transfer path"
    assert session._call_ended is True
    assert session._transferred is False
    assert ws.closed is True


@pytest.mark.asyncio
async def test_call_end_check_returning_false_does_not_close(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "I'd like an appointment", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    async def _on_caller_utterance(transcript):
        return "ok"

    ws = FakeWebSocket(_events_with_one_caller_turn())
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-p6-7",
        on_caller_utterance=_on_caller_utterance,
        on_call_end_check=lambda: False,
    )

    await session.run()

    assert session._call_ended is False
    assert ws.closed is False


@pytest.mark.asyncio
async def test_escalation_takes_priority_over_call_end_when_both_would_fire(monkeypatch):
    # Contrived: an escalation should never be silently downgraded to a
    # plain hangup even if a call-end check would also have fired.
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "chest pain", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    from core.enums import EscalationReason

    transfer_calls = []
    monkeypatch.setattr(
        media_stream_module.twilio_rest_client, "transfer_call", lambda *a, **k: transfer_calls.append(a)
    )

    async def _on_caller_utterance(transcript):
        return "connecting you now"

    ws = FakeWebSocket(_events_with_one_caller_turn())
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-p6-8",
        on_caller_utterance=_on_caller_utterance,
        on_escalation_check=lambda: EscalationReason.URGENT_SYMPTOM,
        on_call_end_check=lambda: True,
    )

    await session.run()

    assert transfer_calls == [("CA1", EscalationReason.URGENT_SYMPTOM)]
    assert session._transferred is True
    assert session._call_ended is False, "Escalation branch should short-circuit before the call-end check"
