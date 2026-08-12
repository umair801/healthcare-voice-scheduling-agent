# Turn-Taking / Barge-In State Machine

Six states, driven entirely by VAD (Voice Activity Detection) events over
raw Twilio Media Streams audio and TTS start/stop events. Implemented in
`core/turn_state_machine.py` (pure transition logic) and
`integrations/twilio_media_stream.py` (I/O: audio frames in, TTS audio out,
Twilio `clear` event to flush already-buffered playback).

```mermaid
stateDiagram-v2
    [*] --> idle

    idle --> speaking: agent_started_speaking
    idle --> listening: caller_started_talking

    speaking --> interrupted: caller_started_talking
    speaking --> listening: agent_finished_speaking
    speaking --> listening: error

    interrupted --> listening: interrupt_handled

    listening --> processing: caller_finished_talking
    listening --> processing: silence_timeout
    listening --> listening: error

    processing --> speaking: processing_complete
    processing --> interrupted: caller_started_talking
    processing --> listening: error
```

## Why "interrupted" is its own state, not a flag

An earlier design considered handling barge-in as a boolean check inside
the `speaking` state rather than a distinct state. That was rejected: a
distinct `interrupted` state gives the system a place to guarantee two
things happen in order, every time, with no race condition --

1. **Stop generating more audio.** The in-flight ElevenLabs stream is
   cancelled via `asyncio.Task.cancel()`, which closes the underlying
   HTTP stream immediately (see `elevenlabs_client.synthesize_stream`).
2. **Flush what's already in Twilio's playback buffer.** Cancelling our
   own stream stops us from *sending* more audio, but Twilio may already
   be holding a few hundred milliseconds of audio we sent before the
   barge-in was detected. The `clear` event flushes that buffer, so the
   cutoff is immediate from the caller's ear, not just from our side.

Only after both of those complete does the machine fire `interrupt_handled`
and move to `listening`. Collapsing this into a flag risked either step
being skipped under load, which would mean the agent audibly "catches up"
and finishes a half-second of a sentence after the caller has already
started talking over it -- exactly the failure mode described in the
job's v0.9 draft ("agent finishes its current sentence before responding").

## Debouncing (why barge-in doesn't fire on every breath)

Twilio sends 20ms mu-law frames. Firing `caller_started_talking` on the
first voiced frame would make the agent flinch on line noise or a single
breath sound. `core/vad.py` requires 3 consecutive voiced frames (60ms)
before declaring onset, and 40 consecutive silent frames (800ms) before
declaring the caller has finished talking. Both thresholds are named
constants (`ONSET_FRAMES_REQUIRED`, `SILENCE_FRAMES_REQUIRED`), not magic
numbers, and are covered by `tests/test_vad.py`.

## What this state machine does NOT do (by design, for now)

- It does not do partial-transcript "predictive" interruption (guessing
  the caller is about to interrupt before VAD confirms speech). Real
  barge-in on confirmed speech is the job requirement; predictive
  interruption is a further optimization, not part of Phase 2 scope.
- It does not currently distinguish "caller said something short like
  'okay' while agent was speaking" (backchannel) from a genuine
  interruption -- both trigger the same barge-in path today. Backchannel
  suppression is a candidate Phase 6 refinement once real call audio is
  available to tune against, rather than something to guess at with
  synthetic test frames.
