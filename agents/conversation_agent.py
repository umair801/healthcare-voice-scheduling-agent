"""
Per-call conversation orchestrator. This is the real implementation
behind the on_caller_utterance callback stubbed out in Phase 2's
api/voice_router.py -- one ConversationAgent instance per call, holding
a CallGraphState that advances through: greeting -> identity ->
awaiting_confirmation -> booked (or -> escalated at any point).

Scope note: provider selection here picks any provider currently
accepting new patients rather than matching the caller's stated reason
for calling to a specialty. Reason-to-specialty routing is a reasonable
future refinement, not required by the Phase 3 identity-verification /
confirmation-before-commit scope, and is called out explicitly in the
Phase 7 "Failure Modes Handled" section as a known simplification.
"""
from datetime import datetime
from typing import Optional
import structlog

from core.enums import Language, CallerType, EscalationReason
from core.graph_state import (
    CallGraphState,
    STAGE_GREETING,
    STAGE_IDENTITY,
    STAGE_AWAITING_CONFIRMATION,
    STAGE_BOOKED,
    STAGE_ESCALATED,
    STAGE_WRONG_NUMBER,
)
from core.confirmation_parser import parse_confirmation
from core.database import read_governed
from core.escalation import detect_escalation_reason
from core.wrong_number import is_wrong_number_claim
from agents.identity_verification_agent import identity_verification_agent
from agents.appointment_setter_agent import appointment_setter_agent

logger = structlog.get_logger()

REASK_IDENTITY_PROMPTS = {
    Language.ENGLISH: "I didn't quite catch that. Could you say your full name and date of birth again?",
    Language.SPANISH: "No entendi bien. ¿Puede decir su nombre completo y fecha de nacimiento otra vez?",
}

REASK_CONFIRMATION_PROMPTS = {
    Language.ENGLISH: "Sorry, was that a yes or a no?",
    Language.SPANISH: "Disculpe, ¿eso fue un si o un no?",
}

ESCALATION_HANDOFF_PROMPTS = {
    Language.ENGLISH: "I'm having trouble verifying your identity. Let me connect you with our staff.",
    Language.SPANISH: "Estoy teniendo dificultades para verificar su identidad. Le voy a comunicar con nuestro personal.",
}

# Spoken immediately when core/escalation.py detects urgent symptom
# language, at ANY conversation stage -- this is checked before the
# normal stage dispatch in handle_turn, so a caller describing chest pain
# mid-identity-verification is pulled out of intake rather than being
# made to finish the name/DOB exchange first. Deliberately does not tell
# the caller to hang up and call 911 themselves -- see Phase 7 "Failure
# Modes Handled": a caller in genuine distress may not reliably do that,
# so this connects them to a live staff member immediately instead of
# asking them to take another action.
URGENT_SYMPTOM_ESCALATION_PROMPTS = {
    Language.ENGLISH: "I want to get you to someone who can help right away. Connecting you now.",
    Language.SPANISH: "Quiero comunicarle con alguien que le pueda ayudar de inmediato. Le comunico ahora.",
}

# Spoken when the caller explicitly asks for a human, at any stage.
HUMAN_REQUESTED_ESCALATION_PROMPTS = {
    Language.ENGLISH: "Of course, let me connect you with our staff.",
    Language.SPANISH: "Claro, le voy a comunicar con nuestro personal.",
}

NO_AVAILABILITY_PROMPTS = {
    Language.ENGLISH: "I don't see any openings in the next two weeks. Let me connect you with our staff.",
    Language.SPANISH: "No veo citas disponibles en las proximas dos semanas. Le voy a comunicar con nuestro personal.",
}

# Spoken when consecutive_no_input_count exceeds MAX_NO_INPUT_ATTEMPTS
# (see handle_no_input below) -- distinct wording from
# ESCALATION_HANDOFF_PROMPTS (identity mismatch) because the caller here
# hasn't done anything wrong; the agent simply isn't hearing them.
REPEATED_MISUNDERSTANDING_ESCALATION_PROMPTS = {
    Language.ENGLISH: "I'm having trouble hearing you clearly. Let me connect you with our staff.",
    Language.SPANISH: "Estoy teniendo dificultades para escucharle bien. Le voy a comunicar con nuestro personal.",
}

# Phase 6: silence-timeout and garbled-audio re-prompts. Prefixed onto a
# stage-specific repeat of what the agent was actually waiting for (see
# _stage_reprompt_text) rather than standing alone, so the caller hears
# both "I didn't catch that" AND what to say next -- a bare "I didn't
# hear you" with no follow-up is a dead end for the caller, not a re-prompt.
SILENCE_REPROMPT_PREFIX = {
    Language.ENGLISH: "Sorry, I didn't hear anything. ",
    Language.SPANISH: "Disculpe, no escuche nada. ",
}
UNCLEAR_AUDIO_REPROMPT_PREFIX = {
    Language.ENGLISH: "Sorry, I didn't quite catch that. ",
    Language.SPANISH: "Disculpe, no entendi bien eso. ",
}
GREETING_REPROMPT_PROMPTS = {
    Language.ENGLISH: "How can I help you today?",
    Language.SPANISH: "¿En que le puedo ayudar hoy?",
}

WRONG_NUMBER_GOODBYE_PROMPTS = {
    Language.ENGLISH: "I'm sorry for the mix-up. Have a good day.",
    Language.SPANISH: "Disculpe la confusion. Que tenga un buen dia.",
}


class ConversationAgent:
    def __init__(self, call_session_id: str, phone_number: str, language: Language = Language.ENGLISH):
        self.state = CallGraphState(
            call_session_id=call_session_id,
            phone_number=phone_number,
            language=language,
        )

    async def handle_turn(self, transcript: str) -> str:
        # Reaching handle_turn at all means integrations/twilio_media_stream.py
        # got a non-empty transcript from STT this turn (see _process_caller_turn
        # there, which routes empty/unusable transcripts to handle_no_input
        # instead of here) -- so this is real caller input, and the
        # no-input streak resets.
        self.state.consecutive_no_input_count = 0

        # Checked BEFORE stage dispatch, on every turn, regardless of
        # what stage the conversation is in -- including STAGE_GREETING,
        # where the transcript is the caller's actual first reply to the
        # agent's opening prompt (see integrations/twilio_media_stream.py
        # INITIAL_GREETING_TEXT). A caller who opens with "I'm having
        # chest pain" must not be routed into the identity-verification
        # flow first. Already-terminal calls (escalated or wrong-number)
        # skip this re-check, it's a no-op there.
        if self.state.stage not in (STAGE_ESCALATED, STAGE_WRONG_NUMBER):
            reason = detect_escalation_reason(transcript, self.state.language)
            if reason is not None:
                self.state.stage = STAGE_ESCALATED
                self.state.escalation_reason = reason
                return self._escalation_prompt(reason)

            if is_wrong_number_claim(transcript, self.state.language):
                self.state.stage = STAGE_WRONG_NUMBER
                return self._wrong_number_prompt()

        if self.state.stage == STAGE_GREETING:
            self.state.stage = STAGE_IDENTITY
            return identity_verification_agent.prompt_for_identity(self.state.language)

        if self.state.stage == STAGE_IDENTITY:
            return await self._handle_identity_turn(transcript)

        if self.state.stage == STAGE_AWAITING_CONFIRMATION:
            return await self._handle_confirmation_turn(transcript)

        if self.state.stage == STAGE_BOOKED:
            return "Is there anything else I can help you with?"

        if self.state.stage in (STAGE_ESCALATED, STAGE_WRONG_NUMBER):
            # integrations/twilio_media_stream.py transfers (escalated) or
            # hangs up (wrong-number) right after the handoff/goodbye
            # prompt above is spoken (see _handle_escalation_if_needed and
            # _handle_call_end_if_needed), so the conversation loop should
            # never actually reach another turn in either stage. If it
            # does (e.g. a race between that REST/close call and the next
            # caller utterance), returning empty text here is a safe
            # no-op rather than repeating the prompt again.
            return ""

        return "I'm sorry, could you repeat that?"

    def _escalation_prompt(self, reason: EscalationReason) -> str:
        if reason == EscalationReason.URGENT_SYMPTOM:
            prompts = URGENT_SYMPTOM_ESCALATION_PROMPTS
        elif reason == EscalationReason.CALLER_REQUESTED_HUMAN:
            prompts = HUMAN_REQUESTED_ESCALATION_PROMPTS
        elif reason == EscalationReason.REPEATED_MISUNDERSTANDING:
            prompts = REPEATED_MISUNDERSTANDING_ESCALATION_PROMPTS
        else:
            prompts = ESCALATION_HANDOFF_PROMPTS
        return prompts.get(self.state.language, prompts[Language.ENGLISH])

    def _wrong_number_prompt(self) -> str:
        return WRONG_NUMBER_GOODBYE_PROMPTS.get(
            self.state.language, WRONG_NUMBER_GOODBYE_PROMPTS[Language.ENGLISH]
        )

    # ------------------------------------------------------------------
    # No-input handling (Phase 6): silence-timeout and garbled/unusable
    # STT output. Both funnel through here rather than handle_turn -- see
    # integrations/twilio_media_stream.py on_no_input wiring.
    # ------------------------------------------------------------------

    MAX_NO_INPUT_ATTEMPTS = 2

    async def handle_no_input(self, reason: str) -> str:
        """
        reason is "silence" (no-speech watchdog fired -- caller never
        said anything) or "unclear" (VAD detected speech but STT returned
        nothing usable). Both count toward the same
        consecutive_no_input_count: from the conversation's perspective,
        a caller who produced no actionable input is the same failure
        mode either way, whatever the underlying cause. After
        MAX_NO_INPUT_ATTEMPTS consecutive failures, escalates rather than
        looping forever -- see EscalationReason.REPEATED_MISUNDERSTANDING.
        """
        if self.state.stage in (STAGE_ESCALATED, STAGE_WRONG_NUMBER):
            return ""

        self.state.consecutive_no_input_count += 1

        if self.state.consecutive_no_input_count > self.MAX_NO_INPUT_ATTEMPTS:
            self.state.stage = STAGE_ESCALATED
            self.state.escalation_reason = EscalationReason.REPEATED_MISUNDERSTANDING
            return self._escalation_prompt(EscalationReason.REPEATED_MISUNDERSTANDING)

        prefix_prompts = SILENCE_REPROMPT_PREFIX if reason == "silence" else UNCLEAR_AUDIO_REPROMPT_PREFIX
        prefix = prefix_prompts.get(self.state.language, prefix_prompts[Language.ENGLISH])
        return prefix + self._stage_reprompt_text()

    def _stage_reprompt_text(self) -> str:
        """
        Repeats whatever the agent was actually waiting to hear, so a
        no-input re-prompt gives the caller something concrete to
        respond to rather than a bare "I didn't hear you." Reuses the
        exact same prompt-building calls the normal stage-dispatch path
        uses (identity_verification_agent.prompt_for_identity,
        appointment_setter_agent.speakable_offer), not a paraphrase, so
        the two can never drift out of sync.
        """
        if self.state.stage == STAGE_GREETING:
            return GREETING_REPROMPT_PROMPTS.get(
                self.state.language, GREETING_REPROMPT_PROMPTS[Language.ENGLISH]
            )
        if self.state.stage == STAGE_IDENTITY:
            return identity_verification_agent.prompt_for_identity(self.state.language)
        if self.state.stage == STAGE_AWAITING_CONFIRMATION and self.state.pending_appointment is not None:
            return appointment_setter_agent.speakable_offer(self.state.pending_appointment)
        if self.state.stage == STAGE_BOOKED:
            return "Is there anything else I can help you with?"
        return ""

    # ------------------------------------------------------------------
    # Identity verification
    # ------------------------------------------------------------------

    async def _handle_identity_turn(self, transcript: str) -> str:
        # Import kept local to avoid a network client import at module
        # load time for pure-logic tests that only exercise the graph
        # state transitions with a fake extraction result.
        from integrations.llm_extraction_client import llm_extraction_client

        extraction = await llm_extraction_client.extract_name_dob(transcript, self.state.language)

        if not extraction.is_complete:
            return self._reask_identity_or_escalate()

        patient = await identity_verification_agent.lookup_by_phone(self.state.phone_number)

        if patient is None:
            # No record for this phone number at all -- likely a new
            # patient, not a failed match. New-patient intake is out of
            # scope for Phase 3; park at escalation so a human handles it.
            self.state.caller_type = CallerType.NEW_PATIENT
            self.state.stage = STAGE_ESCALATED
            self.state.escalation_reason = EscalationReason.CALLER_REQUESTED_HUMAN
            return identity_verification_agent.prompt_for_not_found(self.state.language)

        matched = identity_verification_agent.verify(
            patient, extraction.first_name, extraction.last_name, extraction.date_of_birth
        )

        if not matched:
            return self._reask_identity_or_escalate(mismatch=True)

        self.state.patient = patient
        self.state.caller_type = CallerType.EXISTING_PATIENT
        return await self._offer_next_slot()

    def _reask_identity_or_escalate(self, mismatch: bool = False) -> str:
        self.state.identity_attempts += 1
        if identity_verification_agent.should_escalate(self.state.identity_attempts):
            self.state.stage = STAGE_ESCALATED
            self.state.escalation_reason = EscalationReason.IDENTITY_VERIFICATION_FAILED
            return self._escalation_prompt(EscalationReason.IDENTITY_VERIFICATION_FAILED)
        if mismatch:
            return identity_verification_agent.prompt_for_mismatch(self.state.language)
        return REASK_IDENTITY_PROMPTS.get(
            self.state.language, REASK_IDENTITY_PROMPTS[Language.ENGLISH]
        )

    # ------------------------------------------------------------------
    # Appointment offer + confirmation-before-commit
    # ------------------------------------------------------------------

    async def _offer_next_slot(self, after: Optional[datetime] = None) -> str:
        after = after or datetime.utcnow()

        provider = await read_governed("providers", {"accepts_new_patients": True})
        if provider is None:
            self.state.stage = STAGE_ESCALATED
            return NO_AVAILABILITY_PROMPTS.get(
                self.state.language, NO_AVAILABILITY_PROMPTS[Language.ENGLISH]
            )

        existing = await appointment_setter_agent.fetch_existing_appointments(provider["id"])
        slot = appointment_setter_agent.find_next_available(existing, after)

        if slot is None:
            self.state.stage = STAGE_ESCALATED
            return NO_AVAILABILITY_PROMPTS.get(
                self.state.language, NO_AVAILABILITY_PROMPTS[Language.ENGLISH]
            )

        pending = appointment_setter_agent.build_pending_appointment(
            provider_id=provider["id"],
            provider_name=provider["name"],
            start_time=slot[0],
            end_time=slot[1],
        )
        self.state.pending_appointment = pending
        self.state.stage = STAGE_AWAITING_CONFIRMATION
        return appointment_setter_agent.speakable_offer(pending)

    async def _handle_confirmation_turn(self, transcript: str) -> str:
        decision = parse_confirmation(transcript, self.state.language)

        if decision == "unclear":
            return REASK_CONFIRMATION_PROMPTS.get(
                self.state.language, REASK_CONFIRMATION_PROMPTS[Language.ENGLISH]
            )

        if decision == "no":
            prior_end = self.state.pending_appointment.end_time
            self.state.pending_appointment = None
            return await self._offer_next_slot(after=prior_end)

        # decision == "yes": this is the only path that writes to the EHR.
        pending = self.state.pending_appointment
        written = await appointment_setter_agent.commit(
            patient_id=self.state.patient.id,
            pending=pending,
            call_session_id=self.state.call_session_id,
        )
        confirmation_text = appointment_setter_agent.speakable_booked(pending)

        self.state.stage = STAGE_BOOKED
        self.state.pending_appointment = None

        logger.info(
            "conversation_appointment_booked",
            call_session_id=self.state.call_session_id,
            appointment_id=written.get("id"),
        )
        return confirmation_text
