from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from wechat_notice.calendar_service import CalendarService
from wechat_notice.config import AppConfig
from wechat_notice.db import Database
from wechat_notice.llm import AnalysisResult, LLMUsage, NoticeDraft
from wechat_notice.sync_service import SyncService

NOW = 1_800_000_000


def wcda_message(
    index: int,
    content: str,
    sent_at: int,
    *,
    render_type: str = "text",
    local_type: int = 1,
    sender: str = "同学甲",
    username: str = "wxid_member_a",
    is_sent: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": f"message_0:Msg_{index}:{index}",
        "localId": index,
        "serverId": 700000 + index,
        "type": local_type,
        "createTime": sent_at,
        "senderUsername": username,
        "senderDisplayName": sender,
        "isSent": is_sent,
        "renderType": render_type,
        "content": content,
        "atUsernames": [],
        "title": "",
        "url": "",
        "quoteContent": "",
        "quoteUsername": "",
        "voiceTranscript": "",
    }
    payload.update(extra)
    return payload


def make_config(tmp_path, **overrides: Any) -> AppConfig:
    values = {
        "data_dir": tmp_path / "data",
        "wcda_base_url": "http://wcda.test",
        "sync_interval_seconds": 300,
        "sync_overlap_seconds": 21600,
        "sync_max_pages": 10,
        "sync_page_size": 200,
        "backfill_days": 7,
        "timezone": "Asia/Shanghai",
        "deepseek_api_key": "test-secret-key",
        "deepseek_model": "deepseek-chat",
        "deepseek_base_url": "https://api.deepseek.test",
        "deepseek_timeout_seconds": 10.0,
        "llm_max_messages_per_run": 240,
        "llm_batch_max_messages": 60,
        "llm_batch_max_chars": 12000,
        "app_host": "127.0.0.1",
        "app_port": 8765,
        "wcda_timeout_seconds": 10.0,
    }
    values.update(overrides)
    config = AppConfig(**values)
    config.ensure_dirs()
    return config


class FakeSource:
    def __init__(self) -> None:
        self.accounts = [{"id": "acct-1", "label": "测试账号", "is_default": True}]
        self.groups: dict[tuple[str, str], dict[str, Any]] = {}
        self.messages: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.fail_conversations: set[str] = set()
        self.fail_list_groups = False
        self.fetch_calls: list[dict[str, Any]] = []
        self.refresh_calls: list[str] = []
        self.refresh_error: Exception | None = None
        self.refresh_errors: dict[str, Exception] = {}
        self.events: list[tuple[str, str]] = []
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def health(self) -> dict[str, Any]:
        return {"status": "healthy", "service": "fake-wcda"}

    def list_accounts(self):
        from wechat_notice.source import SourceAccount

        return [SourceAccount(**item) for item in self.accounts]

    def list_groups(self, account_id: str):
        from wechat_notice.source import SourceError, SourceGroup

        if self.fail_list_groups:
            raise SourceError("source list failed")
        result = []
        for (account, _conversation), group in self.groups.items():
            if account != account_id:
                continue
            result.append(
                SourceGroup(
                    conversation_id=group["conversation_id"],
                    name=group["name"],
                    is_enterprise_group=bool(group.get("is_enterprise_group")),
                    last_message_time=str(group.get("last_message_time") or ""),
                    is_top=bool(group.get("is_top")),
                )
            )
        return result

    def refresh_snapshot(self, account_id: str):
        from wechat_notice.source import SnapshotRefreshResult, SourceError

        self.refresh_calls.append(account_id)
        self.events.append(("refresh", account_id))
        error = self.refresh_errors.get(account_id) or self.refresh_error
        if error is not None:
            if isinstance(error, SourceError):
                raise error
            raise SourceError(str(error)) from error
        return SnapshotRefreshResult(
            status="refreshed",
            total_databases=20,
            success_count=20,
            failure_count=0,
        )

    def add_group(
        self,
        conversation_id: str,
        name: str,
        *,
        account_id: str = "acct-1",
        is_top: bool = False,
    ) -> None:
        self.groups[(account_id, conversation_id)] = {
            "conversation_id": conversation_id,
            "name": name,
            "is_enterprise_group": False,
            "last_message_time": 0,
            "is_top": is_top,
        }
        self.messages.setdefault((account_id, conversation_id), [])

    def add_messages(self, conversation_id: str, messages: list[dict[str, Any]], *, account_id: str = "acct-1") -> None:
        existing = self.messages.setdefault((account_id, conversation_id), [])
        by_id = {str(item["id"]): item for item in existing}
        for item in messages:
            by_id[str(item["id"])] = item
        ordered = sorted(
            by_id.values(),
            key=lambda item: (int(item.get("createTime") or 0), int(item.get("localId") or 0)),
        )
        self.messages[(account_id, conversation_id)] = ordered
        if ordered:
            self.groups[(account_id, conversation_id)]["last_message_time"] = int(
                ordered[-1].get("createTime") or 0
            )

    def fetch_messages(self, *, account_id: str, conversation_id: str, limit: int = 200, offset: int = 0, order: str = "desc"):
        from wechat_notice.source import SourceError, SourceMessagePage

        self.fetch_calls.append(
            {
                "account_id": account_id,
                "conversation_id": conversation_id,
                "limit": limit,
                "offset": offset,
                "order": order,
            }
        )
        self.events.append(("fetch", conversation_id))
        if conversation_id in self.fail_conversations:
            raise SourceError("该群读取失败（测试）")
        all_messages = list(self.messages.get((account_id, conversation_id), []))
        if order != "asc":
            all_messages.reverse()
        page = all_messages[offset : offset + limit]
        return SourceMessagePage(
            messages=list(page),
            has_more=offset + len(page) < len(all_messages),
            source="decrypted",
        )


@dataclass
class FakeAnalyzer:
    configured: bool = True
    result_factory: Any = None
    error: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    closed: bool = False

    def close(self) -> None:
        self.closed = True

    def is_configured(self) -> bool:
        return self.configured

    def analyze(self, *, group_name: str, messages: list[dict[str, Any]], preferences: dict[str, Any]) -> AnalysisResult:
        self.calls.append(
            {
                "group_name": group_name,
                "messages": messages,
                "preferences": preferences,
            }
        )
        if self.error is not None:
            raise self.error
        if self.result_factory is not None:
            result = self.result_factory(group_name, messages, preferences)
            if isinstance(result, AnalysisResult):
                return result
            return AnalysisResult(
                notices=[NoticeDraft.model_validate(item) for item in result],
                usage=LLMUsage(prompt_tokens=100, completion_tokens=35),
                model="deepseek-test",
            )
        notice = NoticeDraft(
            title=f"{group_name}：测试通知",
            category="announcement",
            importance="medium",
            importance_reason="来自测试群的消息",
            summary="这是一条测试通知摘要。",
            action_required="查看原文",
            confidence=0.9,
            source_message_ids=[str(item["source_message_id"]) for item in messages],
        )
        return AnalysisResult(
            notices=[notice],
            usage=LLMUsage(prompt_tokens=100 * len(messages), completion_tokens=35),
            model="deepseek-test",
        )


@pytest.fixture
def config(tmp_path):
    return make_config(tmp_path)


@pytest.fixture
def db(config):
    return Database(config.db_path)


@pytest.fixture
def fake_source():
    return FakeSource()


@pytest.fixture
def fake_analyzer():
    return FakeAnalyzer()


@pytest.fixture
def calendar(db, config):
    return CalendarService(db, config.tz)


@pytest.fixture
def sync_service(db, config, fake_source, fake_analyzer, calendar):
    return SyncService(
        db=db,
        source=fake_source,
        analyzer=fake_analyzer,
        calendar=calendar,
        config=config,
    )


@pytest.fixture
def enabled_group(db):
    group_id = db.upsert_group(
        account_id="acct-1",
        conversation_id="12345@chatroom",
        name="测试通知群",
        enabled=True,
    )
    return db.get_group(group_id)
