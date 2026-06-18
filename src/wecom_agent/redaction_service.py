from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wecom_agent.config import Settings
from wecom_agent.logging_utils import get_logger


@dataclass
class RedactionReplacement:
    category: str
    placeholder: str
    original: str


@dataclass
class RedactionResult:
    value: Any
    replacements: list[RedactionReplacement] = field(default_factory=list)

    @property
    def replacement_count(self) -> int:
        return len(self.replacements)

    def counts_by_category(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.replacements:
            counts[item.category] = counts.get(item.category, 0) + 1
        return counts

    def mapping_rows(self) -> list[dict[str, str]]:
        return [
            {
                "category": item.category,
                "placeholder": item.placeholder,
                "original": item.original,
            }
            for item in self.replacements
        ]


class RedactionService:
    """Sanitize outbound LLM payloads while keeping local logs raw."""

    _RULE_SPECS: tuple[tuple[str, str], ...] = (
        ("PHONE", r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)"),
        ("EMAIL", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        ("IP", r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
        ("URL", r"https?://[^\s]+"),
        ("PATH", r"(?:[A-Za-z]:\\|/)[^\s]{2,}"),
        ("FILE", r"\b[^\s/\\]+\.(?:zip|rar|7z|tar|gz|log|txt|csv|xlsx|xls|doc|docx|pdf|png|jpg|jpeg|mp3|mp4)\b"),
        ("ID", r"\b[A-Za-z0-9_-]{16,}\b"),
    )

    def __init__(self, settings: Settings, logger_name: str = "redaction_service") -> None:
        self.settings = settings
        self.logger = get_logger(logger_name)
        self._dictionary_rules = self._load_dictionary_rules(settings.pii_dictionary_file)
        self._compiled_rules: list[tuple[str, re.Pattern[str]]] = [
            (name, re.compile(pattern, re.IGNORECASE))
            for name, pattern in self._RULE_SPECS
        ]

    def is_enabled(self) -> bool:
        return bool(self.settings.pii_redaction_enabled)

    def sanitize_text(self, text: str) -> RedactionResult:
        if not self.is_enabled() or not text:
            return RedactionResult(value=text)
        session = _RedactionSession(dictionary_rules=self._dictionary_rules, compiled_rules=self._compiled_rules)
        sanitized = session.sanitize_text(text)
        return RedactionResult(value=sanitized, replacements=session.replacements)

    def sanitize_payload(self, payload: Any) -> RedactionResult:
        if not self.is_enabled():
            return RedactionResult(value=payload)
        session = _RedactionSession(dictionary_rules=self._dictionary_rules, compiled_rules=self._compiled_rules)
        sanitized = session.sanitize_value(payload)
        return RedactionResult(value=sanitized, replacements=session.replacements)

    def _load_dictionary_rules(self, path: Path | None) -> list[tuple[str, re.Pattern[str]]]:
        if path is None or not path.exists():
            return []
        rules: list[tuple[str, re.Pattern[str]]] = []
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if ":" in line:
                category_raw, term_raw = line.split(":", 1)
                category = category_raw.strip().upper() or "BIZ"
                term = term_raw.strip()
            else:
                category = "BIZ"
                term = line
            if not term:
                continue
            rules.append((category, re.compile(re.escape(term), re.IGNORECASE)))
        self.logger.info("loaded redaction dictionary rules count=%s path=%s", len(rules), path)
        return rules


class _RedactionSession:
    def __init__(
        self,
        *,
        dictionary_rules: list[tuple[str, re.Pattern[str]]],
        compiled_rules: list[tuple[str, re.Pattern[str]]],
    ) -> None:
        self.dictionary_rules = dictionary_rules
        self.compiled_rules = compiled_rules
        self.replacements: list[RedactionReplacement] = []
        self._aliases: dict[tuple[str, str], str] = {}
        self._category_indexes: dict[str, int] = {}

    def sanitize_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.sanitize_text(value)
        if isinstance(value, list):
            return [self.sanitize_value(item) for item in value]
        if isinstance(value, tuple):
            return [self.sanitize_value(item) for item in value]
        if isinstance(value, dict):
            return {key: self.sanitize_value(item) for key, item in value.items()}
        return value

    def sanitize_text(self, text: str) -> str:
        sanitized = text
        for category, pattern in self.dictionary_rules:
            sanitized = pattern.sub(lambda match: self._replace(category, match.group(0)), sanitized)
        for category, pattern in self.compiled_rules:
            sanitized = pattern.sub(lambda match: self._replace(category, match.group(0)), sanitized)
        return sanitized

    def _replace(self, category: str, original: str) -> str:
        normalized = original.strip()
        if not normalized:
            return original
        key = (category, normalized.lower())
        placeholder = self._aliases.get(key)
        if placeholder is None:
            next_index = self._category_indexes.get(category, 0) + 1
            self._category_indexes[category] = next_index
            placeholder = f"[{category}_{next_index}]"
            self._aliases[key] = placeholder
            self.replacements.append(
                RedactionReplacement(
                    category=category,
                    placeholder=placeholder,
                    original=normalized,
                )
            )
        return placeholder
