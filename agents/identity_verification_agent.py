"""
Identity verification: two low-sensitivity fields (first name, last name,
date of birth), matched against the patient record found by the caller's
phone number (ANI). Never reads back address, insurance, or the full
record -- see core/database.py FIELD_ACCESS_RULES and the confirmation
scripts below, which only ever reference first_name/last_name (both
READ_WRITE) and never date_of_birth (READ_MASKED, comparison-only).
"""
from datetime import date
from typing import Optional
import structlog

from core.enums import Language
from core.models import Patient
from core.database import read_governed

logger = structlog.get_logger()

# After this many failed match attempts, the caller is escalated to a
# human line rather than asked to keep guessing -- see Phase 5 for the
# actual transfer mechanics; this agent only decides *that* escalation
# is warranted, matching EscalationReason.IDENTITY_VERIFICATION_FAILED.
MAX_IDENTITY_ATTEMPTS = 2

IDENTITY_PROMPTS = {
    Language.ENGLISH: (
        "To pull up your record, can I get your first and last name, "
        "and your date of birth?"
    ),
    Language.SPANISH: (
        "Para buscar su expediente, ¿me puede dar su nombre completo "
        "y su fecha de nacimiento?"
    ),
}

IDENTITY_MISMATCH_PROMPTS = {
    Language.ENGLISH: (
        "I'm sorry, that doesn't match what we have on file. "
        "Could you repeat your name and date of birth?"
    ),
    Language.SPANISH: (
        "Lo siento, eso no coincide con lo que tenemos registrado. "
        "¿Puede repetir su nombre y fecha de nacimiento?"
    ),
}

IDENTITY_NOT_FOUND_PROMPTS = {
    # Distinct from a mismatch: no patient record exists for this phone
    # number at all, which usually means a new patient, not a failed
    # match. Routed to new-patient intake rather than a retry loop.
    Language.ENGLISH: (
        "I don't see an existing record for this number. "
        "Are you a new patient with us?"
    ),
    Language.SPANISH: (
        "No encuentro un expediente existente para este numero. "
        "¿Es usted un paciente nuevo con nosotros?"
    ),
}


class IdentityVerificationAgent:
    async def lookup_by_phone(self, phone_number: str) -> Optional[Patient]:
        record = await read_governed("patients", {"phone_number": phone_number})
        if record is None:
            return None
        return Patient(**record)

    def verify(
        self,
        patient: Optional[Patient],
        first_name: str,
        last_name: str,
        date_of_birth: date,
    ) -> bool:
        """
        Pure comparison, no I/O. The LLM that transcribed and extracted
        first_name/last_name/date_of_birth from the caller's speech is
        never asked to confirm the match itself -- that decision happens
        here, in Python, against the real stored value, not by asking a
        model to recite whether two things it was told about are equal.
        """
        if patient is None:
            return False
        return patient.identity_match(first_name, last_name, date_of_birth)

    def prompt_for_identity(self, language: Language) -> str:
        return IDENTITY_PROMPTS.get(language, IDENTITY_PROMPTS[Language.ENGLISH])

    def prompt_for_mismatch(self, language: Language) -> str:
        return IDENTITY_MISMATCH_PROMPTS.get(
            language, IDENTITY_MISMATCH_PROMPTS[Language.ENGLISH]
        )

    def prompt_for_not_found(self, language: Language) -> str:
        return IDENTITY_NOT_FOUND_PROMPTS.get(
            language, IDENTITY_NOT_FOUND_PROMPTS[Language.ENGLISH]
        )

    def should_escalate(self, attempts: int) -> bool:
        return attempts >= MAX_IDENTITY_ATTEMPTS


# Singleton instance
identity_verification_agent = IdentityVerificationAgent()
