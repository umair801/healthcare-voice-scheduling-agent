# Healthcare Voice Scheduling Agent

An autonomous AI voice agent that answers a clinic's phone line, verifies caller identity against an EHR-pattern patient record, books or reschedules appointments, and hands off to staff the moment a call needs a human, whether that's an urgent symptom, a caller who explicitly asks for one, or a caller the agent simply cannot understand after repeated attempts.

Built on raw Twilio Media Streams (not a managed voice platform), so the turn-taking and barge-in behavior below is something this project actually implements, not something a vendor handled underneath it.

## Business Outcomes

| Outcome | How it's achieved |
|---|---|
| Callers get a real barge-in experience | Agent stops speaking mid-sentence the instant the caller starts talking, not after finishing the current sentence |
| Zero PHI read back over the phone by mistake | Field-level access rules enforced in the data layer itself, not left to prompt discipline |
| No double-booked or duplicate appointments | Every write is idempotent (retry-safe) and audited with before/after state |
| Bilingual coverage without a second deployment | English/Spanish detected from the caller's first turn and carried through the whole call |
| Urgent calls reach a human immediately | Symptom/human-request keyword triage checked on every turn, before any other logic runs |
| No PHI left on an answering machine | Twilio answering-machine detection gates a separate, deliberately narrower voicemail script |
| Calls never dial patients at 2am | Outbound reminder calls are structurally blocked outside a configured local-time window, not just discouraged by convention |
| Silence and garbled audio don't dead-end the call | Both trigger a contextual re-prompt, with escalation after repeated failures instead of an infinite loop |

## System Architecture

```mermaid
flowchart TB
    Caller["Caller"] -->|PSTN| Twilio["Twilio Voice"]
    Twilio -->|"POST /voice/incoming-call"| API["FastAPI (api/voice_router.py)"]
    API -->|TwiML: Connect/Stream| Twilio
    Twilio <-->|"WS /voice/media-stream<br/>20ms mu-law frames"| MSS["MediaStreamSession<br/>(integrations/twilio_media_stream.py)"]

    MSS --> TSM["TurnStateMachine<br/>(barge-in, 6 states)"]
    MSS --> VAD["DebouncedVad"]
    MSS -->|transcript| CA["ConversationAgent<br/>(agents/conversation_agent.py)"]
    CA --> IVA["IdentityVerificationAgent"]
    CA --> ASA["AppointmentSetterAgent"]
    CA --> ESC["core/escalation.py<br/>+ core/wrong_number.py"]

    MSS -->|STT| OpenAI["OpenAI Whisper + gpt-4o-mini"]
    MSS -->|TTS stream| ElevenLabs["ElevenLabs (EN/ES voices)"]
    CA -->|governed read/write| DB["core/database.py<br/>FIELD_ACCESS_RULES + audit_log"]
    DB --> Supabase[("Supabase / Postgres<br/>EHR-pattern schema")]

    MSS -->|"transfer_call()"| TwilioREST["integrations/twilio_rest_client.py"]
    TwilioREST -->|"REST: update call TwiML"| Twilio
    Twilio -->|whisper + bridge| Staff["Human staff line"]

    Cron["Scheduled job (Railway cron)"] --> ORC["notifications/outbound_reminder_caller.py"]
    ORC -->|"only inside calling window"| TwilioREST
    TwilioREST -->|outbound call| Patient["Patient phone"]
```

## Agent Pipeline

| Stage | Component | Responsibility |
|---|---|---|
| Call answered | `api/voice_router.py` | Returns TwiML, opens the Media Stream WebSocket |
| Turn-taking | `core/turn_state_machine.py` + `core/vad.py` | Tracks who has the floor; detects barge-in and end-of-speech |
| Transcription | `integrations/stt_client.py` | mu-law → WAV → Whisper; auto-detects language on the caller's first turn only |
| Safety triage | `core/escalation.py`, `core/wrong_number.py` | Checked before anything else, every turn: urgent symptom, human request, or wrong number |
| Identity | `agents/identity_verification_agent.py` | Two-field match (name + DOB) against the patient record found by caller ANI; DOB is never read back |
| Scheduling | `agents/appointment_setter_agent.py` | Finds the next open slot, proposes it, writes only after explicit "yes" |
| No-input handling | `agents/conversation_agent.py::handle_no_input` | Silence or unusable audio → contextual re-prompt → escalate after repeated failures |
| Escalation/handoff | `integrations/twilio_rest_client.py` | Live REST transfer with a staff-only whisper message; caller never hears it |
| Outbound reminders | `notifications/outbound_reminder_caller.py` | Quiet-hours-gated; branches on Twilio AMD result to a PHI-safe voicemail or full reminder |

## Tech Stack

| Layer | Choice |
|---|---|
| API framework | FastAPI + Uvicorn |
| Telephony | Twilio Voice, Twilio Media Streams (raw WebSocket, not a managed conversational layer) |
| Speech-to-text | OpenAI Whisper (`whisper-1`) |
| Structured extraction | OpenAI `gpt-4o-mini`, JSON-mode, temperature 0 |
| Text-to-speech | ElevenLabs, streaming mu-law 8kHz output, separate EN/ES voice profiles |
| Data layer | Supabase (Postgres), field-level access rules and audit logging enforced in application code |
| Deployment | Docker, Railway (`railway.json`), health-checked at `/health` |
| Testing | pytest + pytest-asyncio, 128 tests, no live API keys required |

**Orchestration note:** the conversation pipeline is a hand-rolled, deterministic stage dispatcher (`CallGraphState` + `ConversationAgent.handle_turn`), not a LangGraph `StateGraph`. `langgraph`/`langchain` were in `requirements.txt` from the original scaffolding but were never actually used by any code path, so they've been removed. For a linear stage machine with a handful of escape hatches (escalate, wrong-number, no-input), a plain Python dispatcher was the pragmatic choice: fewer moving parts, no framework-imposed latency in a barge-in-sensitive hot path, and every transition is a single `if` a reviewer can read top to bottom. If a specific opportunity calls for LangGraph explicitly (e.g. a job post that screens for it), that's a scoped follow-up, not a retrofit to bolt on speculatively here.

## API Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Service info |
| GET | `/health` | Railway health check |
| POST | `/voice/incoming-call` | Twilio inbound webhook; returns TwiML opening the Media Stream |
| WS | `/voice/media-stream` | Bidirectional audio for the live call |
| POST | `/voice/whisper` | Fetched by Twilio when the staff line answers a transfer; text is staff-only, caller never hears it |
| POST | `/voice/reminder-call` | Fetched by Twilio when an outbound reminder call connects; branches on `AnsweredBy` to a full reminder or a PHI-safe voicemail |

`notifications/outbound_reminder_caller.py` is invoked by a scheduled job (not itself an HTTP endpoint) — see Key Features below.

## Key Features

Real barge-in, not a fixed queue. A dedicated `interrupted` state (not a boolean flag) guarantees the TTS stream is cancelled and Twilio's playback buffer is flushed, in that order, every time, before the caller ever gets the floor back.

EHR-pattern data layer with field-level access control. `FIELD_ACCESS_RULES` in `core/database.py` decides what a voice agent may ever say aloud — insurance and address are write-only, DOB is read-masked (comparison only, never spoken). A defense-in-depth check (`assert_no_write_only_leak`) runs before every TTS payload as a second line of defense against an accidental leak.

Confirmation-before-commit. The agent never recites a full record back to a caller; it confirms only the single new fact being written ("booking you with Dr. Ahmed, Tuesday 2pm, is that right?") and writes nothing until the caller explicitly agrees.

Bilingual from the first turn. Language is detected from the caller's own first utterance (no forced menu, no "press 2 for Spanish") and carried through STT, LLM extraction, and TTS for the rest of the call.

Escalation triage on every turn. Urgent-symptom and human-request keyword detection runs before stage-specific logic, so a caller who opens with a medical emergency is pulled out of intake immediately rather than being made to finish giving their name first.

PHI-safe outbound calling. Reminder calls are only placed inside a configurable local-time window (Twilio is never even invoked outside it), and voicemail always gets first-name-and-callback-number only — provider name, appointment time, and anything insurance-related are withheld from voicemail even though they're otherwise allowed on a live call.

Graceful degradation on real-call messiness. Silence and unintelligible audio get a contextual re-prompt (not dead air, not a guess), and a caller who dialed the wrong number gets an apology and a clean hangup rather than being pushed through identity verification against a record that isn't theirs.

## Failure Modes Handled

**EHR-pattern data layer.** A naive implementation would let any agent write directly to a generic CRM object with no idempotency key, so a retried webhook or a duplicate LangGraph-style node execution could double-book the same slot, and nothing would distinguish "the agent wrote this" from "someone edited it by hand." Here, every write goes through a single choke point (`write_with_audit`) that is idempotent on a caller-supplied key and produces an append-only audit row with before/after state.

**Turn-taking / barge-in.** A naive implementation checks "is the agent currently speaking" as a boolean and, on detecting caller speech, just stops appending new audio to the outbound queue — the caller still hears the tail end of whatever Twilio already buffered, so the agent sounds like it's talking over them for a beat. Here, barge-in is a distinct `interrupted` state that guarantees the TTS task is cancelled AND a Twilio `clear` event flushes the already-buffered audio, in that order, before the caller gets the floor.

**Identity verification / confirmation-before-commit.** A naive implementation would read back the full patient record ("I have you as Maria Lopez, born April 12 1990, at 123 Oak Street...") to confirm a match, leaking address and effectively insurance-adjacent PHI over an unauthenticated phone line to whoever happens to be holding that number. Here, only two low-sensitivity fields are ever asked for, DOB is compared server-side and never spoken, and the only thing ever confirmed aloud is the single new fact being written.

**Language handling.** A naive implementation forces a DTMF menu ("press 2 for Spanish") or repeats the English prompt more slowly when it doesn't understand, both of which are a bad experience for a caller who simply speaks a different language. Here, language is detected from the caller's actual first utterance and the whole call — STT, LLM extraction, TTS voice — switches over transparently.

**Escalation, quiet-hours, and PHI-safe outbound.** A naive implementation either has no escalation path at all (an urgent symptom just continues through normal appointment intake) or has a cron job that dials patients whenever it happens to run, and reads the full appointment reason onto whatever answers, including a shared household voicemail. Here, safety-critical keyword triage runs before any other logic on every turn, outbound calls are structurally blocked outside a local-time window (not just discouraged), and voicemail gets a deliberately narrower script than a live human ever would.

**Real-call messiness.** A naive implementation either treats silence as if the caller said nothing meaningful (silently reprocessing an empty string through the same LLM extraction call, wasting a network round-trip on garbage) or loops forever on the same question when it can't understand the caller, never escalating. Here, silence and unusable audio are detected before they ever reach the conversation logic, both get a contextual re-prompt repeating exactly what the agent needs to hear, and the call escalates to a human after repeated failures instead of looping indefinitely. A caller who dialed the wrong number gets a graceful, no-transfer-needed exit rather than being pushed through an identity check against a record that was never theirs.

## Running Locally

```bash
cp .env.example .env   # fill in Twilio, ElevenLabs, OpenAI, Supabase, and HUMAN_TRANSFER_NUMBER
pip install -r requirements.txt
python main.py
```

```bash
pytest tests/ -q   # 128 tests, no live API keys required
```

## Deployment

Docker image builds via the included `Dockerfile`; `railway.json` configures a Railway deployment with a `/health` check and automatic restart on failure. Twilio's Voice webhook should point at `POST {BASE_URL}/voice/incoming-call`.
