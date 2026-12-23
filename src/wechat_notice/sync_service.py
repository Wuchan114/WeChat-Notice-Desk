"""Snapshot sync and LLM analysis orchestration."""

from __future__ import annotations

import hashlib
import logging
import re
import time
from typing import Any

from . import __version__
from .calendar_service import CalendarError, CalendarService
from .config import AppConfig
from .db import Database
from .llm import (
    LLMError,
    NoticeAnalyzer,
    NoticeDraft,
    build_batches,
)
from .source import SourceError, WeChatDataSource, normalize_message
from .timeutil import normalize_ai_time, utc_now_iso

logger = logging.getLogger(__name__)

_SPACE_RE = re.compile(r"\s+")


def _compact(value: Any, limit: int) -> str:
    return _SPACE_RE.sub(" ", str(value or "")).strip()[:limit]


class SyncService:
    def __init__(
        self,
        *,
        db: Database,
        source: WeChatDataSource,
        analyzer: NoticeAnalyzer,
        calendar: CalendarService,
        config: AppConfig,
    ) -> None:
        self.db = db
        self.source = source
        self.analyzer = analyzer
        self.calendar = calendar
        self.config = config

    # ------------------------------------------------------------------ public
    def run_sync(self, trigger: str = "manual", *, now_epoch: int | None = None) -> dict[str, Any]:
        started_at = utc_now_iso()
        run_id = self.db.create_sync_run(trigger, started_at)
        counters: dict[str, int] = {
            "groups_total": 0,
            "groups_ok": 0,
            "groups_failed": 0,
            "messages_fetched": 0,
            "messages_new": 0,
            "messages_updated": 0,
            "analysis_messages": 0,
            "notices_created": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
        }
        details: dict[str, Any] = {
            "notes": [],
            "group_errors": [],
            "analysis_errors": [],
            "snapshot_refreshes": [],
            "snapshot_errors": [],
            "auto_scheduled": 0,
        }
        status = "success"
        analysis_errors: list[dict[str, Any]] = []
        try:
            now = int(now_epoch if now_epoch is not None else time.time())
            groups = self.db.list_groups(enabled_only=True)
            counters["groups_total"] = len(groups)
            if not groups:
                details["notes"].append("还没有启用任何群。请先在「群组」页选择要读取的群。")

            refresh_failures: dict[str, str] = {}
            if groups:
                refresh_failures = self._refresh_snapshots(groups, details=details)

            for group in groups:
                refresh_error = refresh_failures.get(str(group["account_id"]))
                if refresh_error:
                    counters["groups_failed"] += 1
                    message = f"刷新微信快照失败，未读取消息：{refresh_error}"[:500]
                    details["group_errors"].append(
                        {
                            "group_id": group["id"],
                            "group_name": group.get("name") or "",
                            "error": message,
                        }
                    )
                    self.db.update_group_sync(
                        int(group["id"]),
                        cursor_ts=group.get("cursor_ts"),
                        status="error",
                        error=message,
                    )
                    continue
                try:
                    stats = self._sync_group(group, now=now, details=details)
                    counters["groups_ok"] += 1
                    for key in ("messages_fetched", "messages_new", "messages_updated"):
                        counters[key] += int(stats.get(key, 0))
                except SourceError as exc:
                    counters["groups_failed"] += 1
                    message = str(exc)[:400]
                    details["group_errors"].append(
                        {"group_id": group["id"], "group_name": group.get("name") or "", "error": message}
                    )
                    self.db.update_group_sync(
                        int(group["id"]),
                        cursor_ts=group.get("cursor_ts"),
                        status="error",
                        error=message,
                    )
                    logger.warning(
                        "group sync failed group_id=%s error_type=%s", group["id"], type(exc).__name__
                    )
                except Exception as exc:  # pragma: no cover - defensive boundary
                    counters["groups_failed"] += 1
                    message = f"处理该群时出现内部错误（{type(exc).__name__}）"
                    details["group_errors"].append(
                        {"group_id": group["id"], "group_name": group.get("name") or "", "error": message}
                    )
                    self.db.update_group_sync(
                        int(group["id"]),
                        cursor_ts=group.get("cursor_ts"),
                        status="error",
                        error=message,
                    )
                    logger.exception("group sync crashed group_id=%s", group["id"])

            if groups and counters["groups_ok"] > 0:
                analysis_stats, analysis_skipped, analysis_errors = self._analyze_pending(
                    details=details
                )
                for key, value in analysis_stats.items():
                    counters[key] = counters.get(key, 0) + int(value)
                details["analysis_errors"].extend(analysis_errors)
                if analysis_skipped:
                    details["notes"].append("尚未配置 DeepSeek API Key，已只同步原文，待分析消息会保留。")
                if analysis_errors:
                    status = "partial"
                if any(note.startswith("部分群") for note in details["notes"]):
                    status = "partial" if status == "success" else status

            if counters["groups_failed"]:
                if counters["groups_ok"] or counters["groups_failed"] < counters["groups_total"]:
                    status = "partial"
                else:
                    status = "failed"
            if analysis_errors and status == "success":
                status = "partial"
        except Exception as exc:  # pragma: no cover - catastrophic boundary
            status = "failed"
            details["notes"].append("同步过程中出现内部错误，详情已写入应用日志。")
            logger.exception("sync run crashed run_id=%s", run_id)
            self.db.finish_sync_run(
                run_id,
                status="failed",
                finished_at=utc_now_iso(),
                **counters,
                details=details,
                error=f"同步过程出现内部错误（{type(exc).__name__}）",
            )
            return self.db.latest_sync_run() or {
                "id": run_id,
                "status": "failed",
                "trigger": trigger,
                "started_at": started_at,
                **counters,
                "details": details,
            }

        error_text = ""
        if status == "failed":
            error_text = (
                "同步失败，请检查 WeChatDataAnalysis 是否运行、是否已保存该账号的数据库密钥，"
                "以及群组是否有效。"
            )
        elif status == "partial":
            error_text = "部分内容同步或分析失败，请查看本次同步详情。"
        self.db.finish_sync_run(
            run_id,
            status=status,
            finished_at=utc_now_iso(),
            **counters,
            details=details,
            error=error_text,
        )
        return self.db.latest_sync_run() or {"id": run_id, "status": status}

    # ------------------------------------------------------------- snapshot pull
    def _refresh_snapshots(
        self, groups: list[dict[str, Any]], *, details: dict[str, Any]
    ) -> dict[str, str]:
        """Refresh each account's snapshot once before any message is read."""

        failed: dict[str, str] = {}
        account_ids = sorted({str(group["account_id"]) for group in groups})
        for account_id in account_ids:
            try:
                result = self.source.refresh_snapshot(account_id)
            except SourceError as exc:
                message = str(exc)[:400]
                failed[account_id] = message
                details["snapshot_errors"].append({"account_id": account_id, "error": message})
                details["notes"].append(f"刷新微信快照失败：{message}")
                logger.warning(
                    "snapshot refresh failed account=%s error_type=%s",
                    account_id,
                    type(exc).__name__,
                )
                continue
            except Exception as exc:  # defensive boundary
                message = f"刷新微信快照时出现内部错误（{type(exc).__name__}）"
                failed[account_id] = message
                details["snapshot_errors"].append({"account_id": account_id, "error": message})
                details["notes"].append(message)
                logger.exception("snapshot refresh crashed account=%s", account_id)
                continue
            success_count = int(getattr(result, "success_count", 0) or 0)
            total_databases = int(getattr(result, "total_databases", 0) or 0)
            warning_count = int(getattr(result, "diagnostic_warning_count", 0) or 0)
            details["snapshot_refreshes"].append(
                {
                    "status": str(getattr(result, "status", "refreshed") or "refreshed"),
                    "success_count": success_count,
                    "total_databases": total_databases,
                    "diagnostic_warning_count": warning_count,
                }
            )
            logger.info(
                "snapshot refreshed account=%s databases=%s/%s warnings=%s",
                account_id,
                success_count,
                total_databases,
                warning_count,
            )
            if warning_count > 0:
                details["notes"].append(
                    f"快照已刷新，但 WeChatDataAnalysis 报告了 {warning_count} 条诊断告警。"
                )
        return failed

    def _sync_group(
        self, group: dict[str, Any], *, now: int, details: dict[str, Any]
    ) -> dict[str, int]:
        group_id = int(group["id"])
        account_id = str(group["account_id"])
        conversation_id = str(group["conversation_id"])
        settings = self.db.get_user_settings()
        backfill_days = max(1, int(settings.get("backfill_days") or self.config.backfill_days))
        old_cursor = int(group["cursor_ts"]) if group.get("cursor_ts") is not None else None
        if old_cursor is None:
            cutoff = now - backfill_days * 86400
        else:
            cutoff = old_cursor - max(0, int(self.config.sync_overlap_seconds))

        collected: dict[str, dict[str, Any]] = {}
        newest_seen = old_cursor or 0
        offset = 0
        reached_older = False
        truncated = False
        page_size = max(1, min(int(self.config.sync_page_size), 500))
        max_pages = max(1, int(self.config.sync_max_pages))

        for page_index in range(max_pages):
            page = self.source.fetch_messages(
                account_id=account_id,
                conversation_id=conversation_id,
                limit=page_size,
                offset=offset,
                order="desc",
            )
            if not page.messages:
                break
            for payload in page.messages:
                msg = normalize_message(payload)
                if msg["sent_at"]:
                    newest_seen = max(newest_seen, int(msg["sent_at"]))
                if msg["sent_at"] and msg["sent_at"] >= cutoff:
                    collected[str(msg["source_message_id"])] = msg
                else:
                    reached_older = True
            offset += len(page.messages)
            if reached_older or not page.has_more or len(page.messages) < page_size:
                break
            if page_index == max_pages - 1:
                truncated = True

        ordered = sorted(
            collected.values(),
            key=lambda item: (
                int(item["sent_at"]),
                int(item["local_id"]),
                str(item["source_message_id"]),
            ),
        )
        fetched_at = utc_now_iso()
        new_count, updated_count = self.db.upsert_raw_messages(
            group_id, ordered, now=fetched_at
        )
        new_cursor = max(old_cursor or 0, newest_seen) or None
        self.db.update_group_sync(
            group_id,
            cursor_ts=new_cursor,
            status="ok",
            error="",
            synced_at=fetched_at,
        )
        if truncated:
            details["notes"].append(
                f"部分群在单次分页上限内仍有更早消息未读取（群：{group.get('name') or group_id}）。"
            )
        logger.info(
            "group synced group_id=%s fetched=%s new=%s updated=%s",
            group_id,
            len(ordered),
            new_count,
            updated_count,
        )
        return {
            "messages_fetched": len(ordered),
            "messages_new": new_count,
            "messages_updated": updated_count,
        }

    # --------------------------------------------------------------- LLM extract
    def _analyze_pending(
        self, *, details: dict[str, Any]
    ) -> tuple[dict[str, int], bool, list[dict[str, Any]]]:
        stats: dict[str, int] = {
            "analysis_messages": 0,
            "notices_created": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
        }
        if not self.analyzer.is_configured():
            return stats, True, []

        settings = self.db.get_user_settings()
        budget = max(1, int(self.config.llm_max_messages_per_run))
        errors: list[dict[str, Any]] = []
        auto_add = bool(settings.get("auto_add_events"))
        try:
            threshold = float(settings.get("auto_add_min_confidence") or 0.8)
        except (TypeError, ValueError):
            threshold = 0.8
        groups = self.db.list_groups(enabled_only=True)

        for group in groups:
            group_id = int(group["id"])
            while budget > 0:
                pending = self.db.list_pending_messages(
                    group_id, min(int(self.config.llm_batch_max_messages), budget)
                )
                if not pending:
                    break
                batches = build_batches(
                    pending,
                    self.config.tz,
                    max_messages=int(self.config.llm_batch_max_messages),
                    max_chars=int(self.config.llm_batch_max_chars),
                )
                should_stop_group = False
                for batch in batches:
                    if budget <= 0 or should_stop_group:
                        break
                    try:
                        result = self.analyzer.analyze(
                            group_name=str(group.get("name") or group["conversation_id"]),
                            messages=batch,
                            preferences=settings,
                        )
                    except LLMError as exc:
                        message = str(exc)[:300]
                        errors.append({"group_id": group_id, "error": message})
                        logger.warning(
                            "analysis failed group_id=%s error_type=%s", group_id, type(exc).__name__
                        )
                        should_stop_group = True
                        break
                    except Exception as exc:  # defensive boundary
                        errors.append(
                            {
                                "group_id": group_id,
                                "error": f"分析时出现内部错误（{type(exc).__name__}）",
                            }
                        )
                        logger.exception("analysis crashed group_id=%s", group_id)
                        should_stop_group = True
                        break

                    raw_by_source = {
                        str(raw["source_message_id"]): raw for raw in batch
                    }
                    for draft in result.notices:
                        notice_id = self._store_notice(
                            group=group,
                            draft=draft,
                            raw_by_source=raw_by_source,
                            model=result.model or self.config.deepseek_model,
                        )
                        if notice_id is None:
                            continue
                        stats["notices_created"] += 1
                        if auto_add and self._auto_add_eligible(draft, threshold):
                            try:
                                _, created = self.calendar.create_event_from_notice(notice_id)
                                if created:
                                    details["auto_scheduled"] = int(details.get("auto_scheduled", 0)) + 1
                            except CalendarError as exc:
                                details["notes"].append(f"有一条高置信度事项未能自动加入日程：{exc}")
                    stats["analysis_messages"] += len(batch)
                    stats["prompt_tokens"] += int(result.usage.prompt_tokens)
                    stats["completion_tokens"] += int(result.usage.completion_tokens)
                    self.db.mark_messages_done([int(raw["id"]) for raw in batch])
                    budget -= len(batch)
                if should_stop_group:
                    break
        return stats, False, errors

    @staticmethod
    def _auto_add_eligible(draft: NoticeDraft, threshold: float) -> bool:
        return (
            bool(draft.event_start or draft.due_at)
            and float(draft.confidence) >= threshold
            and draft.category in {"event", "deadline", "announcement", "opportunity"}
        )

    def _store_notice(
        self,
        *,
        group: dict[str, Any],
        draft: NoticeDraft,
        raw_by_source: dict[str, dict[str, Any]],
        model: str,
    ) -> int | None:
        valid_sources = [
            raw_by_source[source_id]
            for source_id in draft.source_message_ids
            if source_id in raw_by_source
        ]
        if not valid_sources:
            return None
        due_at = normalize_ai_time(draft.due_at, self.config.tz, all_day=draft.all_day)
        event_start = normalize_ai_time(
            draft.event_start, self.config.tz, all_day=draft.all_day
        )
        event_end = normalize_ai_time(draft.event_end, self.config.tz, all_day=draft.all_day)
        if event_end and (
            not event_start or len(event_end) != len(event_start) or event_end <= event_start
        ):
            event_end = None
        if not due_at:
            due_at = None
        all_day = bool(draft.all_day)
        if event_start and len(event_start) == 10 or not event_start and due_at and len(due_at) == 10:
            all_day = True

        raw_ids = sorted({int(raw["id"]) for raw in valid_sources})
        title = _compact(draft.title, 300)
        summary = _compact(draft.summary, 4000)
        if not title or not summary:
            return None
        fingerprint_source = "|".join(
            [
                str(group["id"]),
                title.casefold(),
                draft.category,
                due_at or "",
                event_start or "",
                event_end or "",
                ",".join(str(item) for item in raw_ids),
            ]
        )
        fingerprint = hashlib.sha256(fingerprint_source.encode("utf-8")).hexdigest()
        now = utc_now_iso()
        notice = {
            "group_id": int(group["id"]),
            "category": draft.category,
            "importance": draft.importance,
            "title": title,
            "summary": summary,
            "importance_reason": _compact(draft.importance_reason, 1000),
            "action_required": _compact(draft.action_required, 2000),
            "due_at": due_at,
            "event_start": event_start,
            "event_end": event_end,
            "all_day": all_day,
            "location": _compact(draft.location, 500),
            "url": str(draft.url or "").strip()[:2000],
            "confidence": max(0.0, min(1.0, float(draft.confidence))),
            "source_raw_ids": raw_ids,
            "status": "new",
            "model": model,
            "fingerprint": fingerprint,
            "created_at": now,
            "updated_at": now,
        }
        return self.db.insert_notice(notice)


__all__ = ["SyncService", "__version__"]
