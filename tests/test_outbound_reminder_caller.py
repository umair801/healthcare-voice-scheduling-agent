"""
Phase 5: notifications/outbound_reminder_caller.py. Twilio's REST client
is monkeypatched so no real outbound call is ever placed; the point of
these tests is proving the quiet-hours gate structurally prevents
twilio_rest_client.place_outbound_call from being called at all when
outside the configured window, not just that a call is discouraged.
"""
from datetime import datetime
from zoneinfo import ZoneInfo
import pytest

from core.enums import ReminderCallOutcome
from notifications.outbound_reminder_caller import outbound_reminder_caller
import integrations.twilio_rest_client as twilio_rest_client_module


def _utc(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo("UTC"))


def test_call_deferred_outside_calling_window_and_twilio_never_invoked(monkeypatch):
    calls_made = {"count": 0}

    def _fake_place_outbound_call(to_number, twiml_url):
        calls_made["count"] += 1
        return "CA_should_not_happen"

    monkeypatch.setattr(
        twilio_rest_client_module.twilio_rest_client, "place_outbound_call", _fake_place_outbound_call
    )

    # 02:00 UTC on Jan 15 = ~20:00 Chicago on Jan 14 -- well outside any
    # reasonable 9am-7pm default window.
    outside_window_now = _utc(2026, 1, 15, 2, 0)

    result = outbound_reminder_caller.place_reminder_call(
        patient_phone_number="+15125550100",
        appointment_id="appt-1",
        now=outside_window_now,
    )

    assert result["outcome"] == ReminderCallOutcome.DEFERRED_QUIET_HOURS
    assert result["call_sid"] is None
    assert calls_made["count"] == 0, "Twilio must not be invoked at all outside the calling window"


def test_call_initiated_inside_calling_window(monkeypatch):
    def _fake_place_outbound_call(to_number, twiml_url):
        assert to_number == "+15125550100"
        assert "appointment_id=appt-1" in twiml_url
        return "CA123"

    monkeypatch.setattr(
        twilio_rest_client_module.twilio_rest_client, "place_outbound_call", _fake_place_outbound_call
    )

    # 19:00 UTC = 13:00 Chicago (CST) -- comfortably inside the default window.
    inside_window_now = _utc(2026, 1, 15, 19, 0)

    result = outbound_reminder_caller.place_reminder_call(
        patient_phone_number="+15125550100",
        appointment_id="appt-1",
        now=inside_window_now,
    )

    assert result["outcome"] == ReminderCallOutcome.INITIATED
    assert result["call_sid"] == "CA123"


def test_call_failed_when_twilio_raises(monkeypatch):
    def _raising_place_outbound_call(to_number, twiml_url):
        raise RuntimeError("Twilio API error")

    monkeypatch.setattr(
        twilio_rest_client_module.twilio_rest_client, "place_outbound_call", _raising_place_outbound_call
    )

    inside_window_now = _utc(2026, 1, 15, 19, 0)

    result = outbound_reminder_caller.place_reminder_call(
        patient_phone_number="+15125550100",
        appointment_id="appt-1",
        now=inside_window_now,
    )

    assert result["outcome"] == ReminderCallOutcome.FAILED
    assert result["call_sid"] is None


@pytest.mark.asyncio
async def test_find_appointments_needing_reminder_queries_confirmed_status_and_time_window(monkeypatch):
    captured = {}

    class _FakeQuery:
        def __init__(self):
            self.filters = {}

        def select(self, *_args, **_kwargs):
            return self

        def eq(self, field, value):
            self.filters[field] = value
            return self

        def gte(self, field, value):
            captured["gte"] = (field, value)
            return self

        def lt(self, field, value):
            captured["lt"] = (field, value)
            return self

        def execute(self):
            captured["filters"] = self.filters
            return type("Result", (), {"data": [{"id": "appt-1"}]})()

    class _FakeSupabase:
        def table(self, name):
            captured["table"] = name
            return _FakeQuery()

    import notifications.outbound_reminder_caller as reminder_module
    monkeypatch.setattr(reminder_module, "supabase", _FakeSupabase())

    now = _utc(2026, 1, 15, 12, 0)
    result = await outbound_reminder_caller.find_appointments_needing_reminder(now=now)

    assert result == [{"id": "appt-1"}]
    assert captured["table"] == "healthscheduler_appointments"
    assert captured["filters"] == {"status": "confirmed"}
    assert captured["gte"][0] == "start_time"
    assert captured["lt"][0] == "start_time"
