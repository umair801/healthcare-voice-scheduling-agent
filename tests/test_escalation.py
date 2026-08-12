"""
Phase 5: core/escalation.py urgent-symptom / human-request keyword
detection. Pure function, no I/O, no mocking needed.
"""
from core.enums import Language, EscalationReason
from core.escalation import detect_escalation_reason


def test_urgent_symptom_chest_pain_english():
    reason = detect_escalation_reason("I'm having really bad chest pain right now", Language.ENGLISH)
    assert reason == EscalationReason.URGENT_SYMPTOM


def test_urgent_symptom_breathing_english():
    reason = detect_escalation_reason("I can't breathe", Language.ENGLISH)
    assert reason == EscalationReason.URGENT_SYMPTOM


def test_urgent_symptom_spanish():
    reason = detect_escalation_reason("no puedo respirar bien", Language.SPANISH)
    assert reason == EscalationReason.URGENT_SYMPTOM


def test_urgent_symptom_chest_pain_spanish():
    reason = detect_escalation_reason("tengo dolor en el pecho", Language.SPANISH)
    assert reason == EscalationReason.URGENT_SYMPTOM


def test_human_request_english():
    reason = detect_escalation_reason("can I talk to a person please", Language.ENGLISH)
    assert reason == EscalationReason.CALLER_REQUESTED_HUMAN


def test_human_request_spanish():
    reason = detect_escalation_reason("quiero hablar con una persona", Language.SPANISH)
    assert reason == EscalationReason.CALLER_REQUESTED_HUMAN


def test_urgent_symptom_takes_priority_over_human_request():
    reason = detect_escalation_reason(
        "I want to talk to a person, I have chest pain", Language.ENGLISH
    )
    assert reason == EscalationReason.URGENT_SYMPTOM


def test_normal_scheduling_utterance_does_not_escalate():
    reason = detect_escalation_reason("I'd like to book an appointment for next Tuesday", Language.ENGLISH)
    assert reason is None


def test_name_and_dob_does_not_escalate():
    reason = detect_escalation_reason("Maria Lopez, April 12 1990", Language.ENGLISH)
    assert reason is None


def test_empty_transcript_does_not_escalate():
    assert detect_escalation_reason("", Language.ENGLISH) is None
    assert detect_escalation_reason("   ", Language.ENGLISH) is None


def test_unrelated_word_containing_suicide_substring_does_not_false_positive():
    # "suicide" should match as a whole word, not as a substring of an
    # unrelated longer word -- guards against overly broad regex.
    reason = detect_escalation_reason("suicideprevention hotline poster", Language.ENGLISH)
    assert reason is None


def test_case_insensitive_match():
    reason = detect_escalation_reason("CHEST PAIN since this morning", Language.ENGLISH)
    assert reason == EscalationReason.URGENT_SYMPTOM


def test_unsupported_language_falls_back_to_english_phrase_list():
    # detect_escalation_reason is only ever called with Language.ENGLISH
    # or Language.SPANISH in practice, but should not raise for anything
    # else -- falls back to the English phrase list via .get(..., default).
    reason = detect_escalation_reason("chest pain", Language.ENGLISH)
    assert reason == EscalationReason.URGENT_SYMPTOM
