from __future__ import annotations

from tests.conftest import NOW, FakeAnalyzer, FakeSource, make_config, wcda_message
from wechat_notice.calendar_service import CalendarService
from wechat_notice.db import Database
from wechat_notice.llm import AnalysisResult, LLMAnalysisError, LLMUsage, NoticeDraft
from wechat_notice.source import normalize_message
from wechat_notice.sync_service import SyncService


def _enable(db: Database, conversation_id: str = "12345@chatroom", name: str = "测试通知群") -> int:
    return db.upsert_group(
        account_id="acct-1",
        conversation_id=conversation_id,
        name=name,
        enabled=True,
    )


def _sample_messages() -> list[dict]:
    return [
        wcda_message(0, "周五下午三点在A101开组会，请回复参加", NOW - 4000),
        wcda_message(1, "收到", NOW - 3990, sender="同学乙", username="wxid_member_b"),
        wcda_message(2, "", NOW - 3980, render_type="image", local_type=3),
        wcda_message(3, "张三加入了群聊", NOW - 3970, render_type="system", local_type=10000),
        wcda_message(
            4,
            "报名截止：明天17:00，请填写表单",
            NOW - 3960,
            render_type="quote",
            local_type=244813135921,
            quoteContent="报名链接见群公告",
            quoteUsername="wxid_owner",
        ),
        wcda_message(5, "上一条时间改到周六下午三点", NOW - 3950),
        wcda_message(
            6,
            "群公告：请全体成员周日下午两点参加大扫除",
            NOW - 3940,
            render_type="system",
            local_type=10000,
        ),
    ]


def _notice_result_factory(group_name, messages, preferences):
    batch = list(messages)
    first = {
        "title": "组会通知",
        "category": "event",
        "importance": "high",
        "importance_reason": "需要线下参加",
        "summary": "周五下午三点开组会，地点后来有补充。",
        "action_required": "回复是否参加",
        "event_start": "2027-01-15T15:00:00+08:00",
        "event_end": "2027-01-15T16:30:00+08:00",
        "all_day": False,
        "location": "A101",
        "url": "",
        "confidence": 0.95,
        "source_message_ids": [batch[0]["source_message_id"], batch[3]["source_message_id"]],
    }
    second = {
        "title": "明天报名截止",
        "category": "deadline",
        "importance": "high",
        "importance_reason": "明天下午截止",
        "summary": "请在明天 17:00 前填写报名表单。",
        "action_required": "填写报名表单",
        "due_at": "2027-01-16T17:00:00+08:00",
        "event_start": None,
        "event_end": None,
        "all_day": False,
        "location": "",
        "url": "",
        "confidence": 0.9,
        "source_message_ids": [batch[2]["source_message_id"]],
    }
    return AnalysisResult(
        notices=[NoticeDraft.model_validate(first), NoticeDraft.model_validate(second)],
        usage=LLMUsage(prompt_tokens=320, completion_tokens=80),
        model="deepseek-test",
    )


def test_first_sync_extracts_notices_then_second_sync_is_idempotent(
    sync_service: SyncService, db: Database, fake_source: FakeSource, fake_analyzer: FakeAnalyzer
):
    group_id = _enable(db)
    fake_source.add_group("12345@chatroom", "测试通知群")
    fake_source.add_messages("12345@chatroom", _sample_messages())
    fake_analyzer.result_factory = _notice_result_factory

    run = sync_service.run_sync("manual", now_epoch=NOW)

    assert run["status"] == "success"
    assert run["groups_total"] == 1
    assert run["groups_ok"] == 1
    assert run["groups_failed"] == 0
    assert run["messages_fetched"] == 7
    assert run["messages_new"] == 7
    assert run["messages_updated"] == 0
    assert run["analysis_messages"] == 5  # image + chatter system message skipped
    assert run["notices_created"] == 2
    assert run["prompt_tokens"] == 320
    assert run["completion_tokens"] == 80
    assert len(fake_analyzer.calls) == 1
    analyzed = fake_analyzer.calls[0]
    assert analyzed["group_name"] == "测试通知群"
    assert len(analyzed["messages"]) == 5
    assert fake_source.refresh_calls == ["acct-1"]
    assert fake_source.events[0] == ("refresh", "acct-1")
    assert all(kind == "fetch" for kind, _ in fake_source.events[1:])
    assert run["details"]["snapshot_refreshes"] == [
        {
            "status": "refreshed",
            "success_count": 20,
            "total_databases": 20,
            "diagnostic_warning_count": 0,
        }
    ]
    assert db.pending_message_count() == 0

    with db.connect() as conn:
        states = {
            row["analysis_state"]: row["n"]
            for row in conn.execute(
                "SELECT analysis_state, COUNT(*) AS n FROM raw_messages GROUP BY analysis_state"
            ).fetchall()
        }
    assert states == {"done": 5, "skipped": 2}

    notices = db.list_notices()
    assert len(notices) == 2
    by_title = {item["title"]: item for item in notices}
    meeting = by_title["组会通知"]
    assert meeting["category"] == "event"
    assert meeting["importance"] == "high"
    assert meeting["event_start"] == "2027-01-15T15:00:00"
    assert meeting["event_end"] == "2027-01-15T16:30:00"
    assert meeting["due_at"] is None
    assert meeting["all_day"] is False
    assert meeting["source_count"] == 2
    assert meeting["group_name"] == "测试通知群"
    assert meeting["event_id"] is None
    deadline = by_title["明天报名截止"]
    assert deadline["due_at"] == "2027-01-16T17:00:00"
    assert deadline["event_start"] is None
    assert deadline["importance"] == "high"
    assert deadline["action_required"] == "填写报名表单"

    first_run_id = run["id"]
    # A second pull without changes must not call the LLM or duplicate notices.
    run2 = sync_service.run_sync("scheduled", now_epoch=NOW)
    assert run2["status"] == "success"
    assert run2["id"] == first_run_id + 1
    assert run2["messages_fetched"] == 7
    assert run2["messages_new"] == 0
    assert run2["messages_updated"] == 0
    assert run2["analysis_messages"] == 0
    assert run2["notices_created"] == 0
    assert len(fake_analyzer.calls) == 1
    assert len(db.list_notices()) == 2
    assert fake_source.refresh_calls == ["acct-1", "acct-1"]
    group = db.get_group(group_id)
    assert group["cursor_ts"] == NOW - 3940
    assert group["last_sync_status"] == "ok"
    assert group["message_count"] == 7
    # The adapter was always asked for the decrypted snapshot, never a realtime source.
    assert all(call["order"] == "desc" for call in fake_source.fetch_calls)


def test_missing_api_key_keeps_messages_pending_until_configured(
    db: Database, fake_source: FakeSource, config, calendar: CalendarService
):
    group_id = _enable(db)
    fake_source.add_group("12345@chatroom", "测试通知群", account_id="acct-1")
    fake_source.add_messages(
        "12345@chatroom", [wcda_message(1, "明天下午三点开会", NOW - 30)], account_id="acct-1"
    )
    analyzer = FakeAnalyzer(configured=False)
    service = SyncService(db=db, source=fake_source, analyzer=analyzer, calendar=calendar, config=config)

    run = service.run_sync("manual", now_epoch=NOW)
    assert run["status"] == "success"
    assert run["messages_new"] == 1
    assert run["analysis_messages"] == 0
    assert run["notices_created"] == 0
    assert db.pending_message_count() == 1
    assert db.get_counts()["pending_messages"] == 1
    assert any("DeepSeek API Key" in note for note in run["details"]["notes"])
    assert analyzer.calls == []

    analyzer.configured = True
    run2 = service.run_sync("manual", now_epoch=NOW)
    assert run2["status"] == "success"
    assert run2["messages_new"] == 0
    assert run2["analysis_messages"] == 1
    assert run2["notices_created"] == 1
    assert db.pending_message_count() == 0
    assert len(analyzer.calls) == 1
    assert db.get_group(group_id)["pending_count"] == 0


def test_sync_without_enabled_groups_is_a_clean_noop(sync_service: SyncService, db: Database):
    run = sync_service.run_sync("manual", now_epoch=NOW)
    assert run["status"] == "success"
    assert run["groups_total"] == 0
    assert run["notices_created"] == 0
    assert any("还没有启用任何群" in note for note in run["details"]["notes"])
    assert db.get_counts()["notices_total"] == 0


def test_pending_counter_excludes_disabled_groups(db: Database):
    group_id = _enable(db)
    db.upsert_raw_messages(
        group_id,
        [normalize_message(wcda_message(9, "等待分析的一条通知", NOW - 10))],
    )
    assert db.pending_message_count() == 1
    assert db.get_counts()["pending_messages"] == 1

    db.set_group_enabled(group_id, False)
    # The raw message remains queued if the group is re-enabled, but it is not
    # waiting for the next DeepSeek run while its group is disabled.
    assert db.pending_message_count() == 1
    assert db.get_counts()["pending_messages"] == 0
    assert db.get_group(group_id)["pending_count"] == 1

    db.set_group_enabled(group_id, True)
    assert db.get_counts()["pending_messages"] == 1


def test_sync_refreshes_snapshot_before_fetch_and_skips_stale_snapshot_on_refresh_failure(
    sync_service: SyncService,
    db: Database,
    fake_source: FakeSource,
    fake_analyzer: FakeAnalyzer,
):
    from wechat_notice.source import SourceError

    group_id = _enable(db)
    fake_source.add_group("12345@chatroom", "测试通知群")
    fake_source.add_messages("12345@chatroom", [wcda_message(1, "旧快照里的消息", NOW - 50)])
    fake_source.refresh_error = SourceError("WeChatDataAnalysis 尚未保存该账号的数据库密钥")

    failed = sync_service.run_sync("manual", now_epoch=NOW)
    assert failed["status"] == "failed"
    assert failed["groups_total"] == 1
    assert failed["groups_ok"] == 0
    assert failed["groups_failed"] == 1
    assert failed["messages_fetched"] == 0
    assert failed["messages_new"] == 0
    assert failed["notices_created"] == 0
    assert fake_source.refresh_calls == ["acct-1"]
    assert fake_source.fetch_calls == []  # never read the stale snapshot
    assert fake_analyzer.calls == []
    assert failed["details"]["snapshot_errors"] == [
        {"account_id": "acct-1", "error": "WeChatDataAnalysis 尚未保存该账号的数据库密钥"}
    ]
    assert failed["details"]["snapshot_refreshes"] == []
    assert any("刷新微信快照失败" in note for note in failed["details"]["notes"])
    group = db.get_group(group_id)
    assert group["last_sync_status"] == "error"
    assert "刷新微信快照失败" in group["last_sync_error"]
    assert db.pending_message_count() == 0

    # Once the companion tool can refresh again, the next attempt works.
    fake_source.refresh_error = None
    recovered = sync_service.run_sync("manual", now_epoch=NOW)
    assert recovered["status"] == "success"
    assert recovered["messages_new"] == 1
    assert recovered["notices_created"] == 1
    assert fake_source.refresh_calls == ["acct-1", "acct-1"]
    assert fake_source.events[-2:] == [
        ("refresh", "acct-1"),
        ("fetch", "12345@chatroom"),
    ]
    assert db.get_group(group_id)["last_sync_status"] == "ok"


def test_partial_refresh_failure_only_skips_affected_account(
    tmp_path, fake_source: FakeSource, fake_analyzer: FakeAnalyzer
):
    from wechat_notice.source import SourceError

    config = make_config(tmp_path)
    db = Database(config.db_path)
    calendar = CalendarService(db, config.tz)
    service = SyncService(db=db, source=fake_source, analyzer=fake_analyzer, calendar=calendar, config=config)
    fake_source.accounts.append({"id": "acct-2", "label": "第二账号", "is_default": False})
    db.upsert_group(account_id="acct-1", conversation_id="ok@chatroom", name="正常群", enabled=True)
    db.upsert_group(account_id="acct-2", conversation_id="bad@chatroom", name="刷新失败群", enabled=True)
    fake_source.add_group("ok@chatroom", "正常群", account_id="acct-1")
    fake_source.add_group("bad@chatroom", "刷新失败群", account_id="acct-2")
    fake_source.add_messages("ok@chatroom", [wcda_message(1, "正常群消息", NOW - 10)], account_id="acct-1")
    fake_source.add_messages("bad@chatroom", [wcda_message(2, "不应读取的旧快照消息", NOW - 10)], account_id="acct-2")
    fake_source.refresh_errors["acct-2"] = SourceError("该账号未保存密钥")

    run = service.run_sync("manual", now_epoch=NOW)
    assert run["status"] == "partial"
    assert run["groups_total"] == 2
    assert run["groups_ok"] == 1
    assert run["groups_failed"] == 1
    assert fake_source.refresh_calls == ["acct-1", "acct-2"]
    assert [call["conversation_id"] for call in fake_source.fetch_calls] == ["ok@chatroom"]
    assert run["messages_fetched"] == 1
    assert run["notices_created"] == 1
    assert len(run["details"]["snapshot_refreshes"]) == 1
    assert len(run["details"]["snapshot_errors"]) == 1
    with db.connect() as conn:
        texts = [row["text"] for row in conn.execute("SELECT text FROM raw_messages").fetchall()]
    assert texts == ["正常群消息"]


def test_one_bad_group_produces_partial_result_and_good_group_still_analyzed(
    db: Database,
    fake_source: FakeSource,
    fake_analyzer: FakeAnalyzer,
    config,
    calendar,
):
    good_id = _enable(db, "good@chatroom", "好群")
    bad_id = _enable(db, "bad@chatroom", "坏群")
    fake_source.add_group("good@chatroom", "好群")
    fake_source.add_group("bad@chatroom", "坏群")
    fake_source.add_messages("good@chatroom", [wcda_message(1, "好群里的通知", NOW - 10)])
    fake_source.fail_conversations.add("bad@chatroom")
    service = SyncService(db=db, source=fake_source, analyzer=fake_analyzer, calendar=calendar, config=config)

    run = service.run_sync("scheduled", now_epoch=NOW)
    assert run["status"] == "partial"
    assert run["groups_total"] == 2
    assert run["groups_ok"] == 1
    assert run["groups_failed"] == 1
    assert run["notices_created"] == 1
    assert len(run["details"]["group_errors"]) == 1
    assert "该群读取失败" in run["details"]["group_errors"][0]["error"]
    assert db.get_group(bad_id)["last_sync_status"] == "error"
    assert "该群读取失败" in db.get_group(bad_id)["last_sync_error"]
    assert db.get_group(good_id)["last_sync_status"] == "ok"
    assert [call["group_name"] for call in fake_analyzer.calls] == ["好群"]
    assert db.get_counts()["notices_total"] == 1


def test_llm_error_keeps_batch_pending_and_retries_next_run(
    sync_service: SyncService,
    db: Database,
    fake_source: FakeSource,
    fake_analyzer: FakeAnalyzer,
):
    group_id = _enable(db)
    fake_source.add_group("12345@chatroom", "测试通知群")
    fake_source.add_messages(
        "12345@chatroom",
        [wcda_message(1, "请于明天下午五点前提交材料", NOW - 50)],
    )
    fake_analyzer.error = LLMAnalysisError("DeepSeek 返回 HTTP 503：服务繁忙")

    run = sync_service.run_sync("manual", now_epoch=NOW)
    assert run["status"] == "partial"
    assert run["notices_created"] == 0
    assert run["analysis_messages"] == 0
    assert db.pending_message_count() == 1
    assert run["details"]["analysis_errors"][0]["error"].startswith("DeepSeek 返回 HTTP 503")
    assert len(fake_analyzer.calls) == 1

    fake_analyzer.error = None
    run2 = sync_service.run_sync("manual", now_epoch=NOW)
    assert run2["status"] == "success"
    assert run2["messages_new"] == 0
    assert run2["analysis_messages"] == 1
    assert run2["notices_created"] == 1
    assert db.pending_message_count() == 0
    assert db.get_group(group_id)["last_sync_status"] == "ok"


def test_incremental_sync_picks_up_new_message_and_reanalyzes_edited_message(
    sync_service: SyncService,
    db: Database,
    fake_source: FakeSource,
    fake_analyzer: FakeAnalyzer,
):
    _enable(db)
    fake_source.add_group("12345@chatroom", "测试通知群")
    first = wcda_message(1, "周五下午三点开会", NOW - 5000)
    second = wcda_message(2, "收到，我会参加", NOW - 100)
    fake_source.add_messages("12345@chatroom", [first, second])
    run1 = sync_service.run_sync("manual", now_epoch=NOW)
    assert run1["status"] == "success"
    assert run1["notices_created"] == 1
    old_notice_id = db.list_notices()[0]["id"]
    assert len(fake_analyzer.calls) == 1

    edited_second = wcda_message(2, "改到周六下午四点，请重新确认", NOW - 100)
    new_message = wcda_message(3, "收到。地点改到B202。", NOW + 60)
    fake_source.add_messages("12345@chatroom", [edited_second, new_message])

    run2 = sync_service.run_sync("manual", now_epoch=NOW + 60)
    assert run2["status"] == "success"
    assert run2["messages_fetched"] == 3  # new + changed + overlap window
    assert run2["messages_new"] == 1
    assert run2["messages_updated"] == 1
    assert run2["analysis_messages"] == 2
    assert run2["notices_created"] == 1
    assert len(fake_analyzer.calls) == 2
    reanalyzed_ids = [m["source_message_id"] for m in fake_analyzer.calls[1]["messages"]]
    assert "message_0:Msg_2:2" in reanalyzed_ids
    assert "message_0:Msg_3:3" in reanalyzed_ids
    assert "message_0:Msg_1:1" not in reanalyzed_ids
    assert db.get_group(1)["cursor_ts"] == NOW + 60
    notices = db.list_notices()
    assert len(notices) == 2
    assert any(item["id"] == old_notice_id for item in notices)
    assert db.pending_message_count() == 0
    # The edited raw row is the one that was re-sent to the model.
    with db.connect() as conn:
        edited = conn.execute(
            "SELECT text, analysis_state FROM raw_messages WHERE source_message_id = ?",
            ("message_0:Msg_2:2",),
        ).fetchone()
    assert edited["text"] == "改到周六下午四点，请重新确认"
    assert edited["analysis_state"] == "done"


def test_auto_add_only_high_confidence_scheduled_notices(
    sync_service: SyncService,
    db: Database,
    fake_source: FakeSource,
    fake_analyzer: FakeAnalyzer,
):
    _enable(db)
    db.update_user_settings({"auto_add_events": True, "auto_add_min_confidence": 0.8})
    fake_source.add_group("12345@chatroom", "测试通知群")
    fake_source.add_messages(
        "12345@chatroom",
        [wcda_message(1, "明确时间的通知", NOW - 100), wcda_message(2, "普通资讯", NOW - 90)],
    )

    def factory(group_name, messages, preferences):
        first, second = messages
        high = {
            "title": "实验室组会",
            "category": "event",
            "importance": "high",
            "summary": "周一下午两点召开组会。",
            "event_start": "2027-02-01T14:00:00+08:00",
            "event_end": "2027-02-01T15:00:00+08:00",
            "confidence": 0.95,
            "source_message_ids": [first["source_message_id"]],
        }
        low = {
            "title": "可能需要关注的截止",
            "category": "deadline",
            "importance": "medium",
            "summary": "某事项可能截至下周。",
            "due_at": "2027-02-03T17:00:00+08:00",
            "confidence": 0.5,
            "source_message_ids": [second["source_message_id"]],
        }
        return AnalysisResult(
            notices=[NoticeDraft.model_validate(high), NoticeDraft.model_validate(low)],
            usage=LLMUsage(),
            model="deepseek-test",
        )

    fake_analyzer.result_factory = factory
    run = sync_service.run_sync("manual", now_epoch=NOW)
    assert run["status"] == "success"
    assert run["notices_created"] == 2
    assert run["details"]["auto_scheduled"] == 1
    events = db.list_events()
    assert len(events) == 1
    event = events[0]
    assert event["title"] == "实验室组会"
    assert event["source"] == "notice"
    assert event["notice_id"] is not None
    assert event["start_at"] == "2027-02-01T14:00:00"
    assert event["end_at"] == "2027-02-01T15:00:00"
    by_title = {item["title"]: item for item in db.list_notices()}
    assert by_title["实验室组会"]["event_id"] == event["id"]
    assert by_title["可能需要关注的截止"]["event_id"] is None


def test_per_run_message_budget_caps_llm_work_and_leaves_queue(
    tmp_path, fake_source: FakeSource, fake_analyzer: FakeAnalyzer
):
    config = make_config(
        tmp_path, llm_max_messages_per_run=3, llm_batch_max_messages=2, llm_batch_max_chars=12000
    )
    db = Database(config.db_path)
    calendar = CalendarService(db, config.tz)
    service = SyncService(db=db, source=fake_source, analyzer=fake_analyzer, calendar=calendar, config=config)
    _enable(db)
    fake_source.add_group("12345@chatroom", "测试通知群")
    fake_source.add_messages(
        "12345@chatroom",
        [wcda_message(index, f"通知内容 {index}", NOW - 100 + index) for index in range(5)],
    )

    run = service.run_sync("manual", now_epoch=NOW)
    assert run["status"] == "success"
    assert run["analysis_messages"] == 3
    assert [len(call["messages"]) for call in fake_analyzer.calls] == [2, 1]
    assert db.pending_message_count() == 2
    assert run["notices_created"] == 2

    run2 = service.run_sync("scheduled", now_epoch=NOW)
    assert run2["analysis_messages"] == 2
    assert run2["notices_created"] == 1
    assert db.pending_message_count() == 0
    assert [len(call["messages"]) for call in fake_analyzer.calls] == [2, 1, 2]


def test_first_sync_does_not_pull_messages_older_than_backfill_window(
    sync_service: SyncService, db: Database, fake_source: FakeSource
):
    group_id = _enable(db)
    fake_source.add_group("12345@chatroom", "测试通知群")
    old = wcda_message(1, "很久以前的消息", NOW - 8 * 86400)
    recent = wcda_message(2, "最近的消息", NOW - 1000)
    fake_source.add_messages("12345@chatroom", [old, recent])
    run = sync_service.run_sync("manual", now_epoch=NOW)
    assert run["status"] == "success"
    assert run["messages_fetched"] == 1
    assert run["messages_new"] == 1
    assert db.get_group(group_id)["message_count"] == 1
    assert db.get_group(group_id)["cursor_ts"] == NOW - 1000
    with db.connect() as conn:
        texts = [row["text"] for row in conn.execute("SELECT text FROM raw_messages").fetchall()]
    assert texts == ["最近的消息"]
