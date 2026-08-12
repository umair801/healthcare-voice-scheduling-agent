"""
Speech-to-text over OpenAI's transcription API.

Twilio Media Streams delivers raw 8kHz mu-law frames. Whisper's API wants
a container format (wav/mp3/etc), not raw mu-law, so incoming frames are
decoded to 16-bit PCM and wrapped in a minimal WAV header before the API
call. This conversion is pure and unit-testable (test_stt_client.py);
the actual API call is not covered by unit tests here since it requires
a live key, consistent with elevenlabs_client.verify_voices_configured
elsewhere in this project.
"""
import audioop
import io
import wave
import structlog

from openai import AsyncOpenAI
from core.config import get_settings
from core.enums import Language
from core.language_detection import parse_detected_language

logger = structlog.get_logger()
settings = get_settings()

SAMPLE_RATE_HZ = 8000
SAMPLE_WIDTH_BYTES = 2  # 16-bit PCM after mu-law decode


def mulaw_frames_to_wav(mulaw_bytes: bytes) -> bytes:
    """
    Pure conversion: concatenated raw mu-law bytes (as buffered by
    integrations/twilio_media_stream.py during LISTENING) -> a valid
    mono 8kHz 16-bit WAV file in memory. No network, fully testable.
    """
    pcm16 = audioop.ulaw2lin(mulaw_bytes, SAMPLE_WIDTH_BYTES)

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(SAMPLE_WIDTH_BYTES)
        wav_file.setframerate(SAMPLE_RATE_HZ)
        wav_file.writeframes(pcm16)

    return buffer.getvalue()


class STTClient:
    def __init__(self) -> None:
        self._client = AsyncOpenAI(api_key=settings.openai_api_key)

    async def transcribe(self, mulaw_bytes: bytes, language: Language) -> str:
        if not mulaw_bytes:
            return ""

        wav_bytes = mulaw_frames_to_wav(mulaw_bytes)

        response = await self._client.audio.transcriptions.create(
            model="whisper-1",
            file=("caller_turn.wav", wav_bytes, "audio/wav"),
            language=language.value,
        )

        transcript = (response.text or "").strip()
        logger.info(
            "stt_transcription_complete",
            language=language.value,
            transcript_length=len(transcript),
        )
        return transcript

    async def transcribe_and_detect_language(self, mulaw_bytes: bytes) -> tuple[str, Language]:
        """
        Used only for the caller's first turn, when language is not yet
        known (see agents/conversation_agent.py and Phase 4's routing in
        integrations/twilio_media_stream.py). No `language` parameter is
        passed to Whisper, so it auto-detects from the audio itself
        rather than us guessing; verbose_json is requested so the
        response carries the detected language alongside the transcript,
        in a single API call rather than two.
        """
        if not mulaw_bytes:
            return "", Language.ENGLISH

        wav_bytes = mulaw_frames_to_wav(mulaw_bytes)

        response = await self._client.audio.transcriptions.create(
            model="whisper-1",
            file=("caller_turn.wav", wav_bytes, "audio/wav"),
            response_format="verbose_json",
        )

        transcript = (getattr(response, "text", "") or "").strip()
        detected_raw = getattr(response, "language", "") or ""
        detected_language = parse_detected_language(detected_raw)

        logger.info(
            "stt_transcription_with_detection_complete",
            detected_language_raw=detected_raw,
            detected_language=detected_language.value,
            transcript_length=len(transcript),
        )
        return transcript, detected_language


# Singleton instance
stt_client = STTClient()
