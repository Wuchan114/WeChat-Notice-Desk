from __future__ import annotations

import threading
import time

from wechat_notice.db import Database
from wechat_notice.scheduler import PeriodicScheduler, SyncCoordinator
from wechat_notice.timeutil import utc_now_iso


class _BlockingSyncService:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls: list[str] = []

    def run_sync(self, trigger: str) -> dict:
        self.calls.append(trigger)
        self.started.set()
        self.release.wait(3)
        return {"id": 1, "status": "success", "trigger": trigger, "finished_at": utc_now_iso()}


def test_coordinator_allows_only_one_sync_at_a_time(tmp_path):
    db = Database(tmp_path / "app.db")
    service = _BlockingSyncService()
    coordinator = SyncCoordinator(service, db, interval_seconds=300)

    assert coordinator.trigger("manual") == (True, "started")
    assert service.started.wait(1.0)
    assert coordinator.trigger("manual") == (False, "already_running")
    status = coordinator.get_status()
    assert status["running"] is True
    assert status["current_trigger"] == "manual"
    assert status["interval_seconds"] == 300
    assert status["current_started_at"] is not None

    service.release.set()
    deadline = time.time() + 2.0
    while time.time() < deadline and coordinator.get_status()["running"]:
        time.sleep(0.01)
    assert coordinator.get_status()["running"] is False
    assert service.calls == ["manual"]
    assert coordinator.trigger("scheduled") == (True, "started")
    assert service.started.wait(1.0)
    service.release.set()
    coordinator.shutdown(wait=True)


def test_coordinator_sets_next_run_when_scheduler_publishes():
    coordinator_stub = type("CoordinatorStub", (), {"value": None})()

    class FakeCoordinator:
        def __init__(self):
            self.values = []

        def set_next_run_at(self, value):
            self.values.append(value)

    fake_coordinator = FakeCoordinator()
    called = threading.Event()

    def callback():
        called.set()

    scheduler = PeriodicScheduler(1, callback, coordinator=fake_coordinator)
    assert scheduler.interval_seconds == 1
    scheduler.start()
    try:
        assert scheduler.next_run_at is not None
        assert called.wait(2.2)
        assert fake_coordinator.values[0] is not None
    finally:
        scheduler.stop()
    assert scheduler.next_run_at is None
    assert coordinator_stub.value is None


def test_default_period_is_five_minutes(tmp_path):
    from tests.conftest import make_config

    config = make_config(tmp_path)
    assert config.sync_interval_seconds == 300

