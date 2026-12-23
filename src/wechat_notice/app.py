"""FastAPI application for the local WeChat notice assistant."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api_models import (
    APIKeyUpdate,
    EventCreate,
    EventUpdate,
    GroupCreate,
    GroupUpdate,
    NoticeStatusUpdate,
    SettingsUpdate,
)
from .calendar_service import CalendarError, CalendarService, date_range_filter
from .config import APP_NAME, AppConfig
from .db import Database
from .llm import DeepSeekAnalyzer, NoticeAnalyzer
from .scheduler import PeriodicScheduler, SyncCoordinator
from .source import SourceError, WeChatDataSource
from .sync_service import SyncService
from .timeutil import utc_now_iso

logger = logging.getLogger(__name__)
WEB_DIR = Path(__file__).resolve().parent / "web"


@dataclass
class AppRuntime:
    config: AppConfig
    db: Database
    source: Any
    analyzer: Any
    calendar: CalendarService
    sync: SyncService
    coordinator: SyncCoordinator
    scheduler: PeriodicScheduler


def _clean_group(group: dict[str, Any]) -> dict[str, Any]:
    result = dict(group)
    if result.get("enabled") is not None:
        result["enabled"] = bool(result["enabled"])
    if result.get("is_enterprise_group") is not None:
        result["is_enterprise_group"] = bool(result["is_enterprise_group"])
    return result


def _clean_event(event: dict[str, Any]) -> dict[str, Any]:
    result = dict(event)
    result["all_day"] = bool(result.get("all_day"))
    return result


def _settings_payload(runtime: AppRuntime) -> dict[str, Any]:
    settings = runtime.db.get_user_settings()
    settings.update(
        {
            "llm": {
                "configured": bool(runtime.analyzer.is_configured()),
                "model": runtime.config.deepseek_model,
                "base_url": runtime.config.deepseek_base_url,
            },
            "sync_interval_seconds": runtime.config.sync_interval_seconds,
            "source_base_url": runtime.config.wcda_base_url,
            "timezone": runtime.config.timezone,
        }
    )
    return settings


def create_app(
    config: AppConfig | None = None,
    *,
    source: Any | None = None,
    analyzer: NoticeAnalyzer | None = None,
    start_scheduler: bool = True,
    db: Database | None = None,
) -> FastAPI:
    config = config or AppConfig.from_env()
    config.ensure_dirs()
    database = db or Database(config.db_path)
    database.mark_interrupted_runs()
    database.set_setting_if_missing("backfill_days", str(config.backfill_days))

    data_source = source or WeChatDataSource(
        config.wcda_base_url,
        timeout=config.wcda_timeout_seconds,
        refresh_timeout=config.wcda_refresh_timeout_seconds,
        page_size=config.sync_page_size,
    )
    llm_analyzer: Any = analyzer or DeepSeekAnalyzer(
        api_key_provider=lambda: config.deepseek_api_key,
        model=config.deepseek_model,
        base_url=config.deepseek_base_url,
        timeout=config.deepseek_timeout_seconds,
        tz=config.tz,
    )
    calendar = CalendarService(database, config.tz)
    sync_service = SyncService(
        db=database,
        source=data_source,
        analyzer=llm_analyzer,
        calendar=calendar,
        config=config,
    )
    coordinator = SyncCoordinator(
        sync_service, database, interval_seconds=config.sync_interval_seconds
    )
    scheduler = PeriodicScheduler(
        config.sync_interval_seconds,
        lambda: coordinator.trigger("scheduled"),
        coordinator=coordinator,
    )
    runtime = AppRuntime(
        config=config,
        db=database,
        source=data_source,
        analyzer=llm_analyzer,
        calendar=calendar,
        sync=sync_service,
        coordinator=coordinator,
        scheduler=scheduler,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_scheduler:
            scheduler.start()
        try:
            yield
        finally:
            scheduler.stop()
            coordinator.shutdown(wait=False)
            for closeable in (data_source, llm_analyzer):
                close = getattr(closeable, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        logger.exception("failed to close runtime dependency")

    app = FastAPI(
        title=APP_NAME,
        version=__version__,
        description="Local-first WeChat group notice assistant",
        lifespan=lifespan,
    )
    app.state.runtime = runtime

    @app.exception_handler(SourceError)
    async def _source_error_handler(_request: Request, exc: SourceError) -> JSONResponse:
        logger.warning("source request failed error_type=%s", type(exc).__name__)
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(CalendarError)
    async def _calendar_error_handler(_request: Request, exc: CalendarError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    # ---------------------------------------------------------------- meta/status
    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "app": "wechat-notice-assistant",
            "version": __version__,
            "time": utc_now_iso(),
        }

    @app.get("/api/dashboard")
    def dashboard() -> dict[str, Any]:
        counts = database.get_counts()
        today = datetime.now(config.tz).date().isoformat()
        upcoming = [
            event
            for event in database.list_events()
            if str(event.get("end_at") or event.get("start_at") or "")[:10] >= today
        ]
        counts["events_upcoming"] = len(upcoming)
        status = coordinator.get_status()
        return {
            "app_name": APP_NAME,
            "version": __version__,
            "timezone": config.timezone,
            "counts": counts,
            "sync": status,
            "llm": {
                "configured": bool(llm_analyzer.is_configured()),
                "model": config.deepseek_model,
            },
            "source": {"base_url": config.wcda_base_url},
        }

    # --------------------------------------------------------------------- source
    @app.get("/api/source/status")
    def source_status() -> dict[str, Any]:
        try:
            health_payload = data_source.health()
            return {
                "available": True,
                "base_url": config.wcda_base_url,
                "health": health_payload,
            }
        except SourceError as exc:
            return {
                "available": False,
                "base_url": config.wcda_base_url,
                "error": str(exc),
            }

    @app.get("/api/source/accounts")
    def source_accounts() -> dict[str, Any]:
        accounts = data_source.list_accounts()
        items = [
            {"id": item.id, "label": item.label, "is_default": bool(item.is_default)}
            for item in accounts
        ]
        stored = str(database.get_user_settings().get("monitored_account") or "")
        ids = [item["id"] for item in items]
        selected = stored if stored in ids else ""
        if not selected and items:
            default_item = next((item for item in items if item["is_default"]), items[0])
            selected = default_item["id"]
        return {"accounts": items, "selected_account": selected}

    # --------------------------------------------------------------------- groups
    @app.get("/api/groups")
    def list_groups() -> dict[str, Any]:
        return {"items": [_clean_group(item) for item in database.list_groups()]}

    @app.get("/api/groups/available")
    def available_groups() -> dict[str, Any]:
        accounts = data_source.list_accounts()
        account_items = [
            {"id": item.id, "label": item.label, "is_default": bool(item.is_default)}
            for item in accounts
        ]
        stored = str(database.get_user_settings().get("monitored_account") or "")
        ids = [item["id"] for item in account_items]
        selected = stored if stored in ids else ""
        if not selected and account_items:
            default_item = next((item for item in account_items if item["is_default"]), account_items[0])
            selected = default_item["id"]
        if not selected:
            return {"accounts": [], "selected_account": "", "groups": []}
        remote = data_source.list_groups(selected)
        local = {
            (str(item["account_id"]), str(item["conversation_id"])): item
            for item in database.list_groups()
        }
        groups: list[dict[str, Any]] = []
        for order_index, item in enumerate(remote):
            local_item = local.get((selected, item.conversation_id))
            groups.append(
                {
                    "conversation_id": item.conversation_id,
                    "name": item.name,
                    "is_enterprise_group": bool(item.is_enterprise_group),
                    # This is the display label returned by WeChatDataAnalysis
                    # (for example "19:48", "昨天"); it is not used for sorting.
                    "last_message_time": str(item.last_message_time),
                    # Preserve WeChatDataAnalysis's session.db order, which
                    # matches the WeChat desktop chat list (pinned first, then
                    # most recent activity). The browser can optionally sort
                    # by name instead.
                    "wechat_order": order_index,
                    "is_top": bool(item.is_top),
                    "enabled": bool(local_item and local_item["enabled"]),
                    "tracked": bool(local_item),
                    "group_id": int(local_item["id"]) if local_item else None,
                    "last_synced_at": local_item.get("last_synced_at") if local_item else None,
                    "last_sync_status": local_item.get("last_sync_status") if local_item else None,
                    "message_count": int(local_item.get("message_count") or 0) if local_item else 0,
                    "pending_count": int(local_item.get("pending_count") or 0) if local_item else 0,
                    "notice_count": int(local_item.get("notice_count") or 0) if local_item else 0,
                }
            )
        return {
            "accounts": account_items,
            "selected_account": selected,
            "groups": groups,
        }

    @app.post("/api/groups")
    def create_group(payload: GroupCreate) -> dict[str, Any]:
        if not payload.enabled:
            raise HTTPException(status_code=400, detail="新建监控群时必须启用")
        group_id = database.upsert_group(
            account_id=payload.account_id,
            conversation_id=payload.conversation_id,
            name=payload.name,
            is_enterprise_group=payload.is_enterprise_group,
            enabled=True,
        )
        group = database.get_group(group_id)
        if not group:
            raise HTTPException(status_code=500, detail="保存群组失败")
        return {"item": _clean_group(group)}

    @app.patch("/api/groups/{group_id}")
    def update_group(group_id: int, payload: GroupUpdate) -> dict[str, Any]:
        if not database.set_group_enabled(group_id, payload.enabled):
            raise HTTPException(status_code=404, detail="群组不存在")
        group = database.get_group(group_id)
        if not group:
            raise HTTPException(status_code=404, detail="群组不存在")
        return {"item": _clean_group(group)}

    # ----------------------------------------------------------------------- sync
    @app.post("/api/sync", status_code=202)
    def start_sync() -> dict[str, Any]:
        if not database.list_groups(enabled_only=True):
            raise HTTPException(
                status_code=400, detail="还没有启用任何群。请先在「群组」页选择要读取的群。"
            )
        started, reason = coordinator.trigger("manual")
        if not started:
            if reason == "already_running":
                raise HTTPException(status_code=409, detail="已经有一次同步正在进行，请稍候。")
            raise HTTPException(status_code=503, detail="同步服务暂不可用。")
        return {"started": True, "status": coordinator.get_status()}

    @app.get("/api/sync/status")
    def sync_status() -> dict[str, Any]:
        return coordinator.get_status()

    @app.get("/api/sync/runs")
    def sync_runs(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
        return {"items": database.list_sync_runs(limit=limit)}

    # -------------------------------------------------------------------- notices
    @app.get("/api/notices")
    def list_notices(
        category: str | None = None,
        importance: str | None = None,
        status: str | None = None,
        group_id: int | None = None,
        q: str | None = None,
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict[str, Any]:
        items = database.list_notices(
            category=category or None,
            importance=importance or None,
            status=status or None,
            group_id=group_id,
            query=q,
            limit=limit,
        )
        return {"items": items}

    @app.get("/api/notices/{notice_id}")
    def get_notice(notice_id: int) -> dict[str, Any]:
        notice = database.get_notice(notice_id)
        if not notice:
            raise HTTPException(status_code=404, detail="通知不存在")
        sources = database.get_raw_messages(notice.get("source_raw_ids") or [])
        notice["sources"] = [
            {
                "id": item["id"],
                "source_message_id": item["source_message_id"],
                "sent_at": item["sent_at"],
                "sender_name": item["sender_name"],
                "kind": item["kind"],
                "text": item["text"],
                "title": item["title"],
                "url": item["url"],
                "quote_text": item["quote_text"],
                "voice_transcript": item["voice_transcript"],
            }
            for item in sources
        ]
        return notice

    @app.patch("/api/notices/{notice_id}")
    def update_notice(notice_id: int, payload: NoticeStatusUpdate) -> dict[str, Any]:
        notice = database.update_notice_status(notice_id, payload.status)
        if not notice:
            raise HTTPException(status_code=404, detail="通知不存在")
        return notice

    @app.post("/api/notices/{notice_id}/schedule")
    def schedule_notice(notice_id: int) -> dict[str, Any]:
        try:
            event, created = calendar.create_event_from_notice(notice_id)
        except CalendarError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"event": _clean_event(event), "created": created}

    # --------------------------------------------------------------------- events
    @app.get("/api/events")
    def list_events(start: str | None = None, end: str | None = None) -> dict[str, Any]:
        items = date_range_filter(database.list_events(), start=start, end=end)
        return {"items": [_clean_event(item) for item in items], "timezone": config.timezone}

    @app.post("/api/events", status_code=201)
    def create_event(payload: EventCreate) -> dict[str, Any]:
        settings = database.get_user_settings()
        reminders = payload.reminder_minutes
        if reminders is None:
            reminders = [int(settings.get("default_reminder_minutes") or 60)]
        event = calendar.create_event(
            title=payload.title,
            start_at=payload.start_at,
            end_at=payload.end_at,
            all_day=payload.all_day,
            description=payload.description,
            location=payload.location,
            url=payload.url,
            reminder_minutes=reminders,
            source="manual",
        )
        return {"item": _clean_event(event)}

    @app.patch("/api/events/{event_id}")
    def update_event(event_id: int, payload: EventUpdate) -> dict[str, Any]:
        changes = payload.model_dump(exclude_unset=True)
        updated = calendar.update_event(event_id, changes)
        if not updated:
            raise HTTPException(status_code=404, detail="日程不存在")
        return {"item": _clean_event(updated)}

    @app.delete("/api/events/{event_id}")
    def delete_event(event_id: int) -> dict[str, Any]:
        if not calendar.delete_event(event_id):
            raise HTTPException(status_code=404, detail="日程不存在")
        return {"deleted": True}

    @app.get("/api/calendar/ics")
    def export_calendar() -> Response:
        content = calendar.export_ics()
        return Response(
            content=content,
            media_type="text/calendar; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="wechat-notice-schedule.ics"'
            },
        )

    # ------------------------------------------------------------------- settings
    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return _settings_payload(runtime)

    @app.patch("/api/settings")
    def update_settings(payload: SettingsUpdate) -> dict[str, Any]:
        fields = payload.model_dump(exclude_unset=True)
        fields = {key: value for key, value in fields.items() if value is not None}
        database.update_user_settings(fields)
        return _settings_payload(runtime)

    @app.put("/api/llm/key")
    def set_llm_key(payload: APIKeyUpdate) -> dict[str, Any]:
        if not hasattr(config, "save_deepseek_key"):
            raise HTTPException(status_code=400, detail="当前运行模式不支持保存 API Key")
        config.save_deepseek_key(payload.api_key)
        return {"configured": bool(llm_analyzer.is_configured())}

    @app.delete("/api/llm/key")
    def clear_llm_key() -> dict[str, Any]:
        config.clear_deepseek_key()
        return {"configured": bool(llm_analyzer.is_configured())}

    # --------------------------------------------------------------------- no API
    @app.get("/api/{path:path}", include_in_schema=False)
    def api_not_found(path: str) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "接口不存在"})

    # ----------------------------------------------------------------------- web
    if WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(WEB_DIR / "index.html")

    return app
