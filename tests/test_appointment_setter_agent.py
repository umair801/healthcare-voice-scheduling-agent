from datetime import datetime, timedelta

from agents.appointment_setter_agent import (
    appointment_setter_agent,
    SLOT_MINUTES,
    BUSINESS_START_HOUR,
    BUSINESS_END_HOUR,
)


def test_finds_first_slot_when_calendar_is_empty():
    after = datetime(2026, 8, 17, 10, 0)  # a Monday, 10am
    slot = appointment_setter_agent.find_next_available([], after)

    assert slot is not None
    start, end = slot
    assert start >= after
    assert start.hour >= BUSINESS_START_HOUR
    assert end == start + timedelta(minutes=SLOT_MINUTES)


def test_skips_slot_that_overlaps_existing_appointment():
    after = datetime(2026, 8, 17, 9, 0)
    existing = [
        {
            "start_time": "2026-08-17T09:00:00",
            "end_time": "2026-08-17T09:30:00",
            "status": "confirmed",
        }
    ]
    slot = appointment_setter_agent.find_next_available(existing, after)

    assert slot is not None
    start, end = slot
    # Must not overlap the 9:00-9:30 booked slot
    assert not (start < datetime(2026, 8, 17, 9, 30) and end > datetime(2026, 8, 17, 9, 0))
    assert start == datetime(2026, 8, 17, 9, 30)


def test_cancelled_appointment_does_not_block_slot():
    after = datetime(2026, 8, 17, 9, 0)
    existing = [
        {
            "start_time": "2026-08-17T09:00:00",
            "end_time": "2026-08-17T09:30:00",
            "status": "cancelled",
        }
    ]
    slot = appointment_setter_agent.find_next_available(existing, after)

    assert slot is not None
    start, _ = slot
    # Cancelled appointment frees the slot back up -- should get 9:00, not 9:30
    assert start == datetime(2026, 8, 17, 9, 0)


def test_after_business_hours_rolls_to_next_day():
    after = datetime(2026, 8, 17, 18, 0)  # 6pm, after BUSINESS_END_HOUR
    slot = appointment_setter_agent.find_next_available([], after)

    assert slot is not None
    start, _ = slot
    assert start.day == 18
    assert start.hour == BUSINESS_START_HOUR


def test_fully_booked_day_rolls_to_next_day():
    after = datetime(2026, 8, 17, 9, 0)
    existing = []
    cursor = datetime(2026, 8, 17, BUSINESS_START_HOUR, 0)
    day_end = datetime(2026, 8, 17, BUSINESS_END_HOUR, 0)
    while cursor < day_end:
        existing.append({
            "start_time": cursor.isoformat(),
            "end_time": (cursor + timedelta(minutes=SLOT_MINUTES)).isoformat(),
            "status": "confirmed",
        })
        cursor += timedelta(minutes=SLOT_MINUTES)

    slot = appointment_setter_agent.find_next_available(existing, after)

    assert slot is not None
    start, _ = slot
    assert start.day == 18


def test_returns_none_when_no_slot_in_horizon():
    after = datetime(2026, 8, 17, 9, 0)
    # Book every slot for the entire 14-day search horizon
    existing = []
    cursor = after.replace(hour=BUSINESS_START_HOUR, minute=0)
    for _ in range(14):
        day_cursor = cursor
        day_end = cursor.replace(hour=BUSINESS_END_HOUR)
        while day_cursor < day_end:
            existing.append({
                "start_time": day_cursor.isoformat(),
                "end_time": (day_cursor + timedelta(minutes=SLOT_MINUTES)).isoformat(),
                "status": "confirmed",
            })
            day_cursor += timedelta(minutes=SLOT_MINUTES)
        cursor += timedelta(days=1)

    slot = appointment_setter_agent.find_next_available(existing, after, days_to_search=14)
    assert slot is None


def test_speakable_offer_contains_only_provider_and_time():
    pending = appointment_setter_agent.build_pending_appointment(
        provider_id="provider-1",
        provider_name="Dr. Ahmed",
        start_time=datetime(2026, 8, 18, 14, 0),
        end_time=datetime(2026, 8, 18, 14, 30),
    )
    offer_text = appointment_setter_agent.speakable_offer(pending)

    assert "Dr. Ahmed" in offer_text
    assert "Tuesday" in offer_text or "August" in offer_text
    assert "?" in offer_text
    assert len(offer_text) < 200


def test_pending_appointment_has_idempotency_key():
    pending = appointment_setter_agent.build_pending_appointment(
        provider_id="provider-1",
        provider_name="Dr. Ahmed",
        start_time=datetime(2026, 8, 18, 14, 0),
        end_time=datetime(2026, 8, 18, 14, 30),
    )
    assert pending.idempotency_key
    assert len(pending.idempotency_key) > 10
