"""
Rule-based yes/no parsing for the confirmation-before-commit step.

Deliberately not an LLM call: a booking confirmation is a binary decision
that needs to be fast (no round-trip latency added to the barge-in-
sensitive conversational loop) and needs to fail toward "unclear" rather
than guessing, since a false "yes" here means writing an appointment the
caller didn't actually agree to.

Negative phrases are checked before affirmative ones because a phrase
like "no, that's not right" contains no explicit negative single-word
match otherwise it would be a substring collision with "right" if we
matched affirmatives first.
"""
import re
from core.enums import Language

AFFIRMATIVE_EN = {
    "yes", "yeah", "yep", "yup", "correct", "right", "that's right",
    "thats right", "sounds good", "sure", "confirmed", "confirm",
    "that works", "perfect", "okay", "ok",
}
NEGATIVE_EN = {
    "no", "nope", "nah", "not right", "wrong", "incorrect",
    "that's wrong", "thats wrong", "that's not right", "thats not right",
    "cancel", "don't book", "dont book",
}

AFFIRMATIVE_ES = {
    "si", "sí", "claro", "correcto", "asi es", "así es", "de acuerdo",
    "esta bien", "está bien", "perfecto", "vale",
}
NEGATIVE_ES = {
    "no", "incorrecto", "no es correcto", "eso esta mal", "eso está mal",
    "cancelar",
}

# Negation words checked immediately before an affirmative match, so a
# standalone weak affirmative like "sure" doesn't fire "yes" on the
# substring inside "not sure" -- see parse_confirmation docstring.
NEGATION_WORDS = {"not", "no", "dont", "didnt", "isnt", "wasnt", "aint"}


def _normalize(transcript: str) -> str:
    text = transcript.strip().lower()
    text = re.sub(r"[^\w\s']", "", text)
    return text


def parse_confirmation(transcript: str, language: Language = Language.ENGLISH) -> str:
    """
    Returns "yes", "no", or "unclear". "unclear" is the safe default --
    the caller gets asked to repeat rather than the agent guessing and
    possibly booking (or cancelling) something the caller didn't say.

    Affirmative matches are rejected if immediately preceded by a
    negation word within the prior two tokens (e.g. "not sure", "I'm
    not sure"). Without this check, a standalone weak affirmative like
    "sure" would fire as "yes" on the substring "sure" inside "not
    sure", even though the caller is expressing uncertainty, not assent.
    """
    text = _normalize(transcript)
    if not text:
        return "unclear"

    negatives = NEGATIVE_ES if language == Language.SPANISH else NEGATIVE_EN
    affirmatives = AFFIRMATIVE_ES if language == Language.SPANISH else AFFIRMATIVE_EN

    for phrase in negatives:
        if re.search(r"\b" + re.escape(phrase) + r"\b", text):
            return "no"

    for phrase in affirmatives:
        match = re.search(r"\b" + re.escape(phrase) + r"\b", text)
        if not match:
            continue
        preceding_tokens = text[: match.start()].split()[-2:]
        if any(tok in NEGATION_WORDS for tok in preceding_tokens):
            continue
        return "yes"

    return "unclear"
