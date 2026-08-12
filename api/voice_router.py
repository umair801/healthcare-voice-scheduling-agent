import structlog
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import Response
from datetime import datetime
from typing import Optional
from uuid import uuid4

from core.config import get_settings
from core.enums import Language, CallDirection, CallStatus, EscalationReason
from core.graph_state import STAGE_ESCALATED, STAGE_WRONG_NUMBER
from core.models import CallSession
from core.database import read_governed, assert_no_write_only_leak
from integrations.twilio_media_stream import MediaStreamSession
from integrations.twilio_rest_client import twilio_rest_client
from agents.conversation_agent import ConversationAgent

logger = structlog.get_logger()
settings = get_settings()
router = APIRouter(prefix="/voice", tags=["voice"])


# ------------------------------------------------------------------
# Twilio Voice webhook: answers the call and opens a Media Stream.
#
# This replaces AgAI_15's Retell AI webhook flow. Using raw Twilio Media
# Streams here (rather than a managed voice platform) is deliberate: it's
# what makes the barge-in state machine in core/turn_state_machine.py and
# integrations/twilio_media_stream.py something this project actually
# built, not something a vendor handled for us.
# ------------------------------------------------------------------

@router.post("/incoming-call")
async def incoming_call(request: Request):
    """
    Twilio's Voice webhook for an inbound call. Returns TwiML instructing
    Twilio to open a bidirectional Media Stream to /voice/media-stream.
    Language is not known yet at this point -- detection happens on the
    caller's first utterance inside the media stream (see Phase 4).
    """
    form = await request.form()
    call_sid = form.get("CallSid", str(uuid4()))
    from_number = form.get("From", "unknown")

    logger.info("incoming_call_received", call_sid=call_sid, from_number=from_number)

    ws_url = settings.base_url.replace("https://", "wss://").replace("http://", "ws://")
    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Connect>
        <Stream url="{ws_url}/voice/media-stream">
            <Parameter name="callSid" value="{call_sid}" />
            <Parameter name="fromNumber" value="{from_number}" />
        </Stream>
    </Connect>
</Response>"""

    return Response(content=twiml, media_type="application/xml")


# ------------------------------------------------------------------
# Twilio Media Stream WebSocket
# ------------------------------------------------------------------

@router.websocket("/media-stream")
async def media_stream(websocket: WebSocket):
    await websocket.accept()

    # Twilio's "start" event (read inside MediaStreamSession.run) carries
    # the streamSid and custom parameters set above. call_session_id here
    # is a placeholder until the "start" event arrives; MediaStreamSession
    # logs against it immediately so nothing is silently dropped if the
    # connection fails before "start" is received.
    call_session_id = str(uuid4())
    conversation_agent = ConversationAgent(
        call_session_id=call_session_id,
        phone_number="unknown",   # replaced by _on_call_started below, from Twilio's real customParameters
        language=Language.ENGLISH,   # replaced by _on_language_detected below, after the caller's first turn
    )

    async def _on_call_started(custom_params: dict) -> None:
        from_number = custom_params.get("fromNumber", "unknown")
        conversation_agent.state.phone_number = from_number
        logger.info(
            "conversation_phone_number_set",
            call_session_id=call_session_id,
            from_number=from_number,
        )

    async def _on_language_detected(language: Language) -> None:
        conversation_agent.state.language = language

    def _on_escalation_check() -> Optional[EscalationReason]:
        # Sync, no I/O -- just reads the conversation-level state that
        # handle_turn already updated this same turn. Returns the reason
        # only once per escalation: MediaStreamSession's own
        # self._transferred guard (see _handle_escalation_if_needed)
        # prevents this from firing the REST transfer more than once,
        # but returning the reason here is itself idempotent to call.
        if conversation_agent.state.stage == STAGE_ESCALATED:
            return conversation_agent.state.escalation_reason
        return None

    def _on_call_end_check() -> bool:
        # Sync, no I/O. Currently the only non-escalation terminal stage
        # is wrong-number (Phase 6) -- a caller who dialed the clinic by
        # mistake gets a graceful hangup, not a transfer to staff.
        return conversation_agent.state.stage == STAGE_WRONG_NUMBER

    session = MediaStreamSession(
        websocket=websocket,
        call_session_id=call_session_id,
        language=Language.ENGLISH,
        on_caller_utterance=conversation_agent.handle_turn,
        on_call_started=_on_call_started,
        on_language_detected=_on_language_detected,
        on_escalation_check=_on_escalation_check,
        on_no_input=conversation_agent.handle_no_input,
        on_call_end_check=_on_call_end_check,
    )

    logger.info("media_stream_session_created", call_session_id=call_session_id)
    await session.run()


# ------------------------------------------------------------------
# Whisper endpoint (Phase 5 escalation transfer)
#
# Fetched by Twilio when the human transfer line answers a <Dial><Number
# url="...">. Whatever TwiML this returns is played ONLY to the party
# that just answered (the staff line), before Twilio bridges the two call
# legs together -- the caller never hears this. See
# integrations/twilio_rest_client.py build_transfer_twiml for where this
# URL is constructed and WHISPER_MESSAGES for the reason-specific text.
# ------------------------------------------------------------------

@router.post("/whisper")
async def whisper(request: Request):
    reason_param = request.query_params.get("reason", EscalationReason.CALLER_REQUESTED_HUMAN.value)
    try:
        reason = EscalationReason(reason_param)
    except ValueError:
        logger.error("whisper_unknown_reason", reason_param=reason_param)
        reason = EscalationReason.CALLER_REQUESTED_HUMAN

    message = twilio_rest_client.whisper_message_for(reason)
    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Say voice="Polly.Joanna">{message}</Say>
</Response>"""
    return Response(content=twiml, media_type="application/xml")


# ------------------------------------------------------------------
# Outbound reminder-call TwiML (Phase 5 PHI-safe outbound)
#
# Fetched by Twilio once an outbound reminder call (placed by
# notifications/outbound_reminder_caller.py) connects. Twilio's answering-
# machine detection (machine_detection="Enable", set on the outbound
# call itself -- see integrations/twilio_rest_client.py place_outbound_call)
# has already run by the time this webhook fires, and its result is
# passed as the AnsweredBy form field. That single field is the entire
# PHI-safety gate: voicemail/fax gets first-name-and-callback-number only,
# a live human gets the full reminder with provider name and appointment
# time.
# ------------------------------------------------------------------

REMINDER_TEXTS = {
    Language.ENGLISH: (
        "Hi {first_name}, this is a reminder from {clinic_name} about your "
        "upcoming appointment with {provider_name} on {appointment_time}. "
        "If you need to reschedule, please call us back at {callback_number}."
    ),
    Language.SPANISH: (
        "Hola {first_name}, le recordamos de parte de {clinic_name} sobre su "
        "proxima cita con {provider_name} el {appointment_time}. "
        "Si necesita reprogramar, por favor llamenos al {callback_number}."
    ),
}

# PHI-safe: first name + callback number ONLY. Deliberately omits
# appointment time, provider name, and anything insurance-related, even
# though appointment time/provider/status are READ_WRITE fields per
# core/database.py FIELD_ACCESS_RULES (i.e. would otherwise be allowed on
# a live call) -- voicemail is a strictly narrower allowance than "may be
# spoken to the caller at all," since a shared household voicemail or a
# misdialed number could be the one actually hearing it.
VOICEMAIL_TEXTS = {
    Language.ENGLISH: (
        "Hi {first_name}, this is {clinic_name} calling. "
        "Please call us back at {callback_number} at your convenience."
    ),
    Language.SPANISH: (
        "Hola {first_name}, le llamamos de {clinic_name}. "
        "Por favor llamenos al {callback_number} cuando pueda."
    ),
}

# Twilio's possible AnsweredBy values when machine_detection="Enable".
# "fax" is treated the same as voicemail here (never speak PHI to an
# unknown answering device); "unknown" (detection inconclusive/timed out)
# is also treated as voicemail -- fail closed, not fail open, matching
# the fail-closed default in core/database.py get_speakable_fields.
NON_HUMAN_ANSWERED_BY = {
    "machine_start",
    "machine_end_beep",
    "machine_end_silence",
    "machine_end_other",
    "fax",
    "unknown",
}


def _format_speakable_appointment_time(start_time_value) -> str:
    if isinstance(start_time_value, str):
        dt = datetime.fromisoformat(start_time_value)
    else:
        dt = start_time_value
    return dt.strftime("%A, %B %d at %I:%M %p")


def _hangup_twiml() -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Hangup/>
</Response>"""


@router.post("/reminder-call")
async def reminder_call(request: Request):
    form = await request.form()
    answered_by = form.get("AnsweredBy", "unknown")
    appointment_id = request.query_params.get("appointment_id")

    if not appointment_id:
        logger.error("reminder_call_missing_appointment_id")
        return Response(content=_hangup_twiml(), media_type="application/xml")

    appointment = await read_governed("appointments", {"id": appointment_id})
    if appointment is None:
        logger.error("reminder_call_appointment_not_found", appointment_id=appointment_id)
        return Response(content=_hangup_twiml(), media_type="application/xml")

    patient = await read_governed("patients", {"id": appointment["patient_id"]})
    provider = await read_governed("providers", {"id": appointment["provider_id"]})

    language = Language(patient["language"]) if patient and patient.get("language") else Language.ENGLISH
    first_name = patient.get("first_name", "there") if patient else "there"
    callback_number = settings.twilio_phone_number

    if answered_by in NON_HUMAN_ANSWERED_BY:
        template = VOICEMAIL_TEXTS.get(language, VOICEMAIL_TEXTS[Language.ENGLISH])
        message = template.format(
            first_name=first_name,
            clinic_name=settings.clinic_name,
            callback_number=callback_number,
        )
        logger.info(
            "reminder_call_left_voicemail",
            appointment_id=appointment_id,
            answered_by=answered_by,
        )
    else:
        provider_name = provider.get("name", "your provider") if provider else "your provider"
        appointment_time = _format_speakable_appointment_time(appointment["start_time"])
        template = REMINDER_TEXTS.get(language, REMINDER_TEXTS[Language.ENGLISH])
        message = template.format(
            first_name=first_name,
            clinic_name=settings.clinic_name,
            provider_name=provider_name,
            appointment_time=appointment_time,
            callback_number=callback_number,
        )
        logger.info(
            "reminder_call_answered_by_human",
            appointment_id=appointment_id,
            answered_by=answered_by,
        )

    # Defense-in-depth: even though nothing above references a write-only
    # patient field directly, this is the same check core/database.py
    # requires before any TTS payload goes out -- catches an accidental
    # future leak (e.g. someone adding an address field to a template)
    # rather than a hypothetical one today.
    if patient is not None:
        assert_no_write_only_leak("patients", message, patient)

    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Say voice="Polly.Joanna">{message}</Say>
    <Hangup/>
</Response>"""
    return Response(content=twiml, media_type="application/xml")
