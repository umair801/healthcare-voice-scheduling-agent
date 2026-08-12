import httpx
import structlog
from typing import AsyncGenerator
from tenacity import retry, stop_after_attempt, wait_exponential

from core.config import get_settings
from core.enums import Language

logger = structlog.get_logger()
settings = get_settings()

ELEVENLABS_BASE_URL = "https://api.elevenlabs.io/v1"


# Voice settings tuned for a clinic scheduling receptionist: slightly
# higher stability than a sales voice, low style exaggeration, calm pacing.
VOICE_SETTINGS = {
    Language.ENGLISH: {
        "stability": 0.60,
        "similarity_boost": 0.80,
        "style": 0.15,
        "use_speaker_boost": True,
    },
    Language.SPANISH: {
        "stability": 0.62,
        "similarity_boost": 0.82,
        "style": 0.15,
        "use_speaker_boost": True,
    },
}

# Low-latency conversational model, required for barge-in to feel responsive
CONVERSATIONAL_MODEL = "eleven_turbo_v2_5"
HIGH_QUALITY_MODEL = "eleven_multilingual_v2"

# Twilio Media Streams expects 8kHz mu-law. Requesting this output format
# directly from ElevenLabs avoids a transcoding step in the hot path
# between "agent decided to speak" and "caller hears audio."
TWILIO_OUTPUT_FORMAT = "ulaw_8000"


class ElevenLabsClient:
    def __init__(self) -> None:
        self.api_key: str = settings.elevenlabs_api_key
        self.voice_id_en: str = settings.elevenlabs_voice_id_en
        self.voice_id_es: str = settings.elevenlabs_voice_id_es
        self.headers: dict = {
            "xi-api-key": self.api_key,
            "Content-Type": "application/json",
        }

    def get_voice_id(self, language: Language) -> str:
        if language == Language.SPANISH:
            return self.voice_id_es
        return self.voice_id_en

    def get_voice_settings(self, language: Language) -> dict:
        return VOICE_SETTINGS.get(language, VOICE_SETTINGS[Language.ENGLISH])

    # ------------------------------------------------------------------
    # Text-to-speech: standard (returns full audio bytes, used for
    # pre-recorded prompts, not for the live conversational hot path)
    # ------------------------------------------------------------------

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=8),
    )
    async def synthesize(
        self,
        text: str,
        language: Language = Language.ENGLISH,
        high_quality: bool = False,
    ) -> bytes:
        voice_id = self.get_voice_id(language)
        model = HIGH_QUALITY_MODEL if high_quality else CONVERSATIONAL_MODEL

        payload = {
            "text": text,
            "model_id": model,
            "voice_settings": self.get_voice_settings(language),
        }

        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{ELEVENLABS_BASE_URL}/text-to-speech/{voice_id}",
                headers=self.headers,
                json=payload,
                timeout=30.0,
            )
            response.raise_for_status()
            logger.info(
                "elevenlabs_synthesize_complete",
                language=language,
                voice_id=voice_id,
                text_length=len(text),
            )
            return response.content

    # ------------------------------------------------------------------
    # Text-to-speech: streaming, mu-law 8kHz for direct Twilio playback.
    #
    # This generator is what integrations/twilio_media_stream.py wraps
    # in an asyncio.Task so it can be cancelled mid-stream on barge-in.
    # Cancelling the task closes the underlying httpx stream (the
    # `async with client.stream(...)` context manager's __aexit__ runs
    # on CancelledError), so no extra cleanup call is required here --
    # the caller in twilio_media_stream.py just calls task.cancel().
    # ------------------------------------------------------------------

    async def synthesize_stream(
        self,
        text: str,
        language: Language = Language.ENGLISH,
    ) -> AsyncGenerator[bytes, None]:
        voice_id = self.get_voice_id(language)

        payload = {
            "text": text,
            "model_id": CONVERSATIONAL_MODEL,
            "voice_settings": self.get_voice_settings(language),
            "output_format": TWILIO_OUTPUT_FORMAT,
        }

        async with httpx.AsyncClient(timeout=60.0) as client:
            async with client.stream(
                "POST",
                f"{ELEVENLABS_BASE_URL}/text-to-speech/{voice_id}/stream",
                headers=self.headers,
                params={"output_format": TWILIO_OUTPUT_FORMAT},
                json=payload,
            ) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(chunk_size=1024):
                    if chunk:
                        yield chunk

        logger.info(
            "elevenlabs_stream_complete",
            language=language,
            voice_id=voice_id,
        )

    # ------------------------------------------------------------------
    # Voice profile helpers
    # ------------------------------------------------------------------

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=8),
    )
    async def get_voice(self, voice_id: str) -> dict:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{ELEVENLABS_BASE_URL}/voices/{voice_id}",
                headers=self.headers,
                timeout=10.0,
            )
            response.raise_for_status()
            data = response.json()
            logger.info("elevenlabs_voice_fetched", voice_id=voice_id)
            return data

    async def verify_voices_configured(self) -> dict:
        """Confirm both English and Spanish voice IDs resolve. Call at startup."""
        results = {}
        for language, voice_id in [
            (Language.ENGLISH, self.voice_id_en),
            (Language.SPANISH, self.voice_id_es),
        ]:
            try:
                voice_data = await self.get_voice(voice_id)
                results[language] = {
                    "status": "ok",
                    "name": voice_data.get("name"),
                    "voice_id": voice_id,
                }
            except Exception as e:
                results[language] = {
                    "status": "error",
                    "voice_id": voice_id,
                    "error": str(e),
                }
                logger.error(
                    "elevenlabs_voice_verification_failed",
                    language=language,
                    voice_id=voice_id,
                    error=str(e),
                )
        return results


# Singleton instance
elevenlabs_client = ElevenLabsClient()
