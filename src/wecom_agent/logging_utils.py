from __future__ import annotations

import logging
import os
import warnings
from pathlib import Path

try:
    from urllib3.exceptions import NotOpenSSLWarning
except Exception:  # pragma: no cover
    NotOpenSSLWarning = Warning

try:
    from langchain_core._api.deprecation import LangChainPendingDeprecationWarning
except Exception:  # pragma: no cover
    LangChainPendingDeprecationWarning = Warning


def configure_logging() -> None:
    _configure_warning_filters()
    level_name = os.getenv("WECOM_AGENT_LOG_LEVEL", "INFO").strip().upper() or "INFO"
    level = getattr(logging, level_name, logging.INFO)
    root_logger = logging.getLogger("wecom_agent")
    if root_logger.handlers:
        root_logger.setLevel(level)
        return
    log_path = _resolve_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s %(levelname)s %(name)s %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    root_logger.addHandler(handler)
    root_logger.setLevel(level)
    root_logger.propagate = False


def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(f"wecom_agent.{name}")


def _resolve_log_path() -> Path:
    configured = os.getenv("WECOM_AGENT_LOG_FILE", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    base_dir = Path(__file__).resolve().parents[2]
    return (base_dir / "tmp" / "logs" / "wecom_agent.log").resolve()


def _configure_warning_filters() -> None:
    warnings.filterwarnings("ignore", category=NotOpenSSLWarning)
    warnings.filterwarnings(
        "ignore",
        message="The default value of `allowed_objects` will change in a future version.*",
        category=LangChainPendingDeprecationWarning,
    )
