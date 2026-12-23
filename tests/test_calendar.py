from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from icalendar import Calendar as ICalCalendar

from wechat_notice import __version__
from wechat_notice.calendar_service import (
    CalendarError,
    CalendarService,
    NoScheduleTimeError,
    build_ics,
    date_range_filter,
    normalize_reminders,
)
from wechat_notice.db import Database
from wechat_notice.timeutil import utc_now_iso


def test_create_timed_event_defaults_and_timezone_conversion(calendar: CalendarService):
    event = calendar.create_event(
        title="组会",
        start_at="2027-01-05T14:30",
        description="讨论论文",
        location="A101",
        reminder_minutes=[60, 15],
    )
    assert event["start_at"] == "2027-01-05T14:30:00"
    assert event["end_at"] == "2027-01-05T15:30:00"
    assert event["all_day"] is False
    assert event["source"] == "manual"
    assert event["status"] == "confirmed"
    assert event["reminder_minutes"] == [60, 15]
    assert event["uid"].endswith("@wechat-notice.local")

    # An aware UTC value is converted into the app's local wall time.
    event2 = calendar.create_event(
        title="时区转换",
        start_at="2027-01-05T06:30:00+00:00",
        end_at="2027-01-05T07:00:00+00:00",
    )
    assert event2["start_at"] == "2027-01-05T14:30:00"
    assert event2["end_at"] == "2027-01-05T15:00:00"
    assert event2["reminder_minutes"] == [60]


def test_create_all_day_event_uses_inclusive_end_dates(calendar: CalendarService):
    event = calendar.create_event(title="全天活动", start_at="2027-01-05", all_day=True)
    assert event["all_day"] is True
    assert event["start_at"] == "2027-01-05"
    assert event["end_at"] == "2027-01-05"

    multi = calendar.create_event(
        title="多日活动", start_at="2027-01-05", end_at="2027-01-07", all_day=True
    )
    assert multi["start_at"] == "2027-01-05"
    assert multi["end_at"] == "2027-01-07"
    assert multi["all_day"] is True


def test_invalid_event_times_are_rejected(calendar: CalendarService):
    with pytest.raises(CalendarError) as excinfo:
        calendar.create_event(title="坏日程", start_at="2027-01-05T14:00", end_at="2027-01-05T13:00")
    assert "结束时间" in str(excinfo.value)
    with pytest.raises(CalendarError):
        calendar.create_event(title="坏日期", start_at="2027-01-07", end_at="2027-01-05", all_day=True)
    with pytest.raises(CalendarError):
        calendar.create_event(title="", start_at="2027-01-05T09:00")
    with pytest.raises(CalendarError):
        calendar.create_event(title="空白", start_at="")
    assert calendar.db.list_events() == []


def test_normalize_reminders_treats_zero_as_disabled_and_deduplicates():
    assert normalize_reminders(None) == [60]
    assert normalize_reminders([0]) == []
    assert normalize_reminders("15, 60, 15, -3, 999999") == [60, 15]
    assert normalize_reminders([]) == []


def test_update_event_recomputes_default_end_and_supports_delete(calendar: CalendarService):
    event = calendar.create_event(title="原标题", start_at="2027-01-05T14:00", location="A101")
    updated = calendar.update_event(event["id"], {"title": "新标题", "location": "B202"})
    assert updated["title"] == "新标题"
    assert updated["location"] == "B202"
    assert updated["start_at"] == "2027-01-05T14:00:00"
    assert updated["end_at"] == "2027-01-05T15:00:00"

    moved = calendar.update_event(event["id"], {"start_at": "2027-01-06T09:30"})
    assert moved["start_at"] == "2027-01-06T09:30:00"
    assert moved["end_at"] == "2027-01-06T10:30:00"

    with pytest.raises(CalendarError):
        calendar.update_event(event["id"], {"title": ""})
    assert calendar.delete_event(event["id"]) is True
    assert calendar.delete_event(event["id"]) is False
    assert calendar.update_event(event["id"], {"title": "已删除"}) is None


def test_event_from_notice_is_idempotent_and_links_back(calendar: CalendarService, db: Database):
    group_id = db.upsert_group(
        account_id="acct-1", conversation_id="room@chatroom", name="测试通知群", enabled=True
    )
    now = utc_now_iso()
    notice_id = db.insert_notice(
        {
            "group_id": group_id,
            "category": "event",
            "importance": "high",
            "title": "论文答辩",
            "summary": "周五上午九点在教学楼 A101 举行论文答辩。",
            "importance_reason": "本人必须参加",
            "action_required": "提前十分钟到场",
            "due_at": None,
            "event_start": "2027-03-01T09:00:00",
            "event_end": "2027-03-01T11:00:00",
            "all_day": False,
            "location": "教学楼 A101",
            "url": "",
            "confidence": 0.94,
            "source_raw_ids": [1],
            "status": "new",
            "model": "deepseek-chat",
            "fingerprint": uuid.uuid4().hex,
            "created_at": now,
            "updated_at": now,
        }
    )
    assert notice_id
    event, created = calendar.create_event_from_notice(notice_id)
    assert created is True
    assert event["notice_id"] == notice_id
    assert event["title"] == "论文答辩"
    assert event["start_at"] == "2027-03-01T09:00:00"
    assert event["end_at"] == "2027-03-01T11:00:00"
    assert event["source"] == "notice"
    assert event["location"] == "教学楼 A101"
    assert event["uid"] == f"notice-{notice_id}@wechat-notice.local"
    assert event["reminder_minutes"] == [60]
    assert "需要我做：提前十分钟到场" in event["description"]
    assert "微信群「测试通知群」" in event["description"]

    again, created2 = calendar.create_event_from_notice(notice_id)
    assert created2 is False
    assert again["id"] == event["id"]
    assert len(db.list_events()) == 1
    notice = db.get_notice(notice_id)
    assert notice["event_id"] == event["id"]


def test_event_from_notice_handles_date_only_deadline_and_no_time(
    calendar: CalendarService, db: Database
):
    group_id = db.upsert_group(
        account_id="acct-1", conversation_id="room@chatroom", name="测试通知群", enabled=True
    )
    now = utc_now_iso()
    base = {
        "group_id": group_id,
        "category": "deadline",
        "importance": "medium",
        "summary": "摘要",
        "status": "new",
        "model": "deepseek-chat",
        "created_at": now,
        "updated_at": now,
        "source_raw_ids": [],
    }
    due_notice_id = db.insert_notice(
        {
            **base,
            "title": "材料提交截止",
            "due_at": "2027-03-02",
            "event_start": None,
            "event_end": None,
            "all_day": True,
            "fingerprint": uuid.uuid4().hex,
        }
    )
    event, created = calendar.create_event_from_notice(due_notice_id)
    assert created is True
    assert event["all_day"] is True
    assert event["start_at"] == "2027-03-02"
    assert event["end_at"] == "2027-03-02"

    no_time_id = db.insert_notice(
        {
            **base,
            "title": "没有时间的资讯",
            "due_at": None,
            "event_start": None,
            "event_end": None,
            "all_day": False,
            "fingerprint": uuid.uuid4().hex,
        }
    )
    with pytest.raises(NoScheduleTimeError):
        calendar.create_event_from_notice(no_time_id)
    with pytest.raises(CalendarError):
        calendar.create_event_from_notice(99999)


def test_ics_export_contains_utc_timed_event_alarms_and_all_day_exclusive_end(
    calendar: CalendarService,
):
    timed = calendar.create_event(
        title="组会, 讨论; 报名",
        start_at="2027-01-05T14:30:00",
        end_at="2027-01-05T15:30:00",
        description="请带电脑\n讨论论文进度",
        location="A101；三楼",
        url="https://example.test/meeting",
        reminder_minutes=[60, 15],
    )
    all_day = calendar.create_event(
        title="两天活动",
        start_at="2027-01-06",
        end_at="2027-01-07",
        all_day=True,
        reminder_minutes=[],
    )
    data = build_ics(calendar.db.list_events(), calendar.tz)
    assert data.startswith(b"BEGIN:VCALENDAR\r\n")
    assert b"VERSION:2.0" in data
    parsed = ICalCalendar.from_ical(data)
    events = [component for component in parsed.walk() if component.name == "VEVENT"]
    assert len(events) == 2
    by_uid = {str(event["uid"]): event for event in events}
    ical_timed = by_uid[timed["uid"]]
    assert str(ical_timed["summary"]) == "组会, 讨论; 报名"
    start = ical_timed.decoded("dtstart")
    end = ical_timed.decoded("dtend")
    assert start == datetime(2027, 1, 5, 6, 30, tzinfo=UTC)
    assert end == datetime(2027, 1, 5, 7, 30, tzinfo=UTC)
    assert start.astimezone(calendar.tz).strftime("%Y-%m-%d %H:%M") == "2027-01-05 14:30"
    assert str(ical_timed["location"]) == "A101；三楼"
    assert str(ical_timed["description"]) == "请带电脑\n讨论论文进度"
    alarms = [item for item in ical_timed.subcomponents if item.name == "VALARM"]
    assert len(alarms) == 2
    assert sorted(str(item["trigger"].to_ical(), "utf-8") for item in alarms) == [
        "-PT15M",
        "-PT1H",
    ]

    ical_all_day = by_uid[all_day["uid"]]
    assert ical_all_day.decoded("dtstart") == date(2027, 1, 6)
    assert ical_all_day.decoded("dtend") == date(2027, 1, 8)
    assert not [item for item in ical_all_day.subcomponents if item.name == "VALARM"]
    assert b"BEGIN:VALARM" in data


def test_date_range_filter_handles_all_day_and_timed_events():
    events = [
        {"id": 1, "start_at": "2027-01-05", "end_at": "2027-01-07", "all_day": True},
        {"id": 2, "start_at": "2027-01-05T23:00:00", "end_at": "2027-01-05T23:30:00", "all_day": False},
        {"id": 3, "start_at": "2027-02-01T09:00:00", "end_at": "2027-02-01T10:00:00", "all_day": False},
    ]
    assert [item["id"] for item in date_range_filter(events, start="2027-01-06", end="2027-01-06")] == [1]
    assert [item["id"] for item in date_range_filter(events, start="2027-01-05", end="2027-01-05")] == [1, 2]
    assert [item["id"] for item in date_range_filter(events, start="2027-02-01")] == [3]
    assert len(date_range_filter(events)) == 3
    assert date_range_filter(events, start="2027-01-08", end="2027-01-31") == []


def test_build_ics_empty_calendar_is_still_parseable(calendar: CalendarService):
    parsed = ICalCalendar.from_ical(calendar.export_ics())
    assert parsed["version"] == "2.0"
    assert not [item for item in parsed.walk() if item.name == "VEVENT"]
    assert __version__ == "0.1.0"
