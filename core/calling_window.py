"""
Outbound calling window check (Phase 5). Pure function, no I/O: given a
UTC instant and an IANA timezone name, decides whether an outbound
reminder call is permitted right now.

This is intentionally evaluated against the RECIPIENT's local time
(settings.clinic_timezone is used as a stand-in for "the patient's local
time" -- see notifications/outbound_reminder_caller.py docstring for why
that's an accepted simplification here), not the server's local time and
not UTC. A job that runs at 03:00 UTC must not place a call to a patient
whose local clock reads 10pm.
"""
from datetime import datetime, time
from zoneinfo import ZoneInfo


def _parse_hhmm(value: str) -> time:
    hour_str, minute_str = value.split(":")
    return time(hour=int(hour_str), minute=int(minute_str))


def is_within_calling_window(
    now_utc: datetime,
    timezone_name: str,
    start_local: str,
    end_local: str,
) -> bool:
    """
    now_utc must be timezone-aware (tzinfo set); naive datetimes are
    treated as already UTC to avoid a silent wrong-timezone bug, but
    callers should pass an aware datetime.

    start_local/end_local are "HH:MM" 24h strings. The window is treated
    as [start, end) -- a call at exactly the end boundary is NOT placed.
    Does not handle a window that wraps midnight (e.g. start > end);
    clinic reminder windows are always same-day daytime windows, so this
    is asserted rather than silently handled.
    """
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=ZoneInfo("UTC"))

    local_now = now_utc.astimezone(ZoneInfo(timezone_name))
    window_start = _parse_hhmm(start_local)
    window_end = _parse_hhmm(end_local)

    if window_start >= window_end:
        raise ValueError(
            f"Calling window start ({start_local}) must be before end "
            f"({end_local}); midnight-wrapping windows are not supported."
        )

    local_time = local_now.time()
    return window_start <= local_time < window_end
