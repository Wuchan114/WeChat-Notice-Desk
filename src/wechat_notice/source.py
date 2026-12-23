"""Adapter for the local WeChatDataAnalysis HTTP API.

This module never touches WeChat processes, memory or encrypted databases and
never extracts keys itself. To refresh a snapshot it asks WeChatDataAnalysis
to use the database key that the companion tool already saved, then reads the
new snapshot through the same loopback API.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

import httpx


class SourceError(RuntimeError):
    """Base error for the WeChat data source adapter."""


class SourceUnavailable(SourceError):
    """The local WeChatDataAnalysis API is not reachable."""


class SourceRequestError(SourceError):
    """The API returned an error or an unexpected payload."""


@dataclass(slots=True)
class SourceAccount:
    id: str
    label: str
    is_default: bool = False
    db_storage_path: str = ""


@dataclass(slots=True)
class SourceGroup:
    conversation_id: str
    name: str
    is_enterprise_group: bool = False
    last_message_time: str = ""
    is_top: bool = False


@dataclass(slots=True)
class SourceMessagePage:
    messages: list[dict[str, Any]]
    has_more: bool
    source: str


@dataclass(slots=True)
class SnapshotRefreshResult:
    status: str
    total_databases: int = 0
    success_count: int = 0
    failure_count: int = 0
    diagnostic_warning_count: int = 0
    message: str = ""


# Plain group messages and common structured cards are cheap to analyze.
# Images/emojis/stickers are stored but not sent to the model (no OCR in MVP).
_DIRECT_ELIGIBLE_KINDS = frozenset({"text", "quote", "link", "file", "location"})
_SYSTEM_NOTICE_RE = re.compile(
    r"(公告|通知|提醒|截止|会议|活动|改期|取消|报名|缴费|安排|领取|登记|公示|开会|讲座|考试|提交|集合)",
    re.IGNORECASE,
)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value) if value is not None and str(value).strip() != "" else default
    except (TypeError, ValueError):
        return default


def _safe_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _clean_text(value: str) -> str:
    # Keep message formatting paragraphs but avoid giant binary-looking blobs.
    value = str(value or "").replace("\x00", "").strip()
    return value[:8000]


def analysis_eligibility(
    *,
    kind: str,
    text: str,
    title: str = "",
    voice_transcript: str = "",
) -> str:
    """Return ``pending`` for messages worth sending to the LLM, else ``skipped``."""

    if kind in _DIRECT_ELIGIBLE_KINDS:
        return "pending" if (text or title or kind == "location") else "skipped"
    if kind == "voice":
        return "pending" if voice_transcript else "skipped"
    if kind == "system":
        return "pending" if _SYSTEM_NOTICE_RE.search(text or "") else "skipped"
    return "skipped"


def normalize_message(payload: dict[str, Any]) -> dict[str, Any]:
    """Convert one WeChatDataAnalysis message into our minimal stored shape.

    The upstream tool returns many UI-specific fields (avatars, media URLs,
    transfer internals, etc.). We persist only what notice extraction and
    source tracing need.
    """

    local_type = _safe_int(payload.get("type"))
    local_id = _safe_int(payload.get("localId"))
    server_id = _safe_int(payload.get("serverId"))
    sent_at = _safe_int(payload.get("createTime"))
    is_sent = bool(payload.get("isSent"))
    kind = (_safe_str(payload.get("renderType")) or "unknown").lower()
    text = _clean_text(_safe_str(payload.get("content")))
    title = _clean_text(_safe_str(payload.get("title")))
    url = _safe_str(payload.get("url"))
    quote_text = _clean_text(_safe_str(payload.get("quoteContent")))
    quote_sender = _safe_str(payload.get("quoteUsername"))
    voice_transcript = _clean_text(_safe_str(payload.get("voiceTranscript")))
    sender_username = _safe_str(payload.get("senderUsername"))
    sender_name = _safe_str(payload.get("senderDisplayName")) or _safe_str(
        payload.get("senderEnterpriseName")
    )
    if not sender_name:
        sender_name = "我" if is_sent else (sender_username or "未知成员")

    at_values = payload.get("atUsernames") or []
    if not isinstance(at_values, list):
        at_values = []
    at_usernames = [str(item).strip() for item in at_values if str(item).strip()][:50]

    source_message_id = _safe_str(payload.get("id"))
    if not source_message_id:
        # Most WeChatDataAnalysis messages have an id like
        # "message_0:table:123". For odd fixtures without one, synthesize a
        # stable fingerprint instead of dropping the message.
        fallback = {
            "localId": local_id,
            "serverId": server_id,
            "createTime": sent_at,
            "sender": sender_username,
            "type": local_type,
            "text": text,
        }
        digest = hashlib.sha256(
            json.dumps(fallback, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        source_message_id = f"fallback:{digest[:32]}"

    state = analysis_eligibility(
        kind=kind, text=text, title=title, voice_transcript=voice_transcript
    )
    hash_input = {
        "sent_at": sent_at,
        "sender_username": sender_username,
        "kind": kind,
        "text": text,
        "title": title,
        "url": url,
        "quote_text": quote_text,
        "quote_sender": quote_sender,
        "voice_transcript": voice_transcript,
        "at_usernames": at_usernames,
        "is_sent": is_sent,
    }
    content_hash = hashlib.sha256(
        json.dumps(hash_input, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return {
        "source_message_id": source_message_id,
        "server_id": server_id,
        "local_id": local_id,
        "sent_at": sent_at,
        "sender_username": sender_username,
        "sender_name": sender_name[:200],
        "kind": kind,
        "local_type": local_type,
        "text": text,
        "title": title,
        "url": url[:2000],
        "quote_text": quote_text,
        "quote_sender": quote_sender[:200],
        "voice_transcript": voice_transcript,
        "at_usernames": at_usernames,
        "is_sent": int(is_sent),
        "content_hash": content_hash,
        "analysis_state": state,
    }


class WeChatDataSource:
    """Synchronous HTTP client for the local companion API."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 60.0,
        refresh_timeout: float = 600.0,
        transport: httpx.BaseTransport | None = None,
        page_size: int = 200,
    ) -> None:
        self.base_url = str(base_url or "").rstrip("/")
        self.page_size = int(page_size)
        self.refresh_timeout = float(refresh_timeout)
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout, connect=5.0),
            transport=transport,
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        self._client.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        try:
            request_kwargs: dict[str, Any] = {"params": params, "json": json_body}
            if timeout is not None:
                request_kwargs["timeout"] = httpx.Timeout(timeout, connect=5.0)
            response = self._client.request(method, path, **request_kwargs)
        except httpx.TimeoutException as exc:
            raise SourceUnavailable(
                "读取本地微信数据接口超时，请确认 WeChatDataAnalysis 正在运行。"
            ) from exc
        except httpx.RequestError as exc:
            raise SourceUnavailable(
                f"无法连接 WeChatDataAnalysis（{self.base_url}）。"
                "请先启动并完成解密，再重试同步。"
            ) from exc
        if response.status_code >= 400:
            detail = ""
            try:
                detail = str(response.json().get("detail") or "")
            except Exception:
                detail = ""
            message = f"微信数据接口返回 HTTP {response.status_code}"
            if detail:
                message += f"：{detail[:240]}"
            raise SourceRequestError(message)
        try:
            return response.json()
        except ValueError as exc:
            raise SourceRequestError("微信数据接口返回了非 JSON 内容。") from exc

    def health(self) -> dict[str, Any]:
        payload = self._request("GET", "/api/health")
        if not isinstance(payload, dict):
            raise SourceRequestError("微信数据接口健康检查响应格式异常。")
        return payload

    def list_accounts(self) -> list[SourceAccount]:
        payload = self._request("GET", "/api/chat/accounts")
        if not isinstance(payload, dict):
            raise SourceRequestError("账号列表响应格式异常。")
        accounts_raw = payload.get("accounts") or []
        infos = {
            _safe_str(item.get("account")): item
            for item in (payload.get("accountInfos") or [])
            if isinstance(item, dict)
        }
        default = _safe_str(payload.get("default_account"))
        accounts: list[SourceAccount] = []
        for account_id in accounts_raw:
            aid = _safe_str(account_id)
            if not aid:
                continue
            info = infos.get(aid) or {}
            label = (
                _safe_str(info.get("selfDisplayName"))
                or _safe_str(info.get("displayName"))
                or _safe_str(info.get("nickname"))
            )
            if not label:
                label = f"微信账号 {len(accounts) + 1}"
            db_storage_path = (
                _safe_str(info.get("dataSourcePath"))
                or _safe_str(info.get("dbStoragePath"))
                or _safe_str(info.get("path"))
            )
            accounts.append(
                SourceAccount(
                    id=aid,
                    label=label,
                    is_default=aid == default,
                    db_storage_path=db_storage_path,
                )
            )
        return accounts

    def refresh_snapshot(self, account_id: str) -> SnapshotRefreshResult:
        """Ask WeChatDataAnalysis to refresh its decrypted snapshot.

        We do not extract keys ourselves. We read the key that the companion
        tool already saved for this account and hand it straight back to that
        same tool's existing ``/api/decrypt`` endpoint. The key is never
        logged, stored by this application, or returned to the browser.
        """

        accounts_payload = self._request("GET", "/api/chat/accounts")
        info = None
        for item in accounts_payload.get("accountInfos") or []:
            if isinstance(item, dict) and _safe_str(item.get("account")) == account_id:
                info = item
                break
        if info is None:
            raise SourceRequestError("WeChatDataAnalysis 中找不到要刷新的微信账号。")
        db_storage_path = (
            _safe_str(info.get("dataSourcePath"))
            or _safe_str(info.get("dbStoragePath"))
            or _safe_str(info.get("path"))
        )
        if not db_storage_path:
            raise SourceError(
                "WeChatDataAnalysis 没有提供该账号的数据库路径，无法刷新快照。"
                "请先在 WeChatDataAnalysis 中完成一次解密。"
            )

        keys_payload = self._request(
            "GET",
            "/api/keys",
            params={"account": account_id, "db_storage_path": db_storage_path},
        )
        keys = keys_payload.get("keys") if isinstance(keys_payload, dict) else None
        saved_key = _safe_str((keys or {}).get("db_key"))
        if not saved_key:
            raise SourceError(
                "WeChatDataAnalysis 尚未保存该账号的数据库密钥，无法自动刷新快照。"
                "请先在 WeChatDataAnalysis 中完成一次解密并保存密钥，再重试同步。"
            )
        if not re.fullmatch(r"[0-9a-fA-F]{64}", saved_key):
            raise SourceError("WeChatDataAnalysis 保存的数据库密钥格式不可用，请在原工具中重新获取或解密。")

        try:
            payload = self._request(
                "POST",
                "/api/decrypt",
                json_body={"key": saved_key, "db_storage_path": db_storage_path},
                timeout=self.refresh_timeout,
            )
        finally:
            # Only a transient local variable. Drop the reference as soon as
            # the request finishes; this application never persists it.
            del saved_key

        if not isinstance(payload, dict):
            raise SourceRequestError("WeChatDataAnalysis 的刷新响应格式异常。")
        status = _safe_str(payload.get("status"))
        total = _safe_int(payload.get("total_databases"))
        success = _safe_int(payload.get("success_count"))
        failure = _safe_int(payload.get("failure_count"))
        warnings = _safe_int(payload.get("diagnostic_warning_count"))
        message = _safe_str(payload.get("message"))
        if status != "completed" or success <= 0 or failure > 0:
            detail = message or f"成功 {success}/{total} 个数据库"
            raise SourceError(f"刷新微信快照未完全成功：{detail[:300]}")
        return SnapshotRefreshResult(
            status="refreshed",
            total_databases=total,
            success_count=success,
            failure_count=failure,
            diagnostic_warning_count=warnings,
            message=message,
        )

    def list_groups(self, account_id: str) -> list[SourceGroup]:
        payload = self._request(
            "GET",
            "/api/chat/sessions",
            params={
                "account": account_id,
                "limit": 2000,
                "include_hidden": "false",
                "include_official": "false",
            },
        )
        if not isinstance(payload, dict) or payload.get("status") not in {"success", "ok"}:
            raise SourceRequestError("读取会话列表失败。")
        groups: list[SourceGroup] = []
        # Preserve the API order. WeChatDataAnalysis reads session.db in the
        # same order as the WeChat desktop chat list (pinned first, then most
        # recent activity). Do not re-sort by time or name here.
        for session in payload.get("sessions") or []:
            if not isinstance(session, dict):
                continue
            username = _safe_str(session.get("username"))
            is_group = bool(session.get("isGroup")) or username.endswith("@chatroom")
            if not username or not is_group:
                continue
            name = _safe_str(session.get("name")) or username
            groups.append(
                SourceGroup(
                    conversation_id=username,
                    name=name,
                    is_enterprise_group=bool(session.get("isEnterpriseGroup")),
                    last_message_time=_safe_str(session.get("lastMessageTime")),
                    is_top=bool(session.get("isTop")),
                )
            )
        return groups

    def fetch_messages(
        self,
        *,
        account_id: str,
        conversation_id: str,
        limit: int | None = None,
        offset: int = 0,
        order: str = "desc",
    ) -> SourceMessagePage:
        page_limit = min(max(int(limit or self.page_size), 1), 500)
        payload = self._request(
            "GET",
            "/api/chat/messages",
            params={
                "username": conversation_id,
                "account": account_id,
                "limit": page_limit,
                "offset": max(0, int(offset)),
                "order": "asc" if order == "asc" else "desc",
                # Explicitly read the decrypted snapshot, never the
                # native real-time path.
                "source": "decrypted",
            },
        )
        if not isinstance(payload, dict) or payload.get("status") != "success":
            message = ""
            if isinstance(payload, dict):
                message = _safe_str(payload.get("message") or payload.get("errmsg"))
            raise SourceRequestError(message or "读取聊天记录失败。")
        messages = payload.get("messages") or []
        if not isinstance(messages, list):
            raise SourceRequestError("聊天记录响应格式异常。")
        return SourceMessagePage(
            messages=[item for item in messages if isinstance(item, dict)],
            has_more=bool(payload.get("hasMore")),
            source=_safe_str(payload.get("source")) or "decrypted",
        )
