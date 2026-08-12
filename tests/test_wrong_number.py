"""
Phase 6: core/wrong_number.py keyword detection. Pure function, no I/O.
"""
from core.enums import Language
from core.wrong_number import is_wrong_number_claim


def test_wrong_number_english():
    assert is_wrong_number_claim("sorry, wrong number", Language.ENGLISH) is True


def test_wrong_number_variant_english():
    assert is_wrong_number_claim("I think I have the wrong number", Language.ENGLISH) is True


def test_dialed_wrong_number_english():
    assert is_wrong_number_claim("I dialed the wrong number", Language.ENGLISH) is True


def test_wrong_number_spanish():
    assert is_wrong_number_claim("numero equivocado", Language.SPANISH) is True


def test_wrong_number_spanish_accented():
    assert is_wrong_number_claim("me equivoqué de número", Language.SPANISH) is True


def test_normal_scheduling_utterance_is_not_wrong_number():
    assert is_wrong_number_claim("I'd like to book an appointment", Language.ENGLISH) is False


def test_name_and_dob_is_not_wrong_number():
    assert is_wrong_number_claim("Maria Lopez, April 12 1990", Language.ENGLISH) is False


def test_empty_transcript_is_not_wrong_number():
    assert is_wrong_number_claim("", Language.ENGLISH) is False
    assert is_wrong_number_claim("   ", Language.ENGLISH) is False


def test_case_insensitive():
    assert is_wrong_number_claim("WRONG NUMBER, sorry", Language.ENGLISH) is True


def test_word_boundary_no_false_positive_on_substring():
    # "number" alone (without "wrong") must not match.
    assert is_wrong_number_claim("what's your phone number", Language.ENGLISH) is False
