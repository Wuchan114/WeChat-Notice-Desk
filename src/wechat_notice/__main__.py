"""Entry point: ``wechat-notice`` or ``python -m wechat_notice``."""

from __future__ import annotations

import argparse
import logging
from logging.handlers import RotatingFileHandler

import uvicorn

from .config import APP_NAME, AppConfig


def _configure_logging(config: AppConfig) -> None:
    config.ensure_dirs()
    root = logging.getLogger()
    if root.handlers:
        return
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    file_handler = RotatingFileHandler(
        config.log_dir / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.addHandler(file_handler)
    root.addHandler(stream_handler)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} — 本地微信群通知整理助手")
    parser.add_argument("--host", default=None, help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=None, help="端口（默认 8765）")
    args = parser.parse_args(argv)

    config = AppConfig.from_env()
    _configure_logging(config)
    # httpx logs full request URLs (which include account/conversation ids) at
    # INFO. Keep those out of routine logs; errors are still surfaced by our
    # own exception handlers without chat content.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    from .app import create_app

    app = create_app(config)
    host = args.host or config.app_host
    port = args.port or config.app_port
    print(f"\n{APP_NAME} 已启动：http://{host}:{port}\n")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
