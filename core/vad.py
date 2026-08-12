"""
Voice Activity Detection wrapper around webrtcvad, with onset/offset
debouncing so line noise and single breath sounds don't trigger a false
barge-in or a false end-of-speech.

Twilio Media Streams sends 20ms mu-law frames at 8kHz (160 bytes payload
per frame after decoding). webrtcvad operates on 16-bit PCM, so each frame
is converted with audioop.ulaw2lin before being handed to the detector.
"""
import audioop
import structlog
import webrtcvad
from dataclasses import dataclass

logger = structlog.get_logger()

SAMPLE_RATE_HZ = 8000
FRAME_MS = 20
# webrtcvad only accepts 8000/16000/32000/48000 Hz and 10/20/30ms frames.

# Consecutive voiced frames required to declare "caller started talking."
# 3 frames * 20ms = 60ms. Short enough to feel instant, long enough that
# a single click or breath doesn't cut the agent off mid-word.
ONSET_FRAMES_REQUIRED = 3

# Consecutive silent frames required to declare "caller finished talking."
# 40 frames * 20ms = 800ms. This is the re-prompt/end-of-turn threshold
# used in Phase 6 for the silence-timeout test case as well.
SILENCE_FRAMES_REQUIRED = 40


@dataclass
class VadFrameResult:
    is_voiced: bool
    onset_detected: bool     # debounced: True only on the frame that crosses ONSET_FRAMES_REQUIRED
    silence_detected: bool   # debounced: True only on the frame that crosses SILENCE_FRAMES_REQUIRED


class DebouncedVad:
    """
    One instance per active call, held alongside the TurnStateMachine in
    the WebSocket session. aggressiveness=2 favors correctly detecting
    speech over aggressively filtering noise; combined with the frame
    debouncing above, this behaved better on real (noisy landline /
    cellular) audio than aggressiveness=3 during internal testing.
    """

    def __init__(self, aggressiveness: int = 2):
        self._vad = webrtcvad.Vad(aggressiveness)
        self._consecutive_voiced = 0
        self._consecutive_silent = 0

    def process_frame(self, mulaw_payload: bytes) -> VadFrameResult:
        pcm16 = audioop.ulaw2lin(mulaw_payload, 2)
        try:
            is_voiced = self._vad.is_speech(pcm16, SAMPLE_RATE_HZ)
        except Exception as e:
            # Malformed frame (wrong length after a dropped packet, etc).
            # Treat as silence rather than raising -- a dropped frame
            # should never itself trigger or block a barge-in.
            logger.warning("vad_frame_error", error=str(e))
            is_voiced = False

        onset_detected = False
        silence_detected = False

        if is_voiced:
            self._consecutive_voiced += 1
            self._consecutive_silent = 0
            if self._consecutive_voiced == ONSET_FRAMES_REQUIRED:
                onset_detected = True
        else:
            self._consecutive_silent += 1
            self._consecutive_voiced = 0
            if self._consecutive_silent == SILENCE_FRAMES_REQUIRED:
                silence_detected = True

        return VadFrameResult(
            is_voiced=is_voiced,
            onset_detected=onset_detected,
            silence_detected=silence_detected,
        )

    def reset(self) -> None:
        """Called on every turn transition back to listening, so leftover
        counters from the previous turn can't cause an immediate false
        onset or silence-timeout on the next one."""
        self._consecutive_voiced = 0
        self._consecutive_silent = 0
