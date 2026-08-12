"""
Maps whatever language identifier Whisper's verbose_json response returns
(observed as a full English language name, e.g. "english" / "spanish";
API behavior here isn't contractually guaranteed to stay a name vs an
ISO code, so this also accepts 2-letter codes) into our two-value
Language enum. Pure function, no I/O -- see
integrations/stt_client.transcribe_and_detect_language for the caller.

Anything unrecognized defaults to English. This project only ever offers
English or Spanish voices/prompts (see integrations/elevenlabs_client.py),
so a caller speaking a third language still gets a coherent (if
mismatched) English experience rather than an unhandled enum value
propagating into a TTS call with no matching voice ID.
"""
from core.enums import Language

_LANGUAGE_ALIASES: dict[str, Language] = {
    "english": Language.ENGLISH,
    "en": Language.ENGLISH,
    "spanish": Language.SPANISH,
    "es": Language.SPANISH,
    "espanol": Language.SPANISH,
    "español": Language.SPANISH,
}


def parse_detected_language(raw: str) -> Language:
    if not raw:
        return Language.ENGLISH
    key = raw.strip().lower()
    return _LANGUAGE_ALIASES.get(key, Language.ENGLISH)
