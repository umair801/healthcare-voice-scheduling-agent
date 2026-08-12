"""
Mid-conversation escalation triage: decides, on every single caller
turn regardless of conversation stage, whether the call must be routed
to a human immediately rather than continuing normal intake.

This is deliberately a fast, conservative keyword match over the raw
transcript, not a clinical model. It is checked BEFORE any other stage
logic in agents/conversation_agent.py.handle_turn, so a caller describing
chest pain mid-identity-verification is pulled out of that flow rather
than being made to finish spelling their name first.

Scope note (documented for the Phase 7 "Failure Modes Handled" section):
keyword matching over-triggers on some benign phrasings (e.g. a caller
saying "my daughter mentioned she felt dizzy last week, is that normal
side effect of the medication") and under-triggers on symptom language it
has no keyword for. This is a deliberate false-positive-biased design:
routing a caller to a human who didn't strictly need one is a much
cheaper mistake than continuing automated intake with someone
experiencing a medical emergency. It is not a substitute for a licensed
triage nurse and should never be marketed as clinical judgment.
"""
import re
from typing import Optional

from core.enums import Language, EscalationReason

# Matched as whole-word / whole-phrase, case-insensitive, against the
# raw STT transcript. Kept short and high-signal rather than exhaustive --
# an exhaustive symptom list belongs in a real clinical triage system, not
# a keyword gate in a scheduling agent.
URGENT_SYMPTOM_PHRASES: dict[Language, list[str]] = {
    Language.ENGLISH: [
        "chest pain",
        "can't breathe",
        "cannot breathe",
        "trouble breathing",
        "difficulty breathing",
        "not breathing",
        "severe bleeding",
        "bleeding a lot",
        "won't stop bleeding",
        "suicide",
        "kill myself",
        "want to die",
        "overdose",
        "unconscious",
        "unresponsive",
        "seizure",
        "stroke",
        "heart attack",
        "severe allergic reaction",
        "can't wake",
        "cannot wake",
    ],
    Language.SPANISH: [
        "dolor en el pecho",
        "dolor de pecho",
        "no puedo respirar",
        "dificultad para respirar",
        "sangrado severo",
        "no para de sangrar",
        "suicidio",
        "quiero morir",
        "sobredosis",
        "inconsciente",
        "convulsion",
        "convulsión",
        "derrame cerebral",
        "ataque al corazon",
        "ataque al corazón",
        "reaccion alergica severa",
        "reacción alérgica severa",
    ],
}

# Distinct from urgent symptoms: the caller is simply asking for a person,
# not describing an emergency. Still routed to EscalationReason.CALLER_REQUESTED_HUMAN
# rather than looped through automated intake against their explicit wishes.
HUMAN_REQUEST_PHRASES: dict[Language, list[str]] = {
    Language.ENGLISH: [
        "talk to a person",
        "speak to a person",
        "talk to a human",
        "speak to a human",
        "talk to someone",
        "speak to someone",
        "real person",
        "representative",
        "speak to a nurse",
        "talk to a nurse",
        "operator",
    ],
    Language.SPANISH: [
        "hablar con una persona",
        "hablar con un humano",
        "persona real",
        "representante",
        "hablar con una enfermera",
        "operador",
        "operadora",
    ],
}


def _contains_any_phrase(text: str, phrases: list[str]) -> bool:
    normalized = text.lower()
    for phrase in phrases:
        # Word-boundary match on the whole phrase (which may itself
        # contain spaces) so "can't breathe" doesn't require the exact
        # same apostrophe character to be present, and single-word
        # phrases like "suicide" don't match inside an unrelated longer
        # word.
        pattern = r"\b" + re.escape(phrase).replace(r"\ ", r"\s+") + r"\b"
        if re.search(pattern, normalized):
            return True
    return False


def detect_escalation_reason(transcript: str, language: Language) -> Optional[EscalationReason]:
    """
    Pure function, no I/O. Returns the EscalationReason to route to if the
    transcript warrants immediate escalation, or None if the turn should
    continue through normal conversation-stage handling.

    Urgent symptoms take priority over a plain human request if somehow
    both phrase sets match the same utterance.
    """
    if not transcript or not transcript.strip():
        return None

    urgent_phrases = URGENT_SYMPTOM_PHRASES.get(language, URGENT_SYMPTOM_PHRASES[Language.ENGLISH])
    if _contains_any_phrase(transcript, urgent_phrases):
        return EscalationReason.URGENT_SYMPTOM

    human_phrases = HUMAN_REQUEST_PHRASES.get(language, HUMAN_REQUEST_PHRASES[Language.ENGLISH])
    if _contains_any_phrase(transcript, human_phrases):
        return EscalationReason.CALLER_REQUESTED_HUMAN

    return None
