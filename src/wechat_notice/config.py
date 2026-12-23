"""Application configuration loaded from environment variables."""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv, set_key, unset_key

APP_NAME = "WeChat Notice Desk"
LOCAL_ENV_KEY = "DEEPSEEK_API_KEY"


def _env_int(name: str, default: int, *, minimum: int | None = None) -> int:
    raw = str(os.environ.get(name, "") or "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    return max(minimum, value) if minimum is not None else value


def _env_float(name: str, default: float, *, minimum: float | None = None) -> float:
    raw = str(os.environ.get(name, "") or "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        value = default
    return max(minimum, value) if minimum is not None else value


def _default_data_dir() -> Path:
    raw = str(os.environ.get("WECHAT_NOTICE_DATA_DIR", "") or "").strip()
    return (Path(raw).expanduser() if raw else Path.cwd() / "data").resolve()


@dataclass(slots=True)
class AppConfig:
    """Runtime configuration.

    Non-secret preferences live in the SQLite settings table. Secrets
    (currently only the DeepSeek API key) come from environment variables or
    ``data/local.env`` and are never returned to the browser.
    """

    data_dir: Path
    wcda_base_url: str = "http://127.0.0.1:10392"
    sync_interval_seconds: int = 300
    sync_overlap_seconds: int = 21600
    sync_max_pages: int = 10
    sync_page_size: int = 200
    backfill_days: int = 7
    timezone: str = "Asia/Shanghai"
    deepseek_api_key: str = field(default="", repr=False)
    deepseek_model: str = "deepseek-chat"
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_timeout_seconds: float = 120.0
    llm_max_messages_per_run: int = 240
    llm_batch_max_messages: int = 60
    llm_batch_max_chars: int = 12000
    app_host: str = "127.0.0.1"
    app_port: int = 8765
    wcda_timeout_seconds: float = 60.0
    wcda_refresh_timeout_seconds: float = 600.0

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def local_env_path(self) -> Path:
        return self.data_dir / "local.env"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.export_dir, self.log_dir):
            path.mkdir(parents=True, exist_ok=True)

    def save_deepseek_key(self, api_key: str) -> None:
        """Persist the DeepSeek key in data/local.env (git-ignored)."""

        key = str(api_key or "").strip()
        if not key:
            raise ValueError("API Key 不能为空")
        self.ensure_dirs()
        set_key(str(self.local_env_path), LOCAL_ENV_KEY, key, quote_mode="always")
        os.environ[LOCAL_ENV_KEY] = key
        self.deepseek_api_key = key

    def clear_deepseek_key(self) -> None:
        if self.local_env_path.exists():
            # A malformed local file must not prevent clearing the key.
            with contextlib.suppress(Exception):
                unset_key(str(self.local_env_path), LOCAL_ENV_KEY)
        os.environ.pop(LOCAL_ENV_KEY, None)
        self.deepseek_api_key = ""

    @classmethod
    def from_env(cls) -> AppConfig:
        # .env in the current project directory is optional; values already in
        # the real environment win. data/local.env is managed by the app and
        # overrides other sources for the key entered in its Settings page.
        load_dotenv(Path.cwd() / ".env", override=False)
        data_dir = _default_data_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        load_dotenv(data_dir / "local.env", override=True)
        api_key = str(os.environ.get("DEEPSEEK_API_KEY", "") or "").strip()
        if api_key.lower() in {"sk-your-key-here", "your-key-here", "replace-me", "changeme"}:
            # Common values people leave after copying .env.example.
            api_key = ""
        return cls(
            data_dir=data_dir,
            wcda_base_url=str(os.environ.get("WCDA_BASE_URL", "http://127.0.0.1:10392")).rstrip("/"),
            sync_interval_seconds=_env_int("SYNC_INTERVAL_SECONDS", 300, minimum=10),
            sync_overlap_seconds=_env_int("SYNC_OVERLAP_SECONDS", 21600, minimum=0),
            sync_max_pages=_env_int("SYNC_MAX_PAGES", 10, minimum=1),
            backfill_days=_env_int("SYNC_BACKFILL_DAYS", 7, minimum=1),
            timezone=str(os.environ.get("APP_TIMEZONE", "Asia/Shanghai") or "Asia/Shanghai"),
            deepseek_api_key=api_key,
            deepseek_model=str(os.environ.get("DEEPSEEK_MODEL", "deepseek-chat") or "deepseek-chat"),
            deepseek_base_url=str(
                os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
                or "https://api.deepseek.com"
            ).rstrip("/"),
            deepseek_timeout_seconds=_env_float("DEEPSEEK_TIMEOUT_SECONDS", 120.0, minimum=5.0),
            llm_max_messages_per_run=_env_int("LLM_MAX_MESSAGES_PER_RUN", 240, minimum=1),
            llm_batch_max_messages=_env_int("LLM_BATCH_MAX_MESSAGES", 60, minimum=1),
            llm_batch_max_chars=_env_int("LLM_BATCH_MAX_CHARS", 12000, minimum=500),
            app_host=str(os.environ.get("APP_HOST", "127.0.0.1") or "127.0.0.1"),
            app_port=_env_int("APP_PORT", 8765, minimum=1),
            wcda_timeout_seconds=_env_float("WCDA_TIMEOUT_SECONDS", 60.0, minimum=2.0),
            wcda_refresh_timeout_seconds=_env_float(
                "WCDA_REFRESH_TIMEOUT_SECONDS", 600.0, minimum=30.0
            ),
        )
