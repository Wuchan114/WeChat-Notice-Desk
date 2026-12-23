"""Single-flight sync coordinator and the 5-minute periodic scheduler."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from .db import Database
from .sync_service import SyncService
from .timeutil import utc_now_iso

logger = logging.getLogger(__name__)


def _epoch_iso(epoch: float) -> str:
    return (
        datetime.fromtimestamp(epoch, tz=UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


class SyncCoordinator:
    """Runs at most one sync at a time on a background worker thread."""

    def __init__(self, service: SyncService, db: Database, *, interval_seconds: int) -> None:
        self.service = service
        self.db = db
        self.interval_seconds = int(interval_seconds)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wechat-notice-sync")
        self._lock = threading.Lock()
        self._running = False
        self._current_trigger: str | None = None
        self._current_started_at: str | None = None
        self._last_message = ""
        self._next_run_at: str | None = None
        self._closed = False

    def trigger(self, trigger: str = "manual") -> tuple[bool, str]:
        with self._lock:
            if self._closed:
                return False, "closed"
            if self._running:
                return False, "already_running"
            self._running = True
            self._current_trigger = trigger
            self._current_started_at = utc_now_iso()
        try:
            self._executor.submit(self._run, trigger)
        except RuntimeError:
            with self._lock:
                self._running = False
                self._current_trigger = None
                self._current_started_at = None
            return False, "closed"
        return True, "started"

    def _run(self, trigger: str) -> None:
        try:
            run = self.service.run_sync(trigger)
            with self._lock:
                self._last_message = ""
            logger.info("sync finished run_id=%s status=%s", run.get("id"), run.get("status"))
        except Exception as exc:  # pragma: no cover - the service already has a boundary
            logger.exception("sync coordinator worker failed")
            with self._lock:
                self._last_message = f"同步任务异常退出（{type(exc).__name__}）"
        finally:
            with self._lock:
                self._running = False
                self._current_trigger = None
                self._current_started_at = None

    def set_next_run_at(self, value: str | None) -> None:
        with self._lock:
            self._next_run_at = value

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            snapshot = {
                "running": self._running,
                "current_trigger": self._current_trigger,
                "current_started_at": self._current_started_at,
                "next_run_at": self._next_run_at,
                "interval_seconds": self.interval_seconds,
                "message": self._last_message,
            }
        try:
            snapshot["last_run"] = self.db.latest_sync_run()
        except Exception:
            snapshot["last_run"] = None
        return snapshot

    def shutdown(self, *, wait: bool = False) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=True)


class PeriodicScheduler:
    """Calls ``callback`` roughly every ``interval_seconds`` using a daemon thread."""

    def __init__(
        self,
        interval_seconds: int,
        callback: Callable[[], Any],
        *,
        coordinator: SyncCoordinator | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.interval_seconds = max(1, int(interval_seconds))
        self.callback = callback
        self.coordinator = coordinator
        self.clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._next_run_at: float | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        with self._lock:
            self._next_run_at = self.clock() + self.interval_seconds
            self._publish_next()
        self._thread = threading.Thread(
            target=self._loop, name="wechat-notice-scheduler", daemon=True
        )
        self._thread.start()

    def _publish_next(self) -> None:
        if self.coordinator and self._next_run_at is not None:
            self.coordinator.set_next_run_at(_epoch_iso(self._next_run_at))

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                next_at = self._next_run_at
            if next_at is None:
                return
            delay = max(0.0, next_at - self.clock())
            if self._stop.wait(delay):
                return
            try:
                self.callback()
            except Exception:
                logger.exception("periodic sync callback failed")
            with self._lock:
                if self._stop.is_set():
                    return
                self._next_run_at = self.clock() + self.interval_seconds
                self._publish_next()

    def stop(self, *, timeout: float = 2.0) -> None:
        self._stop.set()
        with self._lock:
            self._next_run_at = None
        if self.coordinator:
            self.coordinator.set_next_run_at(None)
        if self._thread:
            self._thread.join(timeout=timeout)

    @property
    def next_run_at(self) -> str | None:
        with self._lock:
            return _epoch_iso(self._next_run_at) if self._next_run_at is not None else None
