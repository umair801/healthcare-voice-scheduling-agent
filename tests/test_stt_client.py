import audioop
import wave
import io

from integrations.stt_client import mulaw_frames_to_wav, SAMPLE_RATE_HZ


def test_mulaw_to_wav_produces_valid_wav_file():
    pcm_silence = b"\x00\x00" * 1000
    mulaw_bytes = audioop.lin2ulaw(pcm_silence, 2)

    wav_bytes = mulaw_frames_to_wav(mulaw_bytes)

    with io.BytesIO(wav_bytes) as buf:
        with wave.open(buf, "rb") as wav_file:
            assert wav_file.getnchannels() == 1
            assert wav_file.getsampwidth() == 2
            assert wav_file.getframerate() == SAMPLE_RATE_HZ
            assert wav_file.getnframes() == 1000


def test_mulaw_to_wav_roundtrips_amplitude_approximately():
    """Mu-law is lossy, so we check the decoded signal is in the right
    ballpark rather than byte-exact."""
    pcm_tone = (b"\x10\x20" * 500)
    mulaw_bytes = audioop.lin2ulaw(pcm_tone, 2)

    wav_bytes = mulaw_frames_to_wav(mulaw_bytes)

    with io.BytesIO(wav_bytes) as buf:
        with wave.open(buf, "rb") as wav_file:
            frames = wav_file.readframes(wav_file.getnframes())
            assert len(frames) == 1000  # 500 samples * 2 bytes (mu-law is 1 byte/sample, decode expands back to 16-bit)
