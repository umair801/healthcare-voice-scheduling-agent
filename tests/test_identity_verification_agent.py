from datetime import date, datetime

from core.models import Patient
from agents.identity_verification_agent import identity_verification_agent, MAX_IDENTITY_ATTEMPTS


def make_patient() -> Patient:
    return Patient(
        first_name="Maria",
        last_name="Lopez",
        date_of_birth=date(1990, 4, 12),
        phone_number="+15125550100",
    )


def test_verify_matches_correct_identity():
    patient = make_patient()
    assert identity_verification_agent.verify(patient, "Maria", "Lopez", date(1990, 4, 12)) is True


def test_verify_is_case_and_whitespace_insensitive():
    patient = make_patient()
    assert identity_verification_agent.verify(patient, " maria ", " LOPEZ ", date(1990, 4, 12)) is True


def test_verify_rejects_wrong_dob():
    patient = make_patient()
    assert identity_verification_agent.verify(patient, "Maria", "Lopez", date(1991, 4, 12)) is False


def test_verify_rejects_wrong_name():
    patient = make_patient()
    assert identity_verification_agent.verify(patient, "Mario", "Lopez", date(1990, 4, 12)) is False


def test_verify_returns_false_when_no_patient_found():
    """
    No patient record at all (phone number not on file) must NOT be
    treated the same as a name/DOB mismatch by the caller -- but verify()
    itself returns False either way; the distinction (new patient vs
    failed match) is made by agents/conversation_agent.py based on
    whether lookup_by_phone returned None, not by this method.
    """
    assert identity_verification_agent.verify(None, "Maria", "Lopez", date(1990, 4, 12)) is False


def test_should_escalate_after_max_attempts():
    assert identity_verification_agent.should_escalate(MAX_IDENTITY_ATTEMPTS - 1) is False
    assert identity_verification_agent.should_escalate(MAX_IDENTITY_ATTEMPTS) is True
    assert identity_verification_agent.should_escalate(MAX_IDENTITY_ATTEMPTS + 1) is True


def test_prompts_never_contain_write_only_fields():
    """
    Sanity check on the static prompt strings themselves: none of the
    identity prompts should ever reference address or insurance, since
    those fields must never be spoken regardless of verification outcome.
    """
    from core.enums import Language

    for lang in (Language.ENGLISH, Language.SPANISH):
        prompt = identity_verification_agent.prompt_for_identity(lang)
        mismatch = identity_verification_agent.prompt_for_mismatch(lang)
        not_found = identity_verification_agent.prompt_for_not_found(lang)
        for text in (prompt, mismatch, not_found):
            lowered = text.lower()
            assert "address" not in lowered
            assert "insurance" not in lowered
            assert "policy" not in lowered
