"""
End-to-end conversation flow tests, with the network-dependent edges
(LLM extraction, Supabase reads/writes) replaced by monkeypatched stand-
ins. This exercises the real state transitions in
agents/conversation_agent.py -- identity verification, slot offer,
confirmation-before-commit -- without needing live API keys.
"""
from datetime import date, datetime
import pytest

from core.enums import Language, EscalationReason
from core.graph_state import (
    STAGE_GREETING,
    STAGE_IDENTITY,
    STAGE_AWAITING_CONFIRMATION,
    STAGE_BOOKED,
    STAGE_ESCALATED,
    STAGE_WRONG_NUMBER,
)
from core.models import Patient
from agents.conversation_agent import ConversationAgent
from agents.identity_verification_agent import identity_verification_agent
from agents.appointment_setter_agent import appointment_setter_agent
from integrations.llm_extraction_client import NameDobExtraction
import integrations.llm_extraction_client as llm_extraction_module
import core.database as database_module


PATIENT = Patient(
    first_name="Maria",
    last_name="Lopez",
    date_of_birth=date(1990, 4, 12),
    phone_number="+15125550100",
)

PROVIDER = {"id": "provider-1", "name": "Dr. Ahmed", "accepts_new_patients": True}


@pytest.fixture
def agent():
    return ConversationAgent(
        call_session_id="call-abc",
        phone_number="+15125550100",
        language=Language.ENGLISH,
    )


async def _fake_extract_complete(transcript, language):
    return NameDobExtraction(first_name="Maria", last_name="Lopez", date_of_birth=date(1990, 4, 12))


async def _fake_extract_wrong_dob(transcript, language):
    return NameDobExtraction(first_name="Maria", last_name="Lopez", date_of_birth=date(1999, 1, 1))


async def _fake_extract_incomplete(transcript, language):
    return NameDobExtraction(first_name="Maria", last_name=None, date_of_birth=None)


async def _fake_lookup_found(phone_number):
    return PATIENT


async def _fake_lookup_not_found(phone_number):
    return None


async def _fake_read_governed_provider(table, filters):
    if table == "providers":
        return PROVIDER
    return None


async def _fake_fetch_existing_empty(provider_id):
    return []


async def _fake_commit(patient_id, pending, call_session_id, referral_id=None):
    return {"id": "appt-1", "patient_id": patient_id, "provider_id": pending.provider_id}


@pytest.mark.asyncio
async def test_greeting_prompts_for_identity(agent, monkeypatch):
    reply = await agent.handle_turn("hi")
    assert agent.state.stage == STAGE_IDENTITY
    assert "date of birth" in reply.lower() or "name" in reply.lower()


@pytest.mark.asyncio
async def test_full_happy_path_books_appointment(agent, monkeypatch):
    monkeypatch.setattr(llm_extraction_module.llm_extraction_client, "extract_name_dob", _fake_extract_complete)
    monkeypatch.setattr(identity_verification_agent, "lookup_by_phone", _fake_lookup_found)
    monkeypatch.setattr(database_module, "read_governed", _fake_read_governed_provider)
    monkeypatch.setattr(appointment_setter_agent, "fetch_existing_appointments", _fake_fetch_existing_empty)
    monkeypatch.setattr(appointment_setter_agent, "commit", _fake_commit)
    # conversation_agent imports read_governed by name, so patch it there too
    import agents.conversation_agent as conv_module
    monkeypatch.setattr(conv_module, "read_governed", _fake_read_governed_provider)

    await agent.handle_turn("hi")
    assert agent.state.stage == STAGE_IDENTITY

    offer_reply = await agent.handle_turn("Maria Lopez, April 12 1990")
    assert agent.state.stage == STAGE_AWAITING_CONFIRMATION
    assert "Dr. Ahmed" in offer_reply
    assert agent.state.patient.id == PATIENT.id

    booked_reply = await agent.handle_turn("yes that works")
    assert agent.state.stage == STAGE_BOOKED
    assert "Dr. Ahmed" in booked_reply
    assert agent.state.pending_appointment is None


@pytest.mark.asyncio
async def test_identity_mismatch_reprompts_then_escalates(agent, monkeypatch):
    monkeypatch.setattr(llm_extraction_module.llm_extraction_client, "extract_name_dob", _fake_extract_wrong_dob)
    monkeypatch.setattr(identity_verification_agent, "lookup_by_phone", _fake_lookup_found)

    await agent.handle_turn("hi")
    first_reply = await agent.handle_turn("Maria Lopez, January 1 1999")
    assert agent.state.stage == STAGE_IDENTITY
    assert agent.state.identity_attempts == 1

    second_reply = await agent.handle_turn("Maria Lopez, January 1 1999")
    assert agent.state.stage == STAGE_ESCALATED
    assert agent.state.escalation_reason is not None


@pytest.mark.asyncio
async def test_incomplete_extraction_reasks_without_touching_db(agent, monkeypatch):
    monkeypatch.setattr(llm_extraction_module.llm_extraction_client, "extract_name_dob", _fake_extract_incomplete)

    called = {"lookup": False}

    async def _tracking_lookup(phone_number):
        called["lookup"] = True
        return PATIENT

    monkeypatch.setattr(identity_verification_agent, "lookup_by_phone", _tracking_lookup)

    await agent.handle_turn("hi")
    reply = await agent.handle_turn("mumble mumble")

    assert called["lookup"] is False, "Should not query the DB on incomplete extraction"
    assert agent.state.stage == STAGE_IDENTITY
    assert agent.state.identity_attempts == 1


@pytest.mark.asyncio
async def test_new_patient_not_found_routes_to_escalation_not_retry_loop(agent, monkeypatch):
    monkeypatch.setattr(llm_extraction_module.llm_extraction_client, "extract_name_dob", _fake_extract_complete)
    monkeypatch.setattr(identity_verification_agent, "lookup_by_phone", _fake_lookup_not_found)

    await agent.handle_turn("hi")
    reply = await agent.handle_turn("Maria Lopez, April 12 1990")

    assert agent.state.stage == STAGE_ESCALATED
    assert "new patient" in reply.lower()


@pytest.mark.asyncio
async def test_confirmation_no_offers_next_slot_not_same_slot_again(agent, monkeypatch):
    monkeypatch.setattr(llm_extraction_module.llm_extraction_client, "extract_name_dob", _fake_extract_complete)
    monkeypatch.setattr(identity_verification_agent, "lookup_by_phone", _fake_lookup_found)
    monkeypatch.setattr(appointment_setter_agent, "fetch_existing_appointments", _fake_fetch_existing_empty)

    import agents.conversation_agent as conv_module
    monkeypatch.setattr(conv_module, "read_governed", _fake_read_governed_provider)

    await agent.handle_turn("hi")
    first_offer = await agent.handle_turn("Maria Lopez, April 12 1990")
    first_pending_start = agent.state.pending_appointment.start_time

    second_offer = await agent.handle_turn("no that doesn't work")
    assert agent.state.stage == STAGE_AWAITING_CONFIRMATION
    assert agent.state.pending_appointment.start_time > first_pending_start


@pytest.mark.asyncio
async def test_urgent_symptom_on_greeting_turn_preempts_identity_flow(agent, monkeypatch):
    # The greeting-stage transcript is the caller's actual first reply,
    # not throwaway text -- see agents/conversation_agent.py handle_turn
    # docstring comment. A caller who opens with an urgent symptom must
    # be escalated immediately, not routed into asking for name/DOB.
    reply = await agent.handle_turn("I'm having really bad chest pain")

    assert agent.state.stage == STAGE_ESCALATED
    assert agent.state.escalation_reason == EscalationReason.URGENT_SYMPTOM
    assert "name" not in reply.lower()
    assert "birth" not in reply.lower()


@pytest.mark.asyncio
async def test_urgent_symptom_mid_identity_verification_preempts_stage_logic(agent, monkeypatch):
    monkeypatch.setattr(llm_extraction_module.llm_extraction_client, "extract_name_dob", _fake_extract_complete)

    called = {"lookup": False}

    async def _tracking_lookup(phone_number):
        called["lookup"] = True
        return PATIENT

    monkeypatch.setattr(identity_verification_agent, "lookup_by_phone", _tracking_lookup)

    await agent.handle_turn("hi")
    assert agent.state.stage == STAGE_IDENTITY

    reply = await agent.handle_turn("actually I can't breathe, this is an emergency")

    assert agent.state.stage == STAGE_ESCALATED
    assert agent.state.escalation_reason == EscalationReason.URGENT_SYMPTOM
    assert called["lookup"] is False, "Should escalate before ever touching identity lookup"


@pytest.mark.asyncio
async def test_caller_requested_human_escalates_without_urgent_prompt_wording(agent, monkeypatch):
    reply = await agent.handle_turn("I'd rather talk to a real person")

    assert agent.state.stage == STAGE_ESCALATED
    assert agent.state.escalation_reason == EscalationReason.CALLER_REQUESTED_HUMAN
    assert "right away" not in reply.lower()  # not the urgent-symptom wording


@pytest.mark.asyncio
async def test_already_escalated_stage_does_not_re_trigger_or_change_reason(agent, monkeypatch):
    await agent.handle_turn("chest pain")
    assert agent.state.stage == STAGE_ESCALATED
    assert agent.state.escalation_reason == EscalationReason.URGENT_SYMPTOM

    reply = await agent.handle_turn("hello are you still there")

    assert agent.state.stage == STAGE_ESCALATED
    assert agent.state.escalation_reason == EscalationReason.URGENT_SYMPTOM
    assert reply == ""


@pytest.mark.asyncio
async def test_unclear_confirmation_does_not_advance_stage_or_commit(agent, monkeypatch):
    monkeypatch.setattr(llm_extraction_module.llm_extraction_client, "extract_name_dob", _fake_extract_complete)
    monkeypatch.setattr(identity_verification_agent, "lookup_by_phone", _fake_lookup_found)
    monkeypatch.setattr(appointment_setter_agent, "fetch_existing_appointments", _fake_fetch_existing_empty)

    committed = {"called": False}

    async def _tracking_commit(patient_id, pending, call_session_id, referral_id=None):
        committed["called"] = True
        return {"id": "appt-1"}

    monkeypatch.setattr(appointment_setter_agent, "commit", _tracking_commit)

    import agents.conversation_agent as conv_module
    monkeypatch.setattr(conv_module, "read_governed", _fake_read_governed_provider)

    await agent.handle_turn("hi")
    await agent.handle_turn("Maria Lopez, April 12 1990")
    reply = await agent.handle_turn("umm what do you mean")

    assert agent.state.stage == STAGE_AWAITING_CONFIRMATION
    assert committed["called"] is False
    assert agent.state.pending_appointment is not None


# ------------------------------------------------------------------
# Phase 6: no-input handling (silence timeout / garbled audio)
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_no_input_reprompts_with_stage_specific_text_at_identity(agent, monkeypatch):
    await agent.handle_turn("hi")
    assert agent.state.stage == STAGE_IDENTITY

    reply = await agent.handle_no_input("silence")

    assert agent.state.stage == STAGE_IDENTITY  # not advanced, not escalated
    assert "didn't hear anything" in reply.lower()
    assert "date of birth" in reply.lower() or "name" in reply.lower()


@pytest.mark.asyncio
async def test_unclear_reprompt_uses_different_wording_than_silence(agent, monkeypatch):
    await agent.handle_turn("hi")

    silence_reply = await agent.handle_no_input("silence")
    agent.state.consecutive_no_input_count = 0  # reset so the second call isn't the escalation branch
    unclear_reply = await agent.handle_no_input("unclear")

    assert "didn't hear anything" in silence_reply.lower()
    assert "didn't quite catch" in unclear_reply.lower()


@pytest.mark.asyncio
async def test_repeated_no_input_escalates_after_max_attempts(agent, monkeypatch):
    await agent.handle_turn("hi")
    assert agent.state.stage == STAGE_IDENTITY

    first = await agent.handle_no_input("silence")
    assert agent.state.stage == STAGE_IDENTITY

    second = await agent.handle_no_input("unclear")
    assert agent.state.stage == STAGE_IDENTITY

    third = await agent.handle_no_input("silence")
    assert agent.state.stage == STAGE_ESCALATED
    assert agent.state.escalation_reason == EscalationReason.REPEATED_MISUNDERSTANDING


@pytest.mark.asyncio
async def test_real_input_between_no_input_calls_resets_the_streak(agent, monkeypatch):
    monkeypatch.setattr(llm_extraction_module.llm_extraction_client, "extract_name_dob", _fake_extract_incomplete)

    await agent.handle_turn("hi")
    await agent.handle_no_input("silence")
    assert agent.state.consecutive_no_input_count == 1

    await agent.handle_turn("mumble mumble")  # real (if incomplete) input
    assert agent.state.consecutive_no_input_count == 0

    await agent.handle_no_input("silence")
    await agent.handle_no_input("unclear")
    assert agent.state.stage == STAGE_IDENTITY, "Should not have escalated -- streak was reset partway through"


@pytest.mark.asyncio
async def test_no_input_repeats_pending_appointment_offer_verbatim(agent, monkeypatch):
    monkeypatch.setattr(llm_extraction_module.llm_extraction_client, "extract_name_dob", _fake_extract_complete)
    monkeypatch.setattr(identity_verification_agent, "lookup_by_phone", _fake_lookup_found)
    monkeypatch.setattr(appointment_setter_agent, "fetch_existing_appointments", _fake_fetch_existing_empty)

    import agents.conversation_agent as conv_module
    monkeypatch.setattr(conv_module, "read_governed", _fake_read_governed_provider)

    await agent.handle_turn("hi")
    offer_reply = await agent.handle_turn("Maria Lopez, April 12 1990")
    assert agent.state.stage == STAGE_AWAITING_CONFIRMATION

    reprompt = await agent.handle_no_input("silence")

    assert "Dr. Ahmed" in reprompt
    # The repeated offer text is the exact same sentence, not a paraphrase.
    offer_sentence = offer_reply.strip()
    assert offer_sentence in reprompt


@pytest.mark.asyncio
async def test_no_input_is_a_no_op_once_already_escalated(agent, monkeypatch):
    await agent.handle_turn("chest pain")
    assert agent.state.stage == STAGE_ESCALATED

    reply = await agent.handle_no_input("silence")

    assert reply == ""
    assert agent.state.stage == STAGE_ESCALATED


# ------------------------------------------------------------------
# Phase 6: wrong-number graceful exit
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_wrong_number_claim_exits_gracefully_without_escalating(agent, monkeypatch):
    reply = await agent.handle_turn("sorry, wrong number")

    assert agent.state.stage == STAGE_WRONG_NUMBER
    assert agent.state.escalation_reason is None  # not an escalation -- no transfer needed
    assert "sorry" in reply.lower() or "mix-up" in reply.lower() or "day" in reply.lower()


@pytest.mark.asyncio
async def test_wrong_number_mid_identity_verification_preempts_stage_logic(agent, monkeypatch):
    called = {"lookup": False}

    async def _tracking_lookup(phone_number):
        called["lookup"] = True
        return PATIENT

    monkeypatch.setattr(identity_verification_agent, "lookup_by_phone", _tracking_lookup)

    await agent.handle_turn("hi")
    assert agent.state.stage == STAGE_IDENTITY

    await agent.handle_turn("oh wait, I think I have the wrong number")

    assert agent.state.stage == STAGE_WRONG_NUMBER
    assert called["lookup"] is False


@pytest.mark.asyncio
async def test_already_wrong_number_stage_does_not_re_trigger(agent, monkeypatch):
    await agent.handle_turn("wrong number")
    assert agent.state.stage == STAGE_WRONG_NUMBER

    reply = await agent.handle_turn("hello?")

    assert agent.state.stage == STAGE_WRONG_NUMBER
    assert reply == ""


@pytest.mark.asyncio
async def test_urgent_symptom_takes_priority_over_wrong_number_phrasing(agent, monkeypatch):
    # Contrived combined utterance -- urgent symptom safety check must
    # win even if a wrong-number phrase also appears in the same turn.
    reply = await agent.handle_turn("wrong number, but also I'm having chest pain")

    assert agent.state.stage == STAGE_ESCALATED
    assert agent.state.escalation_reason == EscalationReason.URGENT_SYMPTOM
