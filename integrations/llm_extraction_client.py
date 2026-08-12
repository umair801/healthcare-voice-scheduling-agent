"""
LLM-based structured extraction of name and date of birth from a caller
utterance. Split into a pure parsing/validation function
(parse_extraction_response, fully unit-testable) and an async wrapper
that makes the actual OpenAI call (not unit-tested here, requires a live
key -- same pattern as integrations/stt_client.py).

The extracted values are used ONLY as input to
agents/identity_verification_agent.py's verify(), which does the actual
match comparison against the stored patient record in Python. The LLM
is never asked to decide whether the identity matches -- only to parse
what the caller said into structured fields.
"""
import json
from datetime import date
from typing import Optional
from pydantic import BaseModel, ValidationError
import structlog

from openai import AsyncOpenAI
from core.config import get_settings
from core.enums import Language

logger = structlog.get_logger()
settings = get_settings()

EXTRACTION_SYSTEM_PROMPT = (
    "Extract the caller's first name, last name, and date of birth from "
    "the transcript. Respond with ONLY a JSON object with keys "
    "first_name, last_name, date_of_birth (ISO format YYYY-MM-DD). "
    "If a field was not stated or is ambiguous, use null for that field. "
    "Do not guess or infer a value that was not actually said."
)


class NameDobExtraction(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    date_of_birth: Optional[date] = None

    @property
    def is_complete(self) -> bool:
        return all([self.first_name, self.last_name, self.date_of_birth])


def parse_extraction_response(raw_json: str) -> NameDobExtraction:
    """
    Pure function: takes the raw text the model returned and produces a
    validated NameDobExtraction, or an all-None extraction if the model
    output isn't valid JSON / doesn't match the schema. A malformed
    response is treated as "nothing was extracted," which routes back to
    a re-prompt (Phase 6), never as a false match.
    """
    try:
        data = json.loads(raw_json)
        return NameDobExtraction(**data)
    except (json.JSONDecodeError, ValidationError) as e:
        logger.warning("name_dob_extraction_parse_failed", error=str(e))
        return NameDobExtraction()


class LLMExtractionClient:
    def __init__(self) -> None:
        self._client = AsyncOpenAI(api_key=settings.openai_api_key)

    async def extract_name_dob(
        self, transcript: str, language: Language
    ) -> NameDobExtraction:
        response = await self._client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
                {"role": "user", "content": transcript},
            ],
            response_format={"type": "json_object"},
            temperature=0,
        )
        raw = response.choices[0].message.content or "{}"
        return parse_extraction_response(raw)


# Singleton instance
llm_extraction_client = LLMExtractionClient()
