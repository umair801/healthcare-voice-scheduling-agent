from core.enums import Language
from core.confirmation_parser import parse_confirmation


def test_simple_yes_english():
    assert parse_confirmation("yes", Language.ENGLISH) == "yes"
    assert parse_confirmation("Yeah that's right", Language.ENGLISH) == "yes"
    assert parse_confirmation("sounds good", Language.ENGLISH) == "yes"


def test_simple_no_english():
    assert parse_confirmation("no", Language.ENGLISH) == "no"
    assert parse_confirmation("no that's not right", Language.ENGLISH) == "no"
    assert parse_confirmation("nope, cancel that", Language.ENGLISH) == "no"


def test_negative_checked_before_affirmative_to_avoid_substring_collision():
    """
    'no, that's not right' contains the word 'right', which is itself an
    affirmative keyword. If affirmatives were checked first this would
    incorrectly return 'yes'. This is the exact bug class confirmation
    parsing has to avoid, since a false 'yes' here books an appointment
    the caller explicitly rejected.
    """
    assert parse_confirmation("no, that's not right", Language.ENGLISH) == "no"
    assert parse_confirmation("that's wrong, not right at all", Language.ENGLISH) == "no"


def test_unclear_on_empty_or_unrelated_speech():
    assert parse_confirmation("", Language.ENGLISH) == "unclear"
    assert parse_confirmation("um what time was that again", Language.ENGLISH) == "unclear"
    assert parse_confirmation("can you repeat the address", Language.ENGLISH) == "unclear"


def test_spanish_yes_and_no():
    assert parse_confirmation("si", Language.SPANISH) == "yes"
    assert parse_confirmation("sí, está bien", Language.SPANISH) == "yes"
    assert parse_confirmation("no", Language.SPANISH) == "no"
    assert parse_confirmation("no es correcto", Language.SPANISH) == "no"


def test_defaults_to_unclear_not_a_guess():
    """Never silently defaults to yes or no on ambiguous input."""
    result = parse_confirmation("maybe, I'm not sure", Language.ENGLISH)
    assert result == "unclear"
