"""
Phase 5: HTTP-level tests for the new /voice/whisper and
/voice/reminder-call webhook endpoints in api/voice_router.py. Uses a
bare FastAPI app wrapping just the router (not api/main.py's app), so
these tests don't trigger main.py's lifespan Supabase connectivity check.
Network-dependent lookups (read_governed) are monkeypatched.
"""
from datetime import datetime, timezone
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.enums import EscalationReason
import api.voice_router as voice_router_module


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(voice_router_module.router)
    return TestClient(app)


# ------------------------------------------------------------------
# /voice/whisper
# ------------------------------------------------------------------

def test_whisper_urgent_symptom_reason_returns_matching_text(client):
    response = client.post("/voice/whisper", params={"reason": EscalationReason.URGENT_SYMPTOM.value})

    assert response.status_code == 200
    assert "urgent symptoms" in response.text
    assert "<Say" in response.text


def test_whisper_unknown_reason_falls_back_without_error(client):
    response = client.post("/voice/whisper", params={"reason": "not_a_real_reason"})

    assert response.status_code == 200
    assert "<Say" in response.text  # falls back to CALLER_REQUESTED_HUMAN text, doesn't 500


def test_whisper_missing_reason_defaults_to_caller_requested_human(client):
    response = client.post("/voice/whisper")

    assert response.status_code == 200
    assert "staff member" in response.text


# ------------------------------------------------------------------
# /voice/reminder-call
# ------------------------------------------------------------------

APPOINTMENT = {
    "id": "appt-1",
    "patient_id": "patient-1",
    "provider_id": "provider-1",
    "start_time": datetime(2026, 8, 20, 14, 0, tzinfo=timezone.utc).isoformat(),
    "status": "confirmed",
}
PATIENT = {"id": "patient-1", "first_name": "Maria", "language": "en"}
PROVIDER = {"id": "provider-1", "name": "Dr. Ahmed"}


async def _fake_read_governed(table, filters):
    if table == "appointments" and filters.get("id") == "appt-1":
        return APPOINTMENT
    if table == "patients" and filters.get("id") == "patient-1":
        return PATIENT
    if table == "providers" and filters.get("id") == "provider-1":
        return PROVIDER
    return None


def test_reminder_call_answered_by_human_includes_full_details(client, monkeypatch):
    monkeypatch.setattr(voice_router_module, "read_governed", _fake_read_governed)

    response = client.post(
        "/voice/reminder-call",
        params={"appointment_id": "appt-1"},
        data={"AnsweredBy": "human"},
    )

    assert response.status_code == 200
    assert "Maria" in response.text
    assert "Dr. Ahmed" in response.text  # provider name spoken -- allowed to a live human


def test_reminder_call_voicemail_excludes_provider_and_appointment_time(client, monkeypatch):
    monkeypatch.setattr(voice_router_module, "read_governed", _fake_read_governed)

    response = client.post(
        "/voice/reminder-call",
        params={"appointment_id": "appt-1"},
        data={"AnsweredBy": "machine_end_beep"},
    )

    assert response.status_code == 200
    assert "Maria" in response.text
    assert "Dr. Ahmed" not in response.text, "Provider name must never be spoken on voicemail"
    assert "August" not in response.text, "Appointment date/time must never be spoken on voicemail"


def test_reminder_call_unknown_answered_by_treated_as_voicemail_fail_closed(client, monkeypatch):
    monkeypatch.setattr(voice_router_module, "read_governed", _fake_read_governed)

    response = client.post(
        "/voice/reminder-call",
        params={"appointment_id": "appt-1"},
        data={"AnsweredBy": "unknown"},
    )

    assert response.status_code == 200
    assert "Dr. Ahmed" not in response.text
    assert "August" not in response.text


def test_reminder_call_fax_treated_as_voicemail(client, monkeypatch):
    monkeypatch.setattr(voice_router_module, "read_governed", _fake_read_governed)

    response = client.post(
        "/voice/reminder-call",
        params={"appointment_id": "appt-1"},
        data={"AnsweredBy": "fax"},
    )

    assert response.status_code == 200
    assert "Dr. Ahmed" not in response.text


def test_reminder_call_missing_appointment_id_hangs_up_safely(client):
    response = client.post("/voice/reminder-call", data={"AnsweredBy": "human"})

    assert response.status_code == 200
    assert "<Hangup" in response.text
    assert "<Say" not in response.text


def test_reminder_call_appointment_not_found_hangs_up_safely(client, monkeypatch):
    async def _fake_read_governed_not_found(table, filters):
        return None

    monkeypatch.setattr(voice_router_module, "read_governed", _fake_read_governed_not_found)

    response = client.post(
        "/voice/reminder-call",
        params={"appointment_id": "does-not-exist"},
        data={"AnsweredBy": "human"},
    )

    assert response.status_code == 200
    assert "<Hangup" in response.text
    assert "<Say" not in response.text
