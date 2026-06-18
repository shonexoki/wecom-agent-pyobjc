from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from wecom_agent.models import UserAvailabilityStatus


def _read_bool(name: str, default: bool, env: dict[str, str]) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _read_int(name: str, default: int, env: dict[str, str]) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    return int(raw)


def _read_optional(name: str, env: dict[str, str]) -> str | None:
    raw = env.get(name)
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _read_json_dict(name: str, env: dict[str, str]) -> dict[str, str]:
    raw = _read_optional(name, env)
    if raw is None:
        return {}
    import json

    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"{name} must be a JSON object")
    result: dict[str, str] = {}
    for key, value in parsed.items():
        key_text = str(key).strip()
        value_text = str(value).strip()
        if key_text:
            result[key_text] = value_text
    return result


def _resolve_path(base_dir: Path, raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return (base_dir / path).resolve()


def _load_env_file(base_dir: Path) -> dict[str, str]:
    env_path = base_dir / ".env"
    if not env_path.exists():
        return {}
    result: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        result[key] = value
    return result


def _build_config_env(base_dir: Path) -> dict[str, str]:
    file_env = _load_env_file(base_dir)
    merged = dict(file_env)
    merged.update(os.environ)
    return merged


def _read_line_rules(path: Path) -> tuple[str, ...]:
    if not path.exists():
        return ()
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        lines.append(line)
    return tuple(lines)


@dataclass
class Settings:
    db_path: Path
    task_file_path: Path
    knowledge_dir: Path
    max_depth: int = 8
    max_messages: int = 30
    auto_send_whitelist_path: Path | None = None
    auto_send_blacklist_path: Path | None = None
    auto_send_whitelist: tuple[str, ...] = ()
    auto_send_blacklist: tuple[str, ...] = ()
    intent_backend: str = "llm"
    llm_client_mode: str = "http"
    llm_model: str = "gpt-4.1-mini"
    llm_mock_text_response: str | None = None
    llm_mock_json_response: str | None = None
    llm_mock_text_responses: str | None = None
    llm_mock_json_responses: str | None = None
    llm_base_url: str | None = None
    llm_endpoint_url: str | None = None
    llm_endpoint_path: str = "/chat/completions"
    llm_api_key: str | None = None
    llm_auth_header: str = "Authorization"
    llm_auth_scheme: str = "Bearer"
    llm_extra_headers: dict[str, str] | None = None
    llm_disable_response_format: bool = False
    llm_timeout_seconds: int = 20
    llm_task_context_limit: int = 20
    llm_reply_review_max_attempts: int = 3
    pii_redaction_enabled: bool = True
    pii_dictionary_file: Path | None = None
    self_name: str = "我"
    ai_reply_suffix: str = "【该消息由ai助手生成】"
    user_status: str = UserAvailabilityStatus.NORMAL.value
    user_status_reason: str = ""
    offline_contact_hint: str = "如果比较紧急，建议直接语音或电话联系我。"
    unavailable_contact_hint: str = "当前我暂时无法处理，如较紧急请直接通过其它方式联系。"
    guard_enabled: bool = True
    idle_threshold_seconds: int = 5
    idle_wait_timeout_seconds: int = 10
    activity_cancel_threshold_seconds: int = 1
    agent_action_suppress_ms: int = 800
    loop_idle_base_seconds: int = 5
    loop_idle_max_seconds: int = 89
    knowledge_enabled: bool = True
    knowledge_max_hits: int = 5
    knowledge_snippet_max_chars: int = 280

    @classmethod
    def from_env(cls, base_dir: Path) -> "Settings":
        env = _build_config_env(base_dir)
        db_path = Path(env.get("WECOM_AGENT_DB_PATH", "./data/wecom_agent.db"))
        if not db_path.is_absolute():
            db_path = (base_dir / db_path).resolve()
        task_file_path = _resolve_path(
            base_dir,
            env.get("WECOM_AGENT_TASK_FILE_PATH", "./data/tasks.txt"),
        )
        whitelist_path = _resolve_path(
            base_dir,
            env.get("WECOM_AGENT_AUTO_SEND_WHITELIST_FILE", "./config/auto_send_whitelist.txt"),
        )
        blacklist_path = _resolve_path(
            base_dir,
            env.get("WECOM_AGENT_AUTO_SEND_BLACKLIST_FILE", "./config/auto_send_blacklist.txt"),
        )

        return cls(
            db_path=db_path,
            task_file_path=task_file_path,
            knowledge_dir=_resolve_path(
                base_dir,
                env.get("WECOM_AGENT_KNOWLEDGE_DIR", "./data/knowledge"),
            ),
            max_depth=_read_int("WECOM_AGENT_MAX_DEPTH", 8, env),
            max_messages=_read_int("WECOM_AGENT_MAX_MESSAGES", 30, env),
            auto_send_whitelist_path=whitelist_path,
            auto_send_blacklist_path=blacklist_path,
            auto_send_whitelist=_read_line_rules(whitelist_path),
            auto_send_blacklist=_read_line_rules(blacklist_path),
            intent_backend=(_read_optional("WECOM_AGENT_INTENT_BACKEND", env) or "llm").strip().lower(),
            llm_client_mode=(_read_optional("WECOM_AGENT_LLM_CLIENT_MODE", env) or "http").strip().lower(),
            llm_model=_read_optional("WECOM_AGENT_LLM_MODEL", env) or "gpt-4.1-mini",
            llm_mock_text_response=_read_optional("WECOM_AGENT_LLM_MOCK_TEXT_RESPONSE", env),
            llm_mock_json_response=_read_optional("WECOM_AGENT_LLM_MOCK_JSON_RESPONSE", env),
            llm_mock_text_responses=_read_optional("WECOM_AGENT_LLM_MOCK_TEXT_RESPONSES", env),
            llm_mock_json_responses=_read_optional("WECOM_AGENT_LLM_MOCK_JSON_RESPONSES", env),
            llm_base_url=_read_optional("WECOM_AGENT_LLM_BASE_URL", env),
            llm_endpoint_url=_read_optional("WECOM_AGENT_LLM_ENDPOINT_URL", env),
            llm_endpoint_path=_read_optional("WECOM_AGENT_LLM_ENDPOINT_PATH", env) or "/chat/completions",
            llm_api_key=_read_optional("WECOM_AGENT_LLM_API_KEY", env) or _read_optional("OPENAI_API_KEY", env),
            llm_auth_header=_read_optional("WECOM_AGENT_LLM_AUTH_HEADER", env) or "Authorization",
            llm_auth_scheme=_read_optional("WECOM_AGENT_LLM_AUTH_SCHEME", env) or "Bearer",
            llm_extra_headers=_read_json_dict("WECOM_AGENT_LLM_EXTRA_HEADERS", env) or None,
            llm_disable_response_format=_read_bool("WECOM_AGENT_LLM_DISABLE_RESPONSE_FORMAT", False, env),
            llm_timeout_seconds=_read_int("WECOM_AGENT_LLM_TIMEOUT_SECONDS", 20, env),
            llm_task_context_limit=_read_int("WECOM_AGENT_LLM_TASK_CONTEXT_LIMIT", 20, env),
            llm_reply_review_max_attempts=_read_int("WECOM_AGENT_LLM_REPLY_REVIEW_MAX_ATTEMPTS", 3, env),
            pii_redaction_enabled=_read_bool("WECOM_AGENT_PII_REDACTION_ENABLED", True, env),
            pii_dictionary_file=_resolve_path(
                base_dir,
                env.get("WECOM_AGENT_PII_DICTIONARY_FILE", "./config/redaction_dictionary.txt"),
            ),
            self_name=env.get("WECOM_AGENT_SELF_NAME", "我").strip() or "我",
            ai_reply_suffix=_read_optional("WECOM_AGENT_AI_REPLY_SUFFIX", env) or "【该消息由ai助手生成】",
            user_status=(_read_optional("WECOM_AGENT_USER_STATUS", env) or UserAvailabilityStatus.NORMAL.value).strip().lower(),
            user_status_reason=_read_optional("WECOM_AGENT_USER_STATUS_REASON", env) or "",
            offline_contact_hint=_read_optional("WECOM_AGENT_OFFLINE_CONTACT_HINT", env) or "如果比较紧急，建议直接语音或电话联系我。",
            unavailable_contact_hint=_read_optional("WECOM_AGENT_UNAVAILABLE_CONTACT_HINT", env) or "当前我暂时无法处理，如较紧急请直接通过其它方式联系。",
            guard_enabled=_read_bool("WECOM_AGENT_GUARD_ENABLED", True, env),
            idle_threshold_seconds=_read_int("WECOM_AGENT_IDLE_THRESHOLD_SECONDS", 5, env),
            idle_wait_timeout_seconds=_read_int("WECOM_AGENT_IDLE_WAIT_TIMEOUT_SECONDS", 10, env),
            activity_cancel_threshold_seconds=_read_int("WECOM_AGENT_ACTIVITY_CANCEL_THRESHOLD_SECONDS", 1, env),
            agent_action_suppress_ms=_read_int("WECOM_AGENT_ACTION_SUPPRESS_MS", 800, env),
            loop_idle_base_seconds=_read_int("WECOM_AGENT_LOOP_IDLE_BASE_SECONDS", 5, env),
            loop_idle_max_seconds=_read_int("WECOM_AGENT_LOOP_IDLE_MAX_SECONDS", 89, env),
            knowledge_enabled=_read_bool("WECOM_AGENT_KNOWLEDGE_ENABLED", True, env),
            knowledge_max_hits=_read_int("WECOM_AGENT_KNOWLEDGE_MAX_HITS", 5, env),
            knowledge_snippet_max_chars=_read_int("WECOM_AGENT_KNOWLEDGE_SNIPPET_MAX_CHARS", 280, env),
        )
