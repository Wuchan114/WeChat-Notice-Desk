"""Local calendar events and .ics export."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from icalendar import Alarm
from icalendar import Calendar as ICalCalendar
from icalendar import Event as ICalEvent

from .db import Database
from .timeutil import (
    parse_user_datetime,
    to_local_naive_iso,
    utc_now,
    utc_now_iso,
)


class CalendarError(ValueError):
    """Invalid local calendar operation."""


class NoScheduleTimeError(CalendarError):
    """A notice has no explicit time and cannot be turned into an event."""


def _default_end(start: str, all_day: bool) -> str:
    if all_day:
        return start
    return (datetime.fromisoformat(start) + timedelta(hours=1)).isoformat(timespec="seconds")


def normalize_reminders(value: Any) -> list[int]:
    if value is None:
        return [60]
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, (list, tuple)):
        return [60]
    result: list[int] = []
    for item in value:
        try:
            minutes = int(item)
        except (TypeError, ValueError):
            continue
        # 0 means "no reminder"; a zero-minute VALARM is not useful here.
        if 0 < minutes <= 60 * 24 * 30 and minutes not in result:
            result.append(minutes)
    return sorted(result, reverse=True)


def normalize_event_times(
    *,
    start_at: str,
    end_at: str | None,
    all_day: bool,
    tz: ZoneInfo,
) -> tuple[str, str, bool]:
    """Normalize user/LLM times into stored local form.

    Timed values become local naive ISO strings. All-day values become
    ``YYYY-MM-DD`` and their end is inclusive. A date-only start always makes
    the event all-day.
    """

    raw_start = str(start_at or "").strip()
    if not raw_start:
        raise CalendarError("开始时间不能为空")
    start_is_date_only = len(raw_start) == 10
    if start_is_date_only:
        try:
            start_date = date.fromisoformat(raw_start)
        except ValueError as exc:
            raise CalendarError("开始时间格式不正确") from exc
        start = start_date.isoformat()
        all_day = True
    elif all_day:
        try:
            parsed = parse_user_datetime(raw_start, tz)
            start = parsed.date().isoformat()
        except ValueError as exc:
            raise CalendarError("开始日期格式不正确") from exc
    else:
        try:
            parsed = parse_user_datetime(raw_start, tz)
            start = to_local_naive_iso(parsed, tz)
        except ValueError as exc:
            raise CalendarError("开始时间格式不正确") from exc

    raw_end = str(end_at or "").strip()
    if all_day:
        if not raw_end:
            end = start
        elif len(raw_end) == 10:
            try:
                end = date.fromisoformat(raw_end).isoformat()
            except ValueError as exc:
                raise CalendarError("结束日期格式不正确") from exc
        else:
            try:
                end = parse_user_datetime(raw_end, tz).date().isoformat()
            except ValueError as exc:
                raise CalendarError("结束日期格式不正确") from exc
        if end < start:
            raise CalendarError("结束日期不能早于开始日期")
        return start, end, True

    if raw_end:
        if len(raw_end) == 10:
            raise CalendarError("定时日程的结束时间需要包含具体时间")
        try:
            parsed_end = parse_user_datetime(raw_end, tz)
            end = to_local_naive_iso(parsed_end, tz)
        except ValueError as exc:
            raise CalendarError("结束时间格式不正确") from exc
    else:
        end = _default_end(start, False)
    if datetime.fromisoformat(end) <= datetime.fromisoformat(start):
        raise CalendarError("结束时间必须晚于开始时间")
    return start, end, False


def build_ics(events: list[dict[str, Any]], tz: ZoneInfo) -> bytes:
    """Serialize events to RFC 5545 iCalendar (UTF-8)."""

    cal = ICalCalendar()
    cal.add("prodid", "-//WeChat Notice Assistant//Local Calendar//CN")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("method", "PUBLISH")
    cal.add("x-wr-calname", "群通知日程")
    cal.add("x-wr-timezone", tz.key)
    stamp = utc_now()

    for stored in events:
        event = ICalEvent()
        event.add("uid", str(stored.get("uid") or f"{uuid.uuid4().hex}@wechat-notice.local"))
        event.add("dtstamp", stamp)
        event.add("last-modified", stamp)
        event.add("summary", str(stored.get("title") or "未命名日程"))
        description = str(stored.get("description") or "")
        if description:
            event.add("description", description)
        if stored.get("location"):
            event.add("location", str(stored["location"]))
        if stored.get("url"):
            event.add("url", str(stored["url"]))
        event.add("status", "CONFIRMED")
        event.add("transp", "OPAQUE")

        if stored.get("all_day"):
            start_date = date.fromisoformat(str(stored["start_at"]))
            end_inclusive = date.fromisoformat(str(stored.get("end_at") or stored["start_at"]))
            event.add("dtstart", start_date)
            # iCalendar DTEND is exclusive.
            event.add("dtend", end_inclusive + timedelta(days=1))
        else:
            start_naive = datetime.fromisoformat(str(stored["start_at"]))
            end_naive = datetime.fromisoformat(
                str(stored.get("end_at") or _default_end(str(stored["start_at"]), False))
            )
            event.add("dtstart", start_naive.replace(tzinfo=tz))
            event.add("dtend", end_naive.replace(tzinfo=tz))

        for minutes in normalize_reminders(stored.get("reminder_minutes")):
            alarm = Alarm()
            alarm.add("action", "DISPLAY")
            alarm.add("description", str(stored.get("title") or "日程提醒"))
            alarm.add("trigger", timedelta(minutes=-minutes))
            event.add_component(alarm)
        cal.add_component(event)
    return cal.to_ical()


class CalendarService:
    def __init__(self, db: Database, tz: ZoneInfo) -> None:
        self.db = db
        self.tz = tz

    def create_event(
        self,
        *,
        title: str,
        start_at: str,
        end_at: str | None = None,
        all_day: bool = False,
        description: str = "",
        location: str = "",
        url: str = "",
        reminder_minutes: list[int] | None = None,
        source: str = "manual",
        notice_id: int | None = None,
        uid: str | None = None,
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        if not clean_title:
            raise CalendarError("日程标题不能为空")
        start, end, is_all_day = normalize_event_times(
            start_at=start_at, end_at=end_at, all_day=all_day, tz=self.tz
        )
        now = utc_now_iso()
        event = {
            "notice_id": notice_id,
            "title": clean_title[:300],
            "description": str(description or "").strip()[:10000],
            "start_at": start,
            "end_at": end,
            "all_day": is_all_day,
            "location": str(location or "").strip()[:500],
            "url": str(url or "").strip()[:2000],
            "reminder_minutes": normalize_reminders(reminder_minutes),
            "source": source,
            "status": "confirmed",
            "uid": uid or f"{uuid.uuid4().hex}@wechat-notice.local",
            "created_at": now,
            "updated_at": now,
        }
        event_id = self.db.insert_event(event)
        return self.db.get_event(event_id) or {**event, "id": event_id}

    def update_event(self, event_id: int, changes: dict[str, Any]) -> dict[str, Any] | None:
        current = self.db.get_event(event_id)
        if not current:
            return None
        updates: dict[str, Any] = {}
        for field in ("title", "description", "location", "url"):
            if field in changes and changes[field] is not None:
                updates[field] = str(changes[field]).strip()
        if "title" in updates and not updates["title"]:
            raise CalendarError("日程标题不能为空")
        if "reminder_minutes" in changes:
            updates["reminder_minutes"] = normalize_reminders(changes["reminder_minutes"])

        time_changed = any(key in changes for key in ("start_at", "end_at", "all_day"))
        if time_changed:
            all_day = bool(changes.get("all_day", current["all_day"]))
            start_input = changes.get("start_at", current["start_at"])
            if "end_at" in changes:
                end_input = changes.get("end_at")
            elif "start_at" in changes or "all_day" in changes:
                end_input = None
            else:
                end_input = current.get("end_at")
            start, end, is_all_day = normalize_event_times(
                start_at=str(start_input), end_at=end_input, all_day=all_day, tz=self.tz
            )
            updates.update({"start_at": start, "end_at": end, "all_day": is_all_day})
        return self.db.update_event(event_id, updates)

    def delete_event(self, event_id: int) -> bool:
        return self.db.delete_event(event_id)

    def create_event_from_notice(
        self, notice_id: int, *, reminder_minutes: list[int] | None = None
    ) -> tuple[dict[str, Any], bool]:
        """Return (event, created). Idempotent per notice."""

        existing = self.db.get_event_by_notice(notice_id)
        if existing:
            return existing, False
        notice = self.db.get_notice(notice_id)
        if not notice:
            raise CalendarError("通知不存在")
        start = notice.get("event_start") or notice.get("due_at")
        if not start:
            raise NoScheduleTimeError("该通知没有可用的明确时间，无法加入日程。")
        explicit_all_day = bool(notice.get("all_day")) or len(str(start)) == 10
        description_parts = [str(notice.get("summary") or "")]
        if notice.get("action_required"):
            description_parts.append(f"需要我做：{notice['action_required']}")
        if notice.get("importance_reason"):
            description_parts.append(f"重要性判断：{notice['importance_reason']}")
        description_parts.append(f"来源：微信群「{notice.get('group_name') or '未知群'}」")
        if reminder_minutes is None:
            try:
                minutes = int(self.db.get_user_settings().get("default_reminder_minutes") or 60)
            except (TypeError, ValueError):
                minutes = 60
            reminder_minutes = [minutes] if minutes > 0 else []
        event = self.create_event(
            title=str(notice.get("title") or "群通知事项"),
            start_at=str(start),
            end_at=notice.get("event_end") if notice.get("event_start") else None,
            all_day=explicit_all_day,
            description="\n\n".join(part for part in description_parts if part),
            location=str(notice.get("location") or ""),
            url=str(notice.get("url") or ""),
            reminder_minutes=reminder_minutes,
            source="notice",
            notice_id=notice_id,
            uid=f"notice-{notice_id}@wechat-notice.local",
        )
        return event, True

    def export_ics(self, events: list[dict[str, Any]] | None = None) -> bytes:
        return build_ics(self.db.list_events() if events is None else events, self.tz)


def date_range_filter(
    events: list[dict[str, Any]], start: str | None = None, end: str | None = None
) -> list[dict[str, Any]]:
    """Inclusive date-range filter over events (YYYY-MM-DD or ISO local inputs)."""

    start_day = str(start)[:10] if start else None
    end_day = str(end)[:10] if end else None
    result: list[dict[str, Any]] = []
    for event in events:
        event_day = str(event.get("start_at") or "")[:10]
        event_end_day = str(event.get("end_at") or event.get("start_at") or "")[:10]
        if start_day and event_end_day < start_day:
            continue
        if end_day and event_day > end_day:
            continue
        result.append(event)
    return result
