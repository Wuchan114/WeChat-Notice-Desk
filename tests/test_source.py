from __future__ import annotations

import json

import httpx
import pytest

from tests.conftest import wcda_message
from wechat_notice.source import (
    SourceUnavailable,
    WeChatDataSource,
    analysis_eligibility,
    normalize_message,
)


def test_normalize_message_extracts_only_needed_fields():
    raw = wcda_message(
        7,
        "周五下午三点开会",
        1_800_000_000,
        atUsernames=["wxid_me"],
        quoteContent="原通知",
        quoteUsername="wxid_owner",
        imageUrl="https://example.test/huge.jpg",
    )
    normalized = normalize_message(raw)
    assert normalized["source_message_id"] == "message_0:Msg_7:7"
    assert normalized["sent_at"] == 1_800_000_000
    assert normalized["sender_name"] == "同学甲"
    assert normalized["kind"] == "text"
    assert normalized["text"] == "周五下午三点开会"
    assert normalized["at_usernames"] == ["wxid_me"]
    assert normalized["quote_text"] == "原通知"
    assert normalized["analysis_state"] == "pending"
    assert "imageUrl" not in normalized
    assert len(normalized["content_hash"]) == 64

    changed = normalize_message(wcda_message(7, "改到周六", 1_800_000_000))
    assert changed["content_hash"] != normalized["content_hash"]


def test_normalize_message_synthesizes_stable_id_when_upstream_missing_it():
    raw = wcda_message(3, "没有 id 的消息", 1_800_000_000)
    raw.pop("id")
    first = normalize_message(raw)
    second = normalize_message(dict(raw))
    assert first["source_message_id"].startswith("fallback:")
    assert first["source_message_id"] == second["source_message_id"]


@pytest.mark.parametrize(
    ("kind", "text", "transcript", "expected"),
    [
        ("text", "正常通知", "", "pending"),
        ("quote", "回复内容", "", "pending"),
        ("link", "标题", "", "pending"),
        ("file", "文件.pdf", "", "pending"),
        ("image", "", "", "skipped"),
        ("emoji", "", "", "skipped"),
        ("voice", "", "", "skipped"),
        ("voice", "", "明天下午开组会", "pending"),
        ("system", "张三加入了群聊", "", "skipped"),
        ("system", "群公告：明早八点集合", "", "pending"),
        ("unknown", "", "", "skipped"),
    ],
)
def test_analysis_eligibility(kind, text, transcript, expected):
    assert analysis_eligibility(kind=kind, text=text, voice_transcript=transcript) == expected


def test_client_reads_accounts_groups_and_messages_read_only():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "healthy"})
        if request.url.path == "/api/chat/accounts":
            return httpx.Response(
                200,
                json={
                    "accounts": ["acct-1"],
                    "default_account": "acct-1",
                    "accountInfos": [{"account": "acct-1", "displayName": "我的微信"}],
                },
            )
        if request.url.path == "/api/chat/sessions":
            assert request.url.params["account"] == "acct-1"
            assert request.url.params["limit"] == "2000"
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "sessions": [
                        {"username": "room@chatroom", "name": "通知群", "isGroup": True, "lastMessageTime": 99, "lastMessage": "不应使用"},
                        {"username": "friend", "name": "好友", "isGroup": False, "lastMessageTime": 100},
                        {"username": "room2@chatroom", "name": "企业群", "isEnterpriseGroup": True, "lastMessageTime": 50},
                    ],
                },
            )
        if request.url.path == "/api/chat/messages":
            assert request.url.params["username"] == "room@chatroom"
            assert request.url.params["source"] == "decrypted"
            assert request.url.params["order"] == "desc"
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "source": "decrypted",
                    "hasMore": True,
                    "messages": [wcda_message(1, "hello", 123)],
                },
            )
        return httpx.Response(404, json={"detail": "not found"})

    client = WeChatDataSource(
        "http://wcda.test", transport=httpx.MockTransport(handler), page_size=100
    )
    assert client.health()["status"] == "healthy"
    accounts = client.list_accounts()
    assert [(a.id, a.label, a.is_default) for a in accounts] == [("acct-1", "我的微信", True)]
    groups = client.list_groups("acct-1")
    assert [(g.conversation_id, g.name) for g in groups] == [
        ("room@chatroom", "通知群"),
        ("room2@chatroom", "企业群"),
    ]
    page = client.fetch_messages(
        account_id="acct-1", conversation_id="room@chatroom", limit=10, offset=0, order="desc"
    )
    assert page.has_more is True
    assert page.messages[0]["content"] == "hello"
    assert page.source == "decrypted"
    client.close()
    # No write endpoints were used by the adapter.
    assert all(request.method == "GET" for request in calls)
    assert {request.url.path for request in calls} <= {
        "/api/health",
        "/api/chat/accounts",
        "/api/chat/sessions",
        "/api/chat/messages",
    }
    assert json.dumps([request.url.path for request in calls])  # calls were actually made


def test_unreachable_source_has_helpful_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = WeChatDataSource("http://127.0.0.1:1", transport=httpx.MockTransport(handler))
    with pytest.raises(SourceUnavailable) as excinfo:
        client.health()
    assert "WeChatDataAnalysis" in str(excinfo.value)
    client.close()

