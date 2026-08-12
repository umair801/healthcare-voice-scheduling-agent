"""
Twilio REST API wrapper for actions OUTSIDE the live Media Stream
WebSocket: transferring an in-progress call to a human line, and placing
new outbound reminder calls. Distinct from integrations/twilio_media_stream.py,
which only handles the bidirectional audio WebSocket for an already-connected
call.

Both operations here use Twilio's "whisper" pattern: a <Dial><Number
url="..."> where the url is fetched by Twilio once the far end answers,
and whatever TwiML that url returns is played ONLY to the party that just
answered, before the two legs are bridged. api/voice_router.py implements
the whisper endpoint itself (/voice/whisper); this module only builds the
TwiML that points at it and issues the REST calls.
"""
import structlog
from twilio.rest import Client

from core.config import get_settings
from core.enums import EscalationReason

logger = structlog.get_logger()
settings = get_settings()


# Read by api/voice_router.py's /voice/whisper handler, keyed by the
# `reason` query param set in build_transfer_twiml below. Kept here
# (not in voice_router.py) so the reason text and the reason value that
# selects it live next to each other.
WHISPER_MESSAGES: dict[EscalationReason, str] = {
    EscalationReason.URGENT_SYMPTOM: (
        "Incoming transfer from the voice scheduling agent. "
        "The caller described urgent symptoms. Please prioritize this call."
    ),
    EscalationReason.CALLER_REQUESTED_HUMAN: (
        "Incoming transfer from the voice scheduling agent. "
        "The caller asked to speak with a staff member."
    ),
    EscalationReason.IDENTITY_VERIFICATION_FAILED: (
        "Incoming transfer from the voice scheduling agent. "
        "The caller could not be identity-verified after repeated attempts."
    ),
    EscalationReason.REPEATED_MISUNDERSTANDING: (
        "Incoming transfer from the voice scheduling agent. "
        "The agent was unable to understand the caller after repeated attempts."
    ),
    EscalationReason.TECHNICAL_FAILURE: (
        "Incoming transfer from the voice scheduling agent. "
        "A technical failure occurred during the automated call."
    ),
}

DEFAULT_WHISPER_MESSAGE = WHISPER_MESSAGES[EscalationReason.CALLER_REQUESTED_HUMAN]


class TwilioRestClient:
    def __init__(self) -> None:
        self._client: Client | None = None

    @property
    def client(self) -> Client:
        # Lazily constructed so importing this module (e.g. for
        # WHISPER_MESSAGES in api/voice_router.py's /voice/whisper handler)
        # never requires valid Twilio credentials to be present, only
        # actually placing/transferring a call does.
        if self._client is None:
            self._client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        return self._client

    # ------------------------------------------------------------------
    # Whisper text lookup
    # ------------------------------------------------------------------

    def whisper_message_for(self, reason: EscalationReason) -> str:
        return WHISPER_MESSAGES.get(reason, DEFAULT_WHISPER_MESSAGE)

    # ------------------------------------------------------------------
    # In-progress-call transfer (escalation)
    # ------------------------------------------------------------------

    def build_transfer_twiml(self, reason: EscalationReason) -> str:
        whisper_url = f"{settings.base_url}/voice/whisper?reason={reason.value}"
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response>"
            "<Dial>"
            f'<Number url="{whisper_url}">{settings.human_transfer_number}</Number>'
            "</Dial>"
            "</Response>"
        )

    def transfer_call(self, call_sid: str, reason: EscalationReason) -> None:
        """
        Redirects a LIVE call (already answered, currently on the media
        stream) into a <Dial> to the human transfer line with a whisper.
        Twilio ends the existing <Connect><Stream> when the call's TwiML
        is updated this way, which is what tears down the WebSocket on
        the agent side -- see integrations/twilio_media_stream.py
        _handle_escalation_if_needed, which closes the session immediately
        after this call succeeds rather than waiting on the disconnect.
        """
        twiml = self.build_transfer_twiml(reason)
        self.client.calls(call_sid).update(twiml=twiml)
        logger.info("call_transferred", call_sid=call_sid, reason=reason.value)

    # ------------------------------------------------------------------
    # Outbound reminder calls
    # ------------------------------------------------------------------

    def place_outbound_call(self, to_number: str, twiml_url: str) -> str:
        """
        Places a new outbound call. `twiml_url` is fetched by Twilio once
        the call connects (answered or voicemail) -- for reminder calls
        this is /voice/reminder-call in api/voice_router.py.

        machine_detection="Enable" makes Twilio hold the call briefly
        after connection and pass AnsweredBy ("human" | "machine_start" |
        "machine_end_beep" | "machine_end_silence" | "machine_end_other" |
        "fax" | "unknown") as a form parameter on the request to
        twiml_url, which is what lets /voice/reminder-call decide between
        the full reminder and the PHI-safe voicemail-only message. See
        notifications/outbound_reminder_caller.py for the quiet-hours
        gate that runs before this is ever called.
        """
        call = self.client.calls.create(
            to=to_number,
            from_=settings.twilio_phone_number,
            url=twiml_url,
            machine_detection="Enable",
        )
        logger.info("outbound_call_placed", to_number=to_number, call_sid=call.sid)
        return call.sid


# Singleton instance
twilio_rest_client = TwilioRestClient()
