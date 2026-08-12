from core.enums import Language
from core.language_detection import parse_detected_language


def test_english_variants():
    assert parse_detected_language("english") == Language.ENGLISH
    assert parse_detected_language("English") == Language.ENGLISH
    assert parse_detected_language("en") == Language.ENGLISH
    assert parse_detected_language("  EN  ") == Language.ENGLISH


def test_spanish_variants():
    assert parse_detected_language("spanish") == Language.SPANISH
    assert parse_detected_language("Spanish") == Language.SPANISH
    assert parse_detected_language("es") == Language.SPANISH
    assert parse_detected_language("español") == Language.SPANISH
    assert parse_detected_language("espanol") == Language.SPANISH


def test_unrecognized_defaults_to_english():
    """
    A third language (or a garbled/empty Whisper response) must not
    propagate an unhandled value into a TTS call with no matching voice
    ID -- default to English rather than raising.
    """
    assert parse_detected_language("french") == Language.ENGLISH
    assert parse_detected_language("") == Language.ENGLISH
    assert parse_detected_language(None) == Language.ENGLISH
