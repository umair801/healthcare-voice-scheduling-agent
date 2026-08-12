"""
Phase 5: core/calling_window.py outbound reminder calling-window check.
Pure function, no I/O.
"""
from datetime import datetime
from zoneinfo import ZoneInfo
import pytest

from core.calling_window import is_within_calling_window


CHICAGO = "America/Chicago"


def _utc(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo("UTC"))


def test_within_window_mid_afternoon():
    # 2026-01-15 19:00 UTC = 13:00 Chicago (CST, UTC-6) in January
    now = _utc(2026, 1, 15, 19, 0)
    assert is_within_calling_window(now, CHICAGO, "09:00", "19:00") is True


def test_before_window_early_morning():
    # 2026-01-15 12:00 UTC = 06:00 Chicago -- before the 09:00 start
    now = _utc(2026, 1, 15, 12, 0)
    assert is_within_calling_window(now, CHICAGO, "09:00", "19:00") is False


def test_after_window_late_evening():
    # 2026-01-15 02:00 UTC (Jan 15) = 20:00 Chicago on Jan 14 -- after the 19:00 end
    now = _utc(2026, 1, 15, 2, 0)
    assert is_within_calling_window(now, CHICAGO, "09:00", "19:00") is False


def test_exact_start_boundary_is_within_window():
    # 2026-01-15 15:00 UTC = 09:00 Chicago exactly
    now = _utc(2026, 1, 15, 15, 0)
    assert is_within_calling_window(now, CHICAGO, "09:00", "19:00") is True


def test_exact_end_boundary_is_not_within_window():
    # Window is [start, end) -- the end instant itself is excluded.
    # 2026-01-16 01:00 UTC = 19:00 Chicago (CST) exactly
    now = _utc(2026, 1, 16, 1, 0)
    assert is_within_calling_window(now, CHICAGO, "09:00", "19:00") is False


def test_naive_datetime_treated_as_utc():
    naive_now = datetime(2026, 1, 15, 19, 0)  # no tzinfo
    assert is_within_calling_window(naive_now, CHICAGO, "09:00", "19:00") is True


def test_different_timezone_new_york():
    # 2026-01-15 19:00 UTC = 14:00 New York (EST, UTC-5) in January
    now = _utc(2026, 1, 15, 19, 0)
    assert is_within_calling_window(now, "America/New_York", "09:00", "19:00") is True


def test_invalid_window_start_after_end_raises():
    now = _utc(2026, 1, 15, 19, 0)
    with pytest.raises(ValueError):
        is_within_calling_window(now, CHICAGO, "19:00", "09:00")


def test_invalid_window_start_equals_end_raises():
    now = _utc(2026, 1, 15, 19, 0)
    with pytest.raises(ValueError):
        is_within_calling_window(now, CHICAGO, "09:00", "09:00")


def test_daylight_saving_summer_offset():
    # 2026-07-15 18:00 UTC = 13:00 Chicago (CDT, UTC-5 in summer) --
    # confirms zoneinfo DST handling, not a fixed UTC offset assumption.
    now = _utc(2026, 7, 15, 18, 0)
    assert is_within_calling_window(now, CHICAGO, "09:00", "19:00") is True
