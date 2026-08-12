"""
Wrong-number detection (Phase 6). Pure function, no I/O: a caller who
says something like "you have the wrong number" should get a graceful
apology and hangup, not be pushed through identity verification against
a phone number that was never theirs to begin with, and not be
transferred to a human line either -- there is nothing for staff to
handle here. See agents/conversation_agent.py for how this is checked
alongside core/escalation.py at the top of every turn, and
core/enums.py CallStatus.WRONG_NUMBER for the call-record status this
maps to.
"""
import re
from typing import Optional
from core.enums import Language

# Phrased for the INBOUND scenario this is actually wired into: a caller
# who dialed the clinic by mistake and realizes it mid-call, not an
# outbound-recipient denial ("I never called you") -- see is_wrong_number_claim
# docstring for why outbound is out of scope for this checker today.
WRONG_NUMBER_PHRASES: dict[Language, list[str]] = {
    Language.ENGLISH: [
        "wrong number",
        "i have the wrong number",
        "i think i have the wrong number",
        "sorry wrong number",
        "this isn't the right number",
        "this is not the right number",
        "i meant to call someone else",
        "i dialed the wrong number",
    ],
    Language.SPANISH: [
        "numero equivocado",
        "número equivocado",
        "me equivoque de numero",
        "me equivoqué de número",
        "marque el numero equivocado",
        "marqué el número equivocado",
    ],
}


def _contains_any_phrase(text: str, phrases: list[str]) -> bool:
    normalized = text.lower()
    for phrase in phrases:
        pattern = r"\b" + re.escape(phrase).replace(r"\ ", r"\s+") + r"\b"
        if re.search(pattern, normalized):
            return True
    return False


def is_wrong_number_claim(transcript: str, language: Language) -> bool:
    """
    Scope note (Phase 7 "Failure Modes Handled"): this is only ever
    checked on INBOUND calls in the current wiring (see
    agents/conversation_agent.py handle_turn) even though the phrase list
    itself is direction-agnostic. On an outbound reminder call
    (notifications/outbound_reminder_caller.py), a caller saying "who is
    this" is handled differently -- there is no live two-way conversation
    loop on that path to route into, only a one-shot TwiML message (see
    api/voice_router.py /voice/reminder-call), so wrong-number detection
    on outbound calls is out of scope here and would need Twilio gather/
    speech-recognition wired into that endpoint to even be possible.
    """
    if not transcript or not transcript.strip():
        return False
    phrases = WRONG_NUMBER_PHRASES.get(language, WRONG_NUMBER_PHRASES[Language.ENGLISH])
    return _contains_any_phrase(transcript, phrases)
