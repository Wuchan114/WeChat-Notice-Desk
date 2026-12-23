"""Small time helpers. All user-facing schedule times use the app timezone."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_now_iso() -> str:
    return utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")


def epoch_to_iso(epoch_seconds: int) -> str:
    return datetime.fromtimestamp(int(epoch_seconds), tz=UTC).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def epoch_to_local_iso(epoch_seconds: int, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(int(epoch_seconds), tz=UTC).astimezone(tz).isoformat(timespec="seconds")


def local_now(tz: ZoneInfo) -> datetime:
    return datetime.now(tz)


def local_now_naive_iso(tz: ZoneInfo) -> str:
    return datetime.now(tz).replace(tzinfo=None, microsecond=0).isoformat(timespec="seconds")


def parse_local_iso(value: str) -> datetime:
    """Parse a stored local ISO string into a naive datetime."""

    return datetime.fromisoformat(str(value))


def parse_user_datetime(value: str, tz: ZoneInfo) -> datetime:
    """Parse datetime-local / ISO input and return an aware datetime in tz."""

    raw = str(value or "").strip()
    if not raw:
        raise ValueError("时间不能为空")
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


def to_local_naive_iso(parsed: datetime, tz: ZoneInfo) -> str:
    """Convert an aware datetime to the canonical stored local ISO form."""

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz).replace(tzinfo=None, microsecond=0).isoformat(timespec="seconds")


def normalize_ai_time(value: str | None, tz: ZoneInfo, *, all_day: bool = False) -> str | None:
    """Normalize a model-provided time to stored local form.

    Date-only input (YYYY-MM-DD) is accepted and kept as a date. Aware
    datetimes are converted to the app timezone. Naive datetimes are treated
    as app-local wall time. Invalid values return None rather than guessing.
    """

    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        date_only = date.fromisoformat(raw)
        return date_only.isoformat()
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    if all_day:
        return parsed.astimezone(tz).date().isoformat()
    return to_local_naive_iso(parsed, tz)


def date_only_or_local(value: str) -> datetime:
    """Parse a stored date or local datetime into a naive local datetime."""

    raw = str(value)
    if len(raw) == 10:
        return datetime.combine(date.fromisoformat(raw), datetime.min.time())
    return datetime.fromisoformat(raw)


def add_days_to_date_str(value: str, days: int) -> str:
    return (date.fromisoformat(value) + timedelta(days=days)).isoformat()


def human_duration(seconds: int) -> str:
    if seconds % 3600 == 0:
        return f"{seconds // 3600} 小时"
    if seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    return f"{seconds} 秒"
