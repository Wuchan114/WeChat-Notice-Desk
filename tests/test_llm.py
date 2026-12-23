from __future__ import annotations

import json
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import ValidationError

from tests.conftest import wcda_message
from wechat_notice.llm import (
    DeepSeekAnalyzer,
    LLMAnalysisError,
    LLMNotConfigured,
    NoticeDraft,
    build_batches,
    build_user_prompt,
    message_for_llm,
)
from wechat_notice.source import normalize_message

TZ = ZoneInfo("Asia/Shanghai")


def _raw_messages(count: int = 2) -> list[dict]:
    return [
        normalize_message(
            wcda_message(
                index,
                f"通知正文 {index}：请于明天下午三点前提交材料",
                1_800_000_000 + index * 60,
                sender=f"同学{index}",
            )
        )
        for index in range(count)
    ]


def test_notice_draft_normalizes_aliases_and_nulls():
    draft = NoticeDraft.model_validate(
        {
            "title": "组会通知",
            "category": "活动",
            "importance": "高",
            "summary": "周五下午三点开组会。",
            "importance_reason": None,
            "action_required": None,
            "due_at": None,
            "event_start": "2027-01-15T15:00:00+08:00",
            "location": None,
            "confidence": 95,
            "source_message_ids": [" m1 ", "m1", "m2"],
        }
    )
    assert draft.category == "event"
    assert draft.importance == "high"
    assert draft.importance_reason == ""
    assert draft.action_required == ""
    assert draft.due_at is None
    assert draft.confidence == 0.95
    assert draft.source_message_ids == ["m1", "m2"]


def test_notice_draft_rejects_unknown_importance():
    with pytest.raises(ValidationError):
        NoticeDraft.model_validate(
            {
                "title": "x",
                "category": "event",
                "importance": "super-urgent",
                "summary": "y",
                "source_message_ids": ["m1"],
            }
        )


def test_build_batches_respects_message_and_character_limits():
    messages = _raw_messages(5)
    assert [len(batch) for batch in build_batches(messages, TZ, max_messages=2, max_chars=100000)] == [
        2,
        2,
        1,
    ]
    rendered_sizes = [
        len(json.dumps(message_for_llm(message, TZ), ensure_ascii=False, separators=(",", ":")))
        for message in messages
    ]
    size_limit = max(rendered_sizes) * 2
    batches = build_batches(messages, TZ, max_messages=50, max_chars=size_limit)
    assert all(len(batch) <= 2 for batch in batches)
    assert sum(len(batch) for batch in batches) == 5
    assert all(
        sum(
            len(json.dumps(message_for_llm(message, TZ), ensure_ascii=False, separators=(",", ":")))
            for message in batch
        )
        <= size_limit
        for batch in batches
    )
    # Chronological order is preserved.
    assert [item["source_message_id"] for batch in batches for item in batch] == [
        item["source_message_id"] for item in messages
    ]


def test_user_prompt_contains_preferences_and_untrusted_messages_but_no_secret():
    messages = _raw_messages(1)
    prompt = build_user_prompt(
        group_name="测试群",
        messages=messages,
        preferences={
            "preferences_text": "重点关注组会",
            "high_priority_keywords": "组会,截止",
            "low_priority_keywords": "拼单",
        },
        tz=TZ,
    )
    assert "重点关注组会" in prompt
    assert "高重要关键词" in prompt
    assert "拼单" in prompt
    assert "测试群" in prompt
    assert messages[0]["source_message_id"] in prompt
    assert "2027-01-15T" in prompt or "2027-01-15 " in prompt
    assert "通知正文 0" in prompt
    assert "DEEPSEEK_API_KEY" not in prompt


def test_deepseek_request_uses_json_mode_and_parses_response():
    captured: dict = {}
    message = _raw_messages(1)[0]
    model_content = {
        "notices": [
            {
                "title": "材料提交提醒",
                "category": "deadline",
                "importance": "high",
                "importance_reason": "明天截止",
                "summary": "明天下午三点前提交材料。",
                "action_required": "提交材料",
                "due_at": "2027-01-15T15:00:00+08:00",
                "event_start": None,
                "event_end": None,
                "all_day": False,
                "location": "",
                "url": "",
                "confidence": 0.93,
                "source_message_ids": [message["source_message_id"]],
            }
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        content = "```json\n" + json.dumps(model_content, ensure_ascii=False) + "\n```"
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 123, "completion_tokens": 45},
            },
        )

    analyzer = DeepSeekAnalyzer(
        api_key_provider=lambda: "fixture-key-not-real-001",
        model="deepseek-chat",
        base_url="https://api.deepseek.test",
        transport=httpx.MockTransport(handler),
        max_retries=0,
        sleep=lambda _seconds: None,
        tz=TZ,
    )
    result = analyzer.analyze(
        group_name="测试通知群",
        messages=[message],
        preferences={"preferences_text": "我关注截止事项"},
    )
    analyzer.close()

    assert captured["method"] == "POST"
    assert captured["url"] == "https://api.deepseek.test/chat/completions"
    assert captured["authorization"] == "Bearer fixture-key-not-real-001"
    assert captured["body"]["model"] == "deepseek-chat"
    assert captured["body"]["response_format"] == {"type": "json_object"}
    assert captured["body"]["stream"] is False
    assert captured["body"]["messages"][0]["role"] == "system"
    assert "不可信" in captured["body"]["messages"][0]["content"]
    assert "JSON" in captured["body"]["messages"][0]["content"]
    assert "我关注截止事项" in captured["body"]["messages"][1]["content"]
    assert len(result.notices) == 1
    notice = result.notices[0]
    assert notice.category == "deadline"
    assert notice.due_at == "2027-01-15T15:00:00+08:00"
    assert result.usage.prompt_tokens == 123
    assert result.usage.completion_tokens == 45
    assert result.model == "deepseek-chat"


def test_deepseek_requires_key_and_handles_empty_notices():
    analyzer = DeepSeekAnalyzer(api_key_provider=lambda: "")
    with pytest.raises(LLMNotConfigured):
        analyzer.analyze(
            group_name="群", messages=_raw_messages(1), preferences={}
        )
    analyzer.close()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"role": "assistant", "content": '{"notices": []}'}}],
                "usage": {},
            },
        )

    analyzer2 = DeepSeekAnalyzer(
        api_key_provider=lambda: "fixture-key-not-real-002",
        transport=httpx.MockTransport(handler),
        max_retries=0,
        tz=TZ,
    )
    result = analyzer2.analyze(group_name="群", messages=_raw_messages(1), preferences={})
    assert result.notices == []
    assert result.usage.total_tokens == 0
    analyzer2.close()


def test_deepseek_invalid_json_and_schema_are_reported_as_analysis_errors():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"role": "assistant", "content": "这不是 JSON"}}],
            },
        )

    analyzer = DeepSeekAnalyzer(
        api_key_provider=lambda: "fixture-key-not-real-002",
        transport=httpx.MockTransport(handler),
        max_retries=0,
        tz=TZ,
    )
    with pytest.raises(LLMAnalysisError) as excinfo:
        analyzer.analyze(group_name="群", messages=_raw_messages(1), preferences={})
    assert "不符合预期" in str(excinfo.value)
    assert "fixture-key-not-real-002" not in str(excinfo.value)
    analyzer.close()


def test_deepseek_retries_transient_http_errors_but_not_auth_errors():
    attempts = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(503, json={"error": {"message": "busy"}})
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"content": '{"notices": []}'}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2},
            },
        )

    analyzer = DeepSeekAnalyzer(
        api_key_provider=lambda: "fixture-key-not-real-002",
        transport=httpx.MockTransport(handler),
        max_retries=2,
        sleep=lambda _seconds: None,
        tz=TZ,
    )
    result = analyzer.analyze(group_name="群", messages=_raw_messages(1), preferences={})
    assert attempts["n"] == 3
    assert result.notices == []
    analyzer.close()

    auth_attempts = {"n": 0}

    def auth_handler(_request: httpx.Request) -> httpx.Response:
        auth_attempts["n"] += 1
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    analyzer2 = DeepSeekAnalyzer(
        api_key_provider=lambda: "fixture-key-not-real-003",
        transport=httpx.MockTransport(auth_handler),
        max_retries=3,
        sleep=lambda _seconds: None,
        tz=TZ,
    )
    with pytest.raises(LLMAnalysisError) as excinfo:
        analyzer2.analyze(group_name="群", messages=_raw_messages(1), preferences={})
    assert auth_attempts["n"] == 1
    assert "401" in str(excinfo.value)
    assert "fixture-key-not-real-003" not in str(excinfo.value)
    analyzer2.close()
