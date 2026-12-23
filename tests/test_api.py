from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from tests.conftest import FakeAnalyzer, FakeSource, make_config, wcda_message
from wechat_notice.app import create_app
from wechat_notice.llm import AnalysisResult, LLMUsage, NoticeDraft


@pytest.fixture
def api_env(tmp_path, fake_source: FakeSource, fake_analyzer: FakeAnalyzer):
    config = make_config(tmp_path)
    app = create_app(
        config,
        source=fake_source,
        analyzer=fake_analyzer,
        start_scheduler=False,
    )
    with TestClient(app) as client:
        yield client, app, config, fake_source, fake_analyzer


def _wait_for_sync(client: TestClient, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    last_status: dict | None = None
    while time.time() < deadline:
        last_status = client.get("/api/sync/status").json()
        if not last_status.get("running") and last_status.get("last_run"):
            return last_status
        time.sleep(0.05)
    raise AssertionError(f"sync did not finish in time: {last_status!r}")


def test_health_dashboard_and_frontend_assets_are_served(api_env):
    client, _app, _config, _source, _analyzer = api_env
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["version"] == "0.1.0"
    assert health.json()["app"] == "wechat-notice-desk"

    root = client.get("/")
    assert root.status_code == 200
    assert "WeChat Notice Desk" in root.text
    assert "通知收件箱" in root.text
    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "triggerSync" in js.text
    css = client.get("/static/styles.css")
    assert css.status_code == 200
    assert "--paper" in css.text

    dashboard = client.get("/api/dashboard").json()
    assert dashboard["app_name"] == "WeChat Notice Desk"
    assert dashboard["counts"] == {
        "notices_total": 0,
        "notices_new": 0,
        "notices_high_new": 0,
        "groups_enabled": 0,
        "pending_messages": 0,
        "events_upcoming": 0,
    }
    assert dashboard["sync"]["interval_seconds"] == 300
    assert dashboard["sync"]["running"] is False
    assert dashboard["sync"]["last_run"] is None
    assert dashboard["llm"] == {"configured": True, "model": "deepseek-chat"}
    runtime = _app.state.runtime
    assert runtime.scheduler.interval_seconds == 300
    assert runtime.config.sync_interval_seconds == 300


def test_groups_sync_notice_sources_and_schedule_end_to_end(api_env, monkeypatch):
    client, _app, _config, source, analyzer = api_env
    source.add_group("room@chatroom", "测试通知群")
    source.add_messages(
        "room@chatroom",
        [
            wcda_message(1, "周五下午三点在 A101 开组会，请回复参加", int(time.time()) - 120),
            wcda_message(2, "收到", int(time.time()) - 110, sender="同学乙"),
            wcda_message(3, "", int(time.time()) - 100, render_type="image", local_type=3),
        ],
    )

    accounts = client.get("/api/source/accounts")
    assert accounts.status_code == 200
    assert accounts.json()["selected_account"] == "acct-1"
    assert accounts.json()["accounts"] == [{"id": "acct-1", "label": "测试账号", "is_default": True}]

    available = client.get("/api/groups/available")
    assert available.status_code == 200
    payload = available.json()
    assert payload["selected_account"] == "acct-1"
    assert payload["groups"][0]["conversation_id"] == "room@chatroom"
    assert payload["groups"][0]["enabled"] is False
    assert "lastMessage" not in payload["groups"][0]

    created = client.post(
        "/api/groups",
        json={
            "account_id": "acct-1",
            "conversation_id": "room@chatroom",
            "name": "测试通知群",
            "is_enterprise_group": False,
            "enabled": True,
        },
    )
    assert created.status_code == 200
    item = created.json()["item"]
    assert item["enabled"] is True
    assert item["name"] == "测试通知群"

    # The default analyzer returns one notice; customize it to exercise time extraction.
    def factory(group_name, messages, preferences):
        return AnalysisResult(
            notices=[
                NoticeDraft.model_validate(
                    {
                        "title": "周五组会",
                        "category": "event",
                        "importance": "high",
                        "importance_reason": "必须线下参加",
                        "summary": "周五下午三点在 A101 开组会。",
                        "action_required": "回复是否参加",
                        "event_start": "2027-05-01T15:00:00+08:00",
                        "event_end": "2027-05-01T16:00:00+08:00",
                        "location": "A101",
                        "confidence": 0.96,
                        "source_message_ids": [str(item["source_message_id"]) for item in messages],
                    }
                )
            ],
            usage=LLMUsage(prompt_tokens=120, completion_tokens=40),
            model="deepseek-test",
        )

    analyzer.result_factory = factory

    started = client.post("/api/sync")
    assert started.status_code == 202
    assert started.json()["started"] is True
    status = _wait_for_sync(client)
    run = status["last_run"]
    assert run["status"] == "success"
    assert run["trigger"] == "manual"
    assert run["messages_new"] == 3
    assert run["analysis_messages"] == 2  # image is stored but skipped
    assert run["notices_created"] == 1
    assert run["prompt_tokens"] == 120

    listing = client.get("/api/notices?status=new").json()["items"]
    assert len(listing) == 1
    notice = listing[0]
    assert notice["title"] == "周五组会"
    assert notice["event_start"] == "2027-05-01T15:00:00"
    assert notice["event_id"] is None
    assert notice["group_name"] == "测试通知群"
    notice_id = notice["id"]

    detail = client.get(f"/api/notices/{notice_id}").json()
    assert len(detail["sources"]) == 2
    source_texts = [item["text"] for item in detail["sources"]]
    assert any("开组会" in text for text in source_texts)
    assert all("senderAvatar" not in item for item in detail["sources"])

    filtered = client.get("/api/notices?importance=high&q=组会").json()["items"]
    assert [item["id"] for item in filtered] == [notice_id]
    assert client.get("/api/notices?importance=low").json()["items"] == []
    assert client.get("/api/notices?category=event&status=new").json()["items"]
    assert client.get("/api/notices?category=deadline").json()["items"] == []

    scheduled = client.post(f"/api/notices/{notice_id}/schedule")
    assert scheduled.status_code == 200
    assert scheduled.json()["created"] is True
    event = scheduled.json()["event"]
    assert event["title"] == "周五组会"
    assert event["start_at"] == "2027-05-01T15:00:00"
    assert event["end_at"] == "2027-05-01T16:00:00"
    assert event["source"] == "notice"
    assert event["notice_id"] == notice_id
    assert event["location"] == "A101"
    scheduled_again = client.post(f"/api/notices/{notice_id}/schedule").json()
    assert scheduled_again["created"] is False
    assert scheduled_again["event"]["id"] == event["id"]
    assert client.get("/api/notices?status=new").json()["items"][0]["event_id"] == event["id"]

    updated = client.patch(f"/api/notices/{notice_id}", json={"status": "done"})
    assert updated.status_code == 200
    assert updated.json()["status"] == "done"
    assert client.get("/api/notices?status=new").json()["items"] == []
    assert client.get("/api/notices?status=done").json()["items"][0]["id"] == notice_id
    assert client.patch(f"/api/notices/{notice_id}", json={"status": "bogus"}).status_code == 422
    assert client.get("/api/notices/99999").status_code == 404
    assert client.patch("/api/notices/99999", json={"status": "done"}).status_code == 404

    dashboard = client.get("/api/dashboard").json()
    assert dashboard["counts"]["notices_total"] == 1
    assert dashboard["counts"]["notices_new"] == 0
    assert dashboard["counts"]["events_upcoming"] == 1
    assert dashboard["sync"]["last_run"]["id"] == run["id"]

    runs = client.get("/api/sync/runs").json()["items"]
    assert len(runs) == 1
    assert runs[0]["id"] == run["id"]
    assert len(analyzer.calls) == 1


def test_manual_event_crud_ics_download_and_validation(api_env):
    client, _app, _config, _source, _analyzer = api_env
    created = client.post(
        "/api/events",
        json={
            "title": "手动日程",
            "start_at": "2027-01-10T10:00",
            "end_at": "2027-01-10T11:30",
            "all_day": False,
            "location": "图书馆",
            "description": "带笔记",
            "reminder_minutes": [30],
        },
    )
    assert created.status_code == 201
    event = created.json()["item"]
    assert event["start_at"] == "2027-01-10T10:00:00"
    assert event["end_at"] == "2027-01-10T11:30:00"
    assert event["reminder_minutes"] == [30]
    assert event["source"] == "manual"

    all_day = client.post(
        "/api/events",
        json={
            "title": "全天活动",
            "start_at": "2027-01-11",
            "all_day": True,
            "reminder_minutes": [],
        },
    )
    assert all_day.status_code == 201
    all_day_item = all_day.json()["item"]
    assert all_day_item["all_day"] is True
    assert all_day_item["end_at"] == "2027-01-11"
    assert all_day_item["reminder_minutes"] == []

    listing = client.get("/api/events").json()
    assert [item["id"] for item in listing["items"]] == [event["id"], all_day_item["id"]]
    assert listing["timezone"] == "Asia/Shanghai"
    assert [item["id"] for item in client.get("/api/events?start=2027-01-11&end=2027-01-11").json()["items"]] == [
        all_day_item["id"]
    ]

    patched = client.patch(f"/api/events/{event['id']}", json={"title": "改过的日程"})
    assert patched.status_code == 200
    assert patched.json()["item"]["title"] == "改过的日程"
    # Sending only a new start recomputes the default one-hour end.
    moved = client.patch(f"/api/events/{event['id']}", json={"start_at": "2027-01-10T14:00"})
    assert moved.json()["item"]["start_at"] == "2027-01-10T14:00:00"
    assert moved.json()["item"]["end_at"] == "2027-01-10T15:00:00"

    bad = client.post(
        "/api/events", json={"title": "坏日程", "start_at": "2027-01-10T11:00", "end_at": "2027-01-10T10:00"}
    )
    assert bad.status_code == 400
    assert "结束时间" in bad.json()["detail"]
    assert client.patch("/api/events/99999", json={"title": "x"}).status_code == 404

    ics = client.get("/api/calendar/ics")
    assert ics.status_code == 200
    assert ics.headers["content-type"].startswith("text/calendar")
    assert "attachment" in ics.headers["content-disposition"]
    text = ics.content.decode("utf-8")
    assert "BEGIN:VCALENDAR" in text
    assert "END:VCALENDAR" in text
    assert "改过的日程" in text
    assert "全天活动" in text
    assert "DTSTART" in text and "DTEND" in text and "BEGIN:VALARM" in text

    deleted = client.delete(f"/api/events/{event['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert client.delete(f"/api/events/{event['id']}").status_code == 404
    assert len(client.get("/api/events").json()["items"]) == 1


def test_settings_persistence_and_api_key_never_echoed(api_env):
    client, _app, config, _source, _analyzer = api_env
    initial = client.get("/api/settings")
    assert initial.status_code == 200
    settings = initial.json()
    assert settings["backfill_days"] == 7
    assert settings["auto_add_events"] is False
    assert settings["auto_add_min_confidence"] == 0.8
    assert settings["llm"]["configured"] is True
    assert "deepseek_api_key" not in settings
    assert "deepseek_api_key" not in settings["llm"]

    patched = client.patch(
        "/api/settings",
        json={
            "preferences_text": "关注学术讲座与奖学金",
            "high_priority_keywords": "奖学金,答辩",
            "low_priority_keywords": "拼单",
            "backfill_days": 5,
            "default_reminder_minutes": 30,
            "auto_add_events": True,
            "auto_add_min_confidence": 0.85,
            "monitored_account": "acct-1",
        },
    )
    assert patched.status_code == 200
    assert patched.json()["preferences_text"] == "关注学术讲座与奖学金"
    assert patched.json()["backfill_days"] == 5
    assert patched.json()["auto_add_events"] is True
    assert patched.json()["auto_add_min_confidence"] == 0.85
    assert patched.json()["default_reminder_minutes"] == 30
    assert client.patch("/api/settings", json={"backfill_days": 0}).status_code == 422
    assert client.patch("/api/settings", json={"auto_add_min_confidence": 2}).status_code == 422
    assert client.get("/api/settings").json()["preferences_text"] == "关注学术讲座与奖学金"

    secret = "fixture-api-key-not-real-98765"
    response = client.put("/api/llm/key", json={"api_key": secret})
    assert response.status_code == 200
    assert response.json() == {"configured": True}
    assert secret not in response.text
    assert config.deepseek_api_key == secret
    env_file = config.local_env_path
    assert env_file.exists()
    assert secret in env_file.read_text(encoding="utf-8")

    settings_after = client.get("/api/settings")
    assert secret not in settings_after.text
    assert settings_after.json()["llm"]["configured"] is True
    dashboard = client.get("/api/dashboard")
    assert secret not in dashboard.text

    cleared = client.delete("/api/llm/key")
    assert cleared.status_code == 200
    assert config.deepseek_api_key == ""
    assert secret not in env_file.read_text(encoding="utf-8")


def test_source_failure_maps_to_502_and_empty_sync_is_400(api_env):
    client, _app, _config, source, _analyzer = api_env
    response = client.post("/api/sync")
    assert response.status_code == 400
    assert "还没有启用任何群" in response.json()["detail"]

    source.fail_list_groups = True
    failed = client.get("/api/groups/available")
    assert failed.status_code == 502
    assert "source list failed" in failed.json()["detail"]

    status = client.get("/api/source/status")
    assert status.status_code == 200
    assert status.json()["available"] is True  # health endpoint still responds in this fake


def test_available_groups_expose_wechat_order_and_pinned_flag(api_env):
    client, _app, _config, source, _analyzer = api_env
    # Deliberately neither alphabetical nor ordered by recency; the fake (like
    # the real adapter) returns sessions in WeChatDataAnalysis/API order.
    source.add_group("z-pinned@chatroom", "Z 置顶群", is_top=True)
    source.add_group("a-latest@chatroom", "A 最新群")
    source.add_group("m-older@chatroom", "M 较早群")
    payload = client.get("/api/groups/available").json()
    items = payload["groups"]
    assert [item["conversation_id"] for item in items] == [
        "z-pinned@chatroom",
        "a-latest@chatroom",
        "m-older@chatroom",
    ]
    assert [item["wechat_order"] for item in items] == [0, 1, 2]
    assert [item["is_top"] for item in items] == [True, False, False]
    assert all(isinstance(item["last_message_time"], str) for item in items)
    # The backend keeps WeChat order; it does not re-sort by name.
    assert [item["name"] for item in items] != sorted(item["name"] for item in items)


def test_validation_errors_and_unknown_api_paths(api_env):
    client, _app, _config, _source, _analyzer = api_env
    assert client.post("/api/groups", json={"account_id": "", "conversation_id": "x", "name": "x"}).status_code == 422
    assert client.post("/api/groups", json={"account_id": "a", "conversation_id": "c", "name": "n", "enabled": False}).status_code == 400
    assert client.patch("/api/groups/999", json={"enabled": True}).status_code == 404
    assert client.put("/api/llm/key", json={"api_key": "short"}).status_code == 422
    assert client.get("/api/does-not-exist").status_code == 404
    assert client.get("/openapi.json").status_code == 200
