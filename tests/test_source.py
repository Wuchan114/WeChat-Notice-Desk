from __future__ import annotations

import json

import httpx
import pytest

from tests.conftest import wcda_message
from wechat_notice.source import (
    SourceError,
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
                        {"username": "pinned@chatroom", "name": "Z 置顶群", "isGroup": True, "isTop": True, "lastMessageTime": "09:00", "lastMessage": "不应使用"},
                        {"username": "friend", "name": "好友", "isGroup": False, "lastMessageTime": 100},
                        {"username": "latest@chatroom", "name": "A 最新群", "isGroup": True, "lastMessageTime": "20:00"},
                        {"username": "older@chatroom", "name": "M 较早群", "isEnterpriseGroup": True, "isGroup": True, "lastMessageTime": "08:00"},
                    ],
                },
            )
        if request.url.path == "/api/chat/messages":
            assert request.url.params["username"] == "pinned@chatroom"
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
    # API order is preserved exactly: pinned, then recent, then older. It is
    # neither name order (A/M/Z) nor a re-sort by our adapter.
    assert [(g.conversation_id, g.name, g.is_top) for g in groups] == [
        ("pinned@chatroom", "Z 置顶群", True),
        ("latest@chatroom", "A 最新群", False),
        ("older@chatroom", "M 较早群", False),
    ]
    assert groups[0].last_message_time == "09:00"
    page = client.fetch_messages(
        account_id="acct-1", conversation_id="pinned@chatroom", limit=10, offset=0, order="desc"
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


_SAVED_KEY = "0123456789abcdef" * 4
_DB_PATH = r"C:\Users\demo\xwechat_files\wxid_demo\db_storage"


def _refresh_handler(*, db_key: str = _SAVED_KEY, decrypt_response: dict | None = None, calls: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        if request.url.path == "/api/chat/accounts":
            return httpx.Response(
                200,
                json={
                    "accounts": ["acct-1"],
                    "default_account": "acct-1",
                    "accountInfos": [
                        {
                            "account": "acct-1",
                            "displayName": "演示账号",
                            "dataSourcePath": _DB_PATH,
                        }
                    ],
                },
            )
        if request.url.path == "/api/keys":
            assert request.method == "GET"
            assert request.url.params["account"] == "acct-1"
            assert request.url.params["db_storage_path"] == _DB_PATH
            return httpx.Response(200, json={"status": "success", "keys": {"db_key": db_key}})
        if request.url.path == "/api/decrypt":
            assert request.method == "POST"
            body = json.loads(request.content.decode("utf-8"))
            assert body == {"key": db_key, "db_storage_path": _DB_PATH}
            return httpx.Response(
                200,
                json=decrypt_response
                or {
                    "status": "completed",
                    "total_databases": 20,
                    "success_count": 20,
                    "failure_count": 0,
                    "diagnostic_warning_count": 0,
                    "message": "解密完成",
                },
            )
        return httpx.Response(404, json={"detail": "not found"})

    return handler


def test_refresh_uses_wcda_saved_key_and_existing_decrypt_endpoint_without_logging_key(caplog):
    calls: list[httpx.Request] = []
    client = WeChatDataSource(
        "http://wcda.test",
        transport=httpx.MockTransport(_refresh_handler(calls=calls)),
        refresh_timeout=123,
    )
    with caplog.at_level("DEBUG"):
        result = client.refresh_snapshot("acct-1")
    client.close()

    assert result.status == "refreshed"
    assert result.total_databases == 20
    assert result.success_count == 20
    assert result.failure_count == 0
    assert [request.url.path for request in calls] == [
        "/api/chat/accounts",
        "/api/keys",
        "/api/decrypt",
    ]
    assert all(request.method in {"GET", "POST"} for request in calls)
    assert _SAVED_KEY not in caplog.text
    assert _SAVED_KEY not in repr(result)


def test_refresh_requires_saved_key_and_does_not_try_to_scan_or_hook():
    calls: list[httpx.Request] = []
    client = WeChatDataSource(
        "http://wcda.test",
        transport=httpx.MockTransport(_refresh_handler(db_key="", calls=calls)),
    )
    with pytest.raises(SourceError) as excinfo:
        client.refresh_snapshot("acct-1")
    client.close()
    assert "尚未保存" in str(excinfo.value)
    assert "完成一次解密" in str(excinfo.value)
    assert [request.url.path for request in calls] == ["/api/chat/accounts", "/api/keys"]


def test_refresh_reports_partial_failure_without_leaking_key():
    failed = {
        "status": "failed",
        "total_databases": 20,
        "success_count": 18,
        "failure_count": 2,
        "message": "部分数据库解密失败",
    }
    client = WeChatDataSource(
        "http://wcda.test",
        transport=httpx.MockTransport(_refresh_handler(decrypt_response=failed)),
    )
    with pytest.raises(SourceError) as excinfo:
        client.refresh_snapshot("acct-1")
    client.close()
    message = str(excinfo.value)
    assert "未完全成功" in message
    assert "部分数据库解密失败" in message
    assert _SAVED_KEY not in message


def test_refresh_missing_path_or_bad_key_format_fails_clearly():
    def no_path_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"accounts": ["acct-1"], "default_account": "acct-1", "accountInfos": [{"account": "acct-1"}]},
        )

    client = WeChatDataSource("http://wcda.test", transport=httpx.MockTransport(no_path_handler))
    with pytest.raises(SourceError) as excinfo:
        client.refresh_snapshot("acct-1")
    client.close()
    assert "数据库路径" in str(excinfo.value)

    client2 = WeChatDataSource(
        "http://wcda.test",
        transport=httpx.MockTransport(_refresh_handler(db_key="not-64-hex")),
    )
    with pytest.raises(SourceError) as excinfo2:
        client2.refresh_snapshot("acct-1")
    client2.close()
    assert "密钥格式不可用" in str(excinfo2.value)

    client3 = WeChatDataSource(
        "http://wcda.test", transport=httpx.MockTransport(_refresh_handler())
    )
    with pytest.raises(SourceError):
        client3.refresh_snapshot("missing-account")
    client3.close()
