"""
Twilio Media Streams WebSocket session.

Twilio connects to /voice/media-stream (see api/voice_router.py) and sends
a stream of JSON events: "start", "media" (base64 mu-law audio, 20ms
frames), "stop". This module holds one MediaStreamSession per call,
owning:

- the TurnStateMachine (core/turn_state_machine.py)
- the DebouncedVad (core/vad.py)
- the currently in-flight TTS asyncio.Task, if the agent is speaking

The critical path for barge-in is: VAD onset detected while state is
SPEAKING -> cancel the TTS task immediately -> send a Twilio "clear"
event to flush any audio already queued in Twilio's playback buffer ->
transition INTERRUPTED -> INTERRUPT_HANDLED -> LISTENING. All of this
happens inside the inbound media-frame loop, not on a separate timer,
so there is no polling delay between VAD onset and the agent going quiet.
"""
import asyncio
import base64
import json
import structlog
from typing import Optional, Callable, Awaitable

from fastapi import WebSocket, WebSocketDisconnect

from core.enums import TurnEvent, Language, EscalationReason
from core.turn_state_machine import TurnStateMachine, InvalidTurnTransition
from core.vad import DebouncedVad
from integrations.elevenlabs_client import elevenlabs_client
from integrations.stt_client import stt_client
from integrations.twilio_rest_client import twilio_rest_client

logger = structlog.get_logger()

# Spoken immediately on call connect, before we know the caller's
# language. Kept short and generic; Phase 4's language switch happens on
# the caller's reply to THIS greeting, not before it -- there is no
# reliable signal to detect language from prior to the caller speaking.
INITIAL_GREETING_TEXT = "Hi, thank you for calling. How can I help you today?"

# Silence timeout with no speech at all since the agent's last prompt.
# Distinct from SILENCE_FRAMES_REQUIRED in core/vad.py (which measures
# silence *after* the caller started talking): this measures the caller
# never starting to talk at all, and triggers the Phase 6 re-prompt flow.
NO_SPEECH_TIMEOUT_SECONDS = 6.0


class MediaStreamSession:
    def __init__(
        self,
        websocket: WebSocket,
        call_session_id: str,
        language: Language = Language.ENGLISH,
        on_caller_utterance: Optional[Callable[[str], Awaitable[str]]] = None,
        on_call_started: Optional[Callable[[dict], Awaitable[None]]] = None,
        on_language_detected: Optional[Callable[[Language], Awaitable[None]]] = None,
        on_escalation_check: Optional[Callable[[], Optional[EscalationReason]]] = None,
        on_no_input: Optional[Callable[[str], Awaitable[str]]] = None,
        on_call_end_check: Optional[Callable[[], bool]] = None,
    ):
        """
        on_caller_utterance: async callback invoked with the transcribed
        caller utterance once CALLER_FINISHED_TALKING fires; returns the
        agent's reply text to speak next.

        on_call_started: async callback invoked once with Twilio's "start"
        event customParameters (callSid, fromNumber) as soon as they
        arrive -- this is how api/voice_router.py threads the real caller
        phone number into ConversationAgent, since it isn't available at
        WebSocket-accept time (see api/voice_router.py media_stream()).

        on_language_detected: async callback invoked once, after the
        caller's first turn, with the Language detected from that turn's
        audio. self.language is updated before this fires, so any TTS
        spoken after this point already uses the detected voice; the
        callback exists so the conversation-level agent (which has its
        own language field driving prompt text) can be kept in sync too.

        on_escalation_check: SYNC callback (no I/O, just a state read)
        invoked immediately after every agent reply has finished being
        spoken. Returns the EscalationReason if the conversation-level
        agent just escalated on this turn, or None otherwise. When it
        returns a reason, this session transfers the live call via
        integrations/twilio_rest_client.py and closes the WebSocket --
        see _handle_escalation_if_needed. This is checked after speaking
        (not before) so the caller actually hears the handoff prompt
        before the transfer happens.

        on_no_input: async callback invoked with "silence" or "unclear"
        (see _handle_no_speech_timeout and _process_caller_turn) INSTEAD
        of on_caller_utterance whenever there is no actionable caller
        input to hand to the conversation agent -- either the no-speech
        watchdog fired, or STT ran but returned an empty/unusable
        transcript despite VAD detecting speech. Returns the re-prompt
        text to speak. Phase 6.

        on_call_end_check: SYNC callback (no I/O), checked right after
        on_escalation_check on the same schedule. Returns True if the
        conversation-level agent reached a terminal stage that should
        hang up WITHOUT a human transfer (currently: wrong-number). Phase 6.
        """
        self.websocket = websocket
        self.call_session_id = call_session_id
        self.language = language
        self.on_caller_utterance = on_caller_utterance
        self.on_call_started = on_call_started
        self.on_language_detected = on_language_detected
        self.on_escalation_check = on_escalation_check
        self.on_no_input = on_no_input
        self.on_call_end_check = on_call_end_check
        self._language_detected = False

        self.turn_machine = TurnStateMachine(call_session_id)
        self.vad = DebouncedVad()
        self._caller_audio_buffer: list[bytes] = []

        self.stream_sid: Optional[str] = None
        self.call_sid: Optional[str] = None
        self._tts_task: Optional[asyncio.Task] = None
        self._no_speech_watchdog: Optional[asyncio.Task] = None
        self._transferred = False
        self._call_ended = False

    # ------------------------------------------------------------------
    # Inbound: Twilio -> agent
    # ------------------------------------------------------------------

    async def run(self) -> None:
        try:
            while True:
                if self._transferred or self._call_ended:
                    # _handle_post_reply_actions already closed the
                    # WebSocket on our side (either via a transfer or a
                    # graceful hangup); calling receive_text() again
                    # would raise (Starlette forbids receiving after a
                    # close we initiated), so exit the loop directly
                    # instead of relying on that exception path.
                    logger.info(
                        "media_stream_ended_by_transfer_or_hangup",
                        call_session_id=self.call_session_id,
                        transferred=self._transferred,
                        call_ended=self._call_ended,
                    )
                    break
                raw = await self.websocket.receive_text()
                event = json.loads(raw)
                await self._handle_twilio_event(event)
        except WebSocketDisconnect:
            logger.info("media_stream_disconnected", call_session_id=self.call_session_id)
        finally:
            await self._cancel_tts_if_running()
            self._cancel_watchdog()

    async def _handle_twilio_event(self, event: dict) -> None:
        event_type = event.get("event")

        if event_type == "start":
            self.stream_sid = event["start"]["streamSid"]
            custom_params = event["start"].get("customParameters", {})
            self.call_sid = custom_params.get("callSid")
            logger.info(
                "media_stream_started",
                call_session_id=self.call_session_id,
                stream_sid=self.stream_sid,
            )
            if self.on_call_started:
                try:
                    await self.on_call_started(custom_params)
                except Exception as e:
                    logger.error("on_call_started_callback_failed", error=str(e))
            await self.speak(INITIAL_GREETING_TEXT)

        elif event_type == "media":
            await self._handle_media_frame(event["media"]["payload"])

        elif event_type == "stop":
            logger.info("media_stream_stopped", call_session_id=self.call_session_id)
            await self._cancel_tts_if_running()
            self._cancel_watchdog()

    async def _handle_media_frame(self, base64_payload: str) -> None:
        mulaw_bytes = base64.b64decode(base64_payload)
        result = self.vad.process_frame(mulaw_bytes)

        if self.turn_machine.state.value == "listening":
            self._caller_audio_buffer.append(mulaw_bytes)

        if result.onset_detected and self.turn_machine.state.value in ("speaking", "processing"):
            # Caller started talking while the agent was speaking or
            # generating a response. This is the barge-in path.
            await self._handle_barge_in()

        elif result.silence_detected and self.turn_machine.state.value == "listening":
            self._cancel_watchdog()
            self.turn_machine.handle(TurnEvent.CALLER_FINISHED_TALKING)
            await self._process_caller_turn()

    async def _handle_barge_in(self) -> None:
        logger.info("barge_in_detected", call_session_id=self.call_session_id)
        self.turn_machine.handle(TurnEvent.CALLER_STARTED_TALKING)

        await self._cancel_tts_if_running()
        await self._send_twilio_clear()

        self.vad.reset()
        self._caller_audio_buffer = []
        self.turn_machine.handle(TurnEvent.INTERRUPT_HANDLED)
        self._arm_no_speech_watchdog()

    async def _process_caller_turn(self) -> None:
        # State is already PROCESSING here -- CALLER_FINISHED_TALKING or
        # SILENCE_TIMEOUT (see _handle_no_speech_timeout) already made
        # that transition before this method is called. No
        # PROCESSING_STARTED transition exists in the table by design;
        # firing it here was dead/incorrect code from Phase 2 that a
        # Phase 4 integration test caught (see tests/test_media_stream_language_detection.py).

        buffered_audio = b"".join(self._caller_audio_buffer)
        self._caller_audio_buffer = []

        try:
            if not self._language_detected:
                # First caller turn: don't force a language on Whisper,
                # let it detect from the audio itself. Everything after
                # this turn uses the forced-language path below, which is
                # both faster and more accurate once the language is known.
                transcript, detected = await stt_client.transcribe_and_detect_language(buffered_audio)
                self.language = detected
                self._language_detected = True
                logger.info(
                    "call_language_detected",
                    call_session_id=self.call_session_id,
                    language=detected.value,
                )
                if self.on_language_detected:
                    try:
                        await self.on_language_detected(detected)
                    except Exception as e:
                        logger.error("on_language_detected_callback_failed", error=str(e))
            else:
                transcript = await stt_client.transcribe(buffered_audio, self.language)
        except Exception as e:
            logger.error("stt_transcription_failed", error=str(e))
            transcript = ""

        reply_text = "..."
        if not transcript or not transcript.strip():
            # VAD detected speech (that's what got us into this method at
            # all -- either CALLER_FINISHED_TALKING or an
            # already-buffered turn), but STT came back with nothing
            # usable: background noise, a cough, garbled audio. Routed to
            # on_no_input("unclear") rather than on_caller_utterance("")
            # so the conversation agent never has to special-case an
            # empty string as if it were real (if unusual) input -- see
            # Phase 6 and agents/conversation_agent.py handle_no_input.
            logger.info("caller_turn_unclear_audio", call_session_id=self.call_session_id)
            if self.on_no_input:
                try:
                    reply_text = await self.on_no_input("unclear")
                except Exception as e:
                    logger.error("no_input_processing_failed", error=str(e), reason="unclear")
                    self.turn_machine.handle(TurnEvent.ERROR)
                    self._arm_no_speech_watchdog()
                    return
        elif self.on_caller_utterance:
            try:
                reply_text = await self.on_caller_utterance(transcript)
            except Exception as e:
                logger.error("caller_turn_processing_failed", error=str(e))
                self.turn_machine.handle(TurnEvent.ERROR)
                self._arm_no_speech_watchdog()
                return

        self.turn_machine.handle(TurnEvent.PROCESSING_COMPLETE)
        await self.speak(reply_text)
        await self._handle_post_reply_actions()

    async def _handle_no_speech_timeout(self) -> None:
        """
        Fires from _no_speech_timeout when the caller hasn't said
        anything at all since the agent's last prompt (distinct from
        _process_caller_turn's "unclear" path, where the caller DID
        speak but STT produced nothing usable). Transitions LISTENING ->
        PROCESSING via SILENCE_TIMEOUT (see core/turn_state_machine.py),
        gets a re-prompt from on_no_input("silence"), and speaks it --
        same PROCESSING_COMPLETE -> SPEAKING path a normal turn takes.
        """
        self.turn_machine.handle(TurnEvent.SILENCE_TIMEOUT)
        self._caller_audio_buffer = []

        reply_text = "..."
        if self.on_no_input:
            try:
                reply_text = await self.on_no_input("silence")
            except Exception as e:
                logger.error("no_input_processing_failed", error=str(e), reason="silence")
                self.turn_machine.handle(TurnEvent.ERROR)
                self._arm_no_speech_watchdog()
                return

        self.turn_machine.handle(TurnEvent.PROCESSING_COMPLETE)
        await self.speak(reply_text)
        await self._handle_post_reply_actions()

    async def _handle_post_reply_actions(self) -> None:
        """
        Runs after every agent reply is fully spoken (normal turns,
        no-input re-prompts, and escalation handoffs alike). Checks, in
        order: has the conversation-level agent escalated (transfer to a
        human line), or has it reached a terminal hangup stage like
        wrong-number (close without transferring). At most one of these
        fires per call -- both set a terminal flag checked by run()'s
        main loop, and both are no-ops once that flag is already set.
        """
        await self._handle_escalation_if_needed()
        if not self._transferred:
            await self._handle_call_end_if_needed()

    async def _handle_escalation_if_needed(self) -> None:
        """
        If the conversation-level agent just escalated
        (on_escalation_check returns a reason), transfers the live call
        to the human line via Twilio's REST API and closes this
        session's WebSocket -- the Twilio side tears down
        <Connect><Stream> as soon as the call's TwiML is updated to the
        <Dial> in integrations/twilio_rest_client.py
        build_transfer_twiml, so closing here proactively (rather than
        waiting for Twilio to hang up on us) avoids a window where
        _handle_media_frame could keep processing audio frames against a
        call that is already being transferred.
        """
        if self._transferred or not self.on_escalation_check:
            return

        reason = self.on_escalation_check()
        if reason is None:
            return

        if not self.call_sid:
            logger.error(
                "escalation_transfer_missing_call_sid",
                call_session_id=self.call_session_id,
                reason=reason.value,
            )
            return

        self._transferred = True
        # The escalation reply that was just spoken (via speak()) rearms
        # the no-speech watchdog on its way out, same as any other agent
        # turn -- see speak()'s AGENT_FINISHED_SPEAKING branch. That timer
        # has no way to know a transfer is about to happen. Left running,
        # it fires ~6s later, finds the session in a state that still
        # looks like "listening", and tries to speak a re-prompt on a
        # WebSocket this method is about to close, raising
        # RuntimeError("Cannot call \"send\" once a close message has
        # been sent."). Cancel it before doing anything else here.
        self._cancel_watchdog()
        try:
            twilio_rest_client.transfer_call(self.call_sid, reason)
        except Exception as e:
            logger.error(
                "call_transfer_failed",
                call_session_id=self.call_session_id,
                reason=reason.value,
                error=str(e),
            )
            return

        try:
            await self.websocket.close()
        except Exception:
            # Twilio will tear this down on its own once the call's TwiML
            # changed; a failure to close proactively here is not fatal.
            pass

    async def _handle_call_end_if_needed(self) -> None:
        """
        If the conversation-level agent reached a terminal hangup stage
        that is NOT an escalation (currently: wrong-number, see
        core/wrong_number.py and core/graph_state.py STAGE_WRONG_NUMBER),
        closes this session's WebSocket. Unlike escalation, there is no
        Twilio REST transfer call here -- closing our side of the
        <Connect><Stream> is itself what ends the call (Twilio ends a
        call whose <Connect> resource disconnects), which is exactly
        "hang up, no human needed" for a caller who dialed the wrong
        number.
        """
        if self._call_ended or not self.on_call_end_check:
            return

        should_end = self.on_call_end_check()
        if not should_end:
            return

        self._call_ended = True
        # Same rearmed-watchdog race as _handle_escalation_if_needed above
        # -- cancel it before closing the socket, not after.
        self._cancel_watchdog()
        try:
            await self.websocket.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Outbound: agent -> Twilio
    # ------------------------------------------------------------------

    async def speak(self, text: str) -> None:
        """
        Start streaming TTS audio to the caller. Runs as a cancellable
        asyncio.Task so a barge-in mid-sentence can cut it off immediately
        rather than waiting for the current sentence or chunk to finish.
        """
        # AGENT_STARTED_SPEAKING is only a valid transition from IDLE
        # (call start / initial greeting). Every other path into speech
        # -- the reply after PROCESSING_COMPLETE -- already lands the
        # state machine on SPEAKING as part of that transition itself
        # (see core/turn_state_machine.py TRANSITIONS), so firing the
        # event again here would be invalid and is skipped.
        if self.turn_machine.state.value == "idle":
            self.turn_machine.handle(TurnEvent.AGENT_STARTED_SPEAKING)
        self._tts_task = asyncio.create_task(self._stream_tts(text))

        try:
            await self._tts_task
        except asyncio.CancelledError:
            # Expected path on barge-in; the cancellation itself is
            # handled in _cancel_tts_if_running, nothing further to do.
            return

        if self.turn_machine.state.value == "speaking":
            self.turn_machine.handle(TurnEvent.AGENT_FINISHED_SPEAKING)
            # Reset VAD debounce counters on every fresh entry into
            # LISTENING. Without this, silence_detected (which fires only
            # on the exact frame the silent-frame counter reaches
            # SILENCE_FRAMES_REQUIRED) can only ever fire once per call --
            # after the first caller turn, the counter keeps climbing past
            # the threshold on continuous silence and never re-equals it,
            # so every subsequent turn's end-of-speech would go undetected.
            self.vad.reset()
            self._arm_no_speech_watchdog()

    async def _stream_tts(self, text: str) -> None:
        async for chunk in elevenlabs_client.synthesize_stream(text, self.language):
            await self._send_twilio_media(chunk)

    async def _send_twilio_media(self, mulaw_chunk: bytes) -> None:
        if not self.stream_sid:
            return
        payload = base64.b64encode(mulaw_chunk).decode("ascii")
        await self.websocket.send_text(json.dumps({
            "event": "media",
            "streamSid": self.stream_sid,
            "media": {"payload": payload},
        }))

    async def _send_twilio_clear(self) -> None:
        """
        Twilio buffers outbound audio on its side; cancelling our TTS task
        stops us sending more chunks, but anything already sent and
        queued by Twilio would otherwise still play out. The "clear"
        event flushes that buffer so the cutoff is truly immediate from
        the caller's perspective, not just from ours.
        """
        if not self.stream_sid:
            return
        await self.websocket.send_text(json.dumps({
            "event": "clear",
            "streamSid": self.stream_sid,
        }))

    async def _cancel_tts_if_running(self) -> None:
        if self._tts_task and not self._tts_task.done():
            self._tts_task.cancel()
            try:
                await self._tts_task
            except asyncio.CancelledError:
                pass
        self._tts_task = None

    # ------------------------------------------------------------------
    # No-speech watchdog (Phase 6 re-prompt: armed here, handled by
    # _handle_no_speech_timeout via the on_no_input callback)
    # ------------------------------------------------------------------

    def _arm_no_speech_watchdog(self) -> None:
        self._cancel_watchdog()
        self._no_speech_watchdog = asyncio.create_task(self._no_speech_timeout())

    def _cancel_watchdog(self) -> None:
        if self._no_speech_watchdog and not self._no_speech_watchdog.done():
            self._no_speech_watchdog.cancel()
        self._no_speech_watchdog = None

    async def _no_speech_timeout(self) -> None:
        try:
            await asyncio.sleep(NO_SPEECH_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            return
        if self.turn_machine.state.value == "listening":
            logger.info("no_speech_timeout", call_session_id=self.call_session_id)
            await self._handle_no_speech_timeout()
