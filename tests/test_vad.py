"""
Phase 2 tests: DebouncedVad frame-level debouncing logic.

Uses synthetic mu-law silence (zero-amplitude PCM encoded to mu-law) since
we don't have real speech audio fixtures in this repo. These tests prove
the debounce counters behave correctly, not that webrtcvad's underlying
speech classifier is accurate on real audio -- that gets verified against
recorded test calls in Phase 6.
"""
import audioop

from core.vad import DebouncedVad, ONSET_FRAMES_REQUIRED, SILENCE_FRAMES_REQUIRED

FRAME_SAMPLES = 160  # 20ms at 8000Hz


def silent_mulaw_frame() -> bytes:
    pcm_silence = b"\x00\x00" * FRAME_SAMPLES
    return audioop.lin2ulaw(pcm_silence, 2)


def test_pure_silence_never_triggers_onset():
    vad = DebouncedVad()
    frame = silent_mulaw_frame()

    for _ in range(100):
        result = vad.process_frame(frame)
        assert result.onset_detected is False


def test_pure_silence_triggers_silence_detected_exactly_once_at_threshold():
    vad = DebouncedVad()
    frame = silent_mulaw_frame()

    silence_flags = [vad.process_frame(frame).silence_detected for _ in range(SILENCE_FRAMES_REQUIRED + 10)]

    assert silence_flags.count(True) == 1
    assert silence_flags[SILENCE_FRAMES_REQUIRED - 1] is True


def test_reset_clears_counters():
    vad = DebouncedVad()
    frame = silent_mulaw_frame()

    for _ in range(SILENCE_FRAMES_REQUIRED - 1):
        vad.process_frame(frame)

    vad.reset()

    # After reset, it should take the full threshold again, not just 1 more frame
    result = vad.process_frame(frame)
    assert result.silence_detected is False


def test_malformed_frame_does_not_raise():
    vad = DebouncedVad()
    # Wrong-length payload (simulating a dropped/truncated packet)
    result = vad.process_frame(b"\x00\x01\x02")
    assert result.is_voiced is False
    assert result.onset_detected is False
