"""
Phase 5: proves integrations/twilio_media_stream.py actually transfers a
live call when on_escalation_check reports an escalation, using a fake
WebSocket and a monkeypatched Twilio REST client (no live audio, no
network, no real Twilio credentials needed).
"""
import audioop
import base64
import json
import pytest

from fastapi import WebSocketDisconnect

from core.enums import Language, EscalationReason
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


def _events_with_one_caller_turn(call_sid: str = "CA999") -> list[dict]:
    events = [
        {
            "event": "start",
            "start": {
                "streamSid": "MZ123",
                "customParameters": {"fromNumber": "+15125550100", "callSid": call_sid},
            },
        },
    ]
    for _ in range(45):
        events.append({"event": "media", "media": {"payload": _silent_mulaw_payload()}})
    return events


@pytest.mark.asyncio
async def test_escalation_transfers_call_and_closes_websocket(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "chest pain", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    transfer_calls = []

    def _fake_transfer_call(call_sid, reason):
        transfer_calls.append((call_sid, reason))

    monkeypatch.setattr(media_stream_module.twilio_rest_client, "transfer_call", _fake_transfer_call)

    async def _on_caller_utterance(transcript):
        return "I want to get you to someone who can help right away. Connecting you now."

    def _on_escalation_check():
        return EscalationReason.URGENT_SYMPTOM

    ws = FakeWebSocket(_events_with_one_caller_turn(call_sid="CA999"))
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-esc-1",
        on_caller_utterance=_on_caller_utterance,
        on_escalation_check=_on_escalation_check,
    )

    await session.run()

    assert transfer_calls == [("CA999", EscalationReason.URGENT_SYMPTOM)]
    assert session._transferred is True
    assert ws.closed is True
    # Regression: speak() rearms the no-speech watchdog on its way out
    # (see MediaStreamSession.speak), including for the escalation reply
    # itself. If _handle_escalation_if_needed doesn't cancel that timer
    # before closing the socket, it fires ~6s later against an already-
    # closed WebSocket and raises an unretrieved RuntimeError. Asserting
    # the watchdog is cleared here is what actually catches that bug.
    assert session._no_speech_watchdog is None


@pytest.mark.asyncio
async def test_no_escalation_check_configured_never_transfers(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "hi", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    transfer_calls = []
    monkeypatch.setattr(
        media_stream_module.twilio_rest_client, "transfer_call", lambda *a, **k: transfer_calls.append(a)
    )

    async def _on_caller_utterance(transcript):
        return "ok"

    ws = FakeWebSocket(_events_with_one_caller_turn())
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-esc-2",
        on_caller_utterance=_on_caller_utterance,
        # on_escalation_check intentionally omitted
    )

    await session.run()

    assert transfer_calls == []
    assert session._transferred is False


@pytest.mark.asyncio
async def test_escalation_check_returning_none_does_not_transfer(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "hi", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    transfer_calls = []
    monkeypatch.setattr(
        media_stream_module.twilio_rest_client, "transfer_call", lambda *a, **k: transfer_calls.append(a)
    )

    async def _on_caller_utterance(transcript):
        return "ok"

    ws = FakeWebSocket(_events_with_one_caller_turn())
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-esc-3",
        on_caller_utterance=_on_caller_utterance,
        on_escalation_check=lambda: None,
    )

    await session.run()

    assert transfer_calls == []
    assert session._transferred is False


@pytest.mark.asyncio
async def test_missing_call_sid_logs_and_does_not_crash(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "chest pain", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    transfer_calls = []
    monkeypatch.setattr(
        media_stream_module.twilio_rest_client, "transfer_call", lambda *a, **k: transfer_calls.append(a)
    )

    async def _on_caller_utterance(transcript):
        return "connecting you now"

    # No callSid in customParameters this time.
    events = [
        {"event": "start", "start": {"streamSid": "MZ111", "customParameters": {"fromNumber": "+15125550100"}}},
    ]
    for _ in range(45):
        events.append({"event": "media", "media": {"payload": _silent_mulaw_payload()}})

    ws = FakeWebSocket(events)
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-esc-4",
        on_caller_utterance=_on_caller_utterance,
        on_escalation_check=lambda: EscalationReason.URGENT_SYMPTOM,
    )

    await session.run()

    assert transfer_calls == [], "Must not attempt a transfer with no call_sid to transfer"
    assert session._transferred is False
    assert ws.closed is False
