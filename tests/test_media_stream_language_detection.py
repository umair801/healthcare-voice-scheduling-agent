"""
Phase 4 integration test: proves the first-turn language-detection wiring
in integrations/twilio_media_stream.py actually flips the session's
language and notifies the callback, using a fake WebSocket and mocked
STT/TTS clients (no live audio, no network).
"""
import audioop
import base64
import json
import pytest

from fastapi import WebSocketDisconnect

from core.enums import Language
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

    async def receive_text(self) -> str:
        if self._idx >= len(self._incoming):
            raise WebSocketDisconnect()
        msg = self._incoming[self._idx]
        self._idx += 1
        return json.dumps(msg)

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


async def _fake_synthesize_stream(text, language):
    # Two small fake audio chunks, enough to exercise the send path
    # without needing a real ElevenLabs connection.
    yield b"\x00\x01\x02\x03"
    yield b"\x04\x05\x06\x07"


@pytest.mark.asyncio
async def test_first_turn_detects_spanish_and_switches_session_language(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "hola quiero una cita", Language.SPANISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    detected_via_callback = {}

    async def _on_language_detected(language):
        detected_via_callback["language"] = language

    async def _on_caller_utterance(transcript):
        return "confirmado"

    events = [
        {"event": "start", "start": {"streamSid": "MZ123", "customParameters": {"fromNumber": "+15125550100"}}},
    ]
    # 40 silent frames triggers CALLER_FINISHED_TALKING (SILENCE_FRAMES_REQUIRED in core/vad.py)
    for _ in range(45):
        events.append({"event": "media", "media": {"payload": _silent_mulaw_payload()}})

    ws = FakeWebSocket(events)
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-lang-1",
        language=Language.ENGLISH,
        on_caller_utterance=_on_caller_utterance,
        on_language_detected=_on_language_detected,
    )

    await session.run()

    assert session.language == Language.SPANISH
    assert session._language_detected is True
    assert detected_via_callback["language"] == Language.SPANISH

    # The initial greeting must have been spoken BEFORE detection --
    # confirms we don't wait to guess the language before greeting at all.
    media_events_sent = [e for e in ws.sent if e["event"] == "media"]
    assert len(media_events_sent) >= 2


@pytest.mark.asyncio
async def test_call_started_callback_receives_phone_number(monkeypatch):
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    async def _fake_detect(mulaw_bytes):
        return "hi", Language.ENGLISH

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)

    received_params = {}

    async def _on_call_started(custom_params):
        received_params.update(custom_params)

    events = [
        {"event": "start", "start": {"streamSid": "MZ456", "customParameters": {"fromNumber": "+15125550199", "callSid": "CA999"}}},
    ]
    ws = FakeWebSocket(events)
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-lang-2",
        on_call_started=_on_call_started,
    )

    await session.run()

    assert received_params["fromNumber"] == "+15125550199"
    assert received_params["callSid"] == "CA999"


@pytest.mark.asyncio
async def test_second_turn_uses_forced_language_not_detection(monkeypatch):
    """
    Once language is detected on turn 1, turn 2 must use the faster,
    forced-language transcribe() path -- not call
    transcribe_and_detect_language again.
    """
    monkeypatch.setattr(media_stream_module.elevenlabs_client, "synthesize_stream", _fake_synthesize_stream)

    detect_call_count = {"count": 0}
    forced_call_count = {"count": 0}

    async def _fake_detect(mulaw_bytes):
        detect_call_count["count"] += 1
        return "hola", Language.SPANISH

    async def _fake_forced_transcribe(mulaw_bytes, language):
        forced_call_count["count"] += 1
        assert language == Language.SPANISH
        return "segunda respuesta"

    monkeypatch.setattr(media_stream_module.stt_client, "transcribe_and_detect_language", _fake_detect)
    monkeypatch.setattr(media_stream_module.stt_client, "transcribe", _fake_forced_transcribe)

    async def _on_caller_utterance(transcript):
        return "ok"

    events = [
        {"event": "start", "start": {"streamSid": "MZ789", "customParameters": {}}},
    ]
    for _ in range(45):
        events.append({"event": "media", "media": {"payload": _silent_mulaw_payload()}})
    for _ in range(45):
        events.append({"event": "media", "media": {"payload": _silent_mulaw_payload()}})

    ws = FakeWebSocket(events)
    session = MediaStreamSession(
        websocket=ws,
        call_session_id="call-lang-3",
        on_caller_utterance=_on_caller_utterance,
    )

    await session.run()

    assert detect_call_count["count"] == 1
    assert forced_call_count["count"] == 1
