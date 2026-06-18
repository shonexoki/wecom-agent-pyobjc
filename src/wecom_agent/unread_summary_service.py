from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from urllib import error

from wecom_agent.config import Settings
from wecom_agent.llm_client import LLMClient
from wecom_agent.llm_requester import LLMRequester
from wecom_agent.logging_utils import get_logger
from wecom_agent.models import UnreadMessageView
from wecom_agent.prompt_loader import load_prompt_template
from wecom_agent.task_store import TaskStore


@dataclass
class UnreadSummaryResult:
    conversation_name: str | None
    message_count: int
    summary: str
    key_points: list[str]
    suggested_followups: list[str]


class UnreadSummaryService:
    def __init__(self, settings: Settings, task_store: TaskStore) -> None:
        self.settings = settings
        self.task_store = task_store
        self.logger = get_logger("unread_summary_service")
        self.llm_requester = LLMRequester(LLMClient(settings, logger_name="unread_summary_service"))
        base_dir = Path(__file__).resolve().parents[2]
        self.system_prompt = load_prompt_template(base_dir, "prompts/unread_summary_system.txt")

    def summarize_unread_messages(
        self,
        *,
        conversation_name: str | None = None,
        limit: int = 50,
        only_unprocessed: bool = True,
        captured_since: str | None = None,
    ) -> UnreadSummaryResult:
        records = self.task_store.list_unread_message_views(
            conversation_name=conversation_name,
            limit=limit,
            only_unprocessed=only_unprocessed,
            captured_since=captured_since,
        )
        if not records:
            return UnreadSummaryResult(
                conversation_name=conversation_name,
                message_count=0,
                summary="没有可供总结的未读消息。",
                key_points=[],
                suggested_followups=[],
            )
        if not self.llm_requester.is_configured():
            raise ValueError("LLM client is not configured")

        payload = {
            "conversation_name": conversation_name,
            "message_count": len(records),
            "messages": [self._to_payload(item) for item in records],
        }
        try:
            response = self.llm_requester.request_json_object(
                system_prompt=self.system_prompt,
                user_payload=payload,
                temperature=0.1,
            )
        except (error.URLError, error.HTTPError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
            self.logger.exception("failed to summarize unread messages via llm")
            raise

        summary = str(response.get("summary", "") or "").strip() or "未返回摘要"
        key_points = self._normalize_list(response.get("key_points"))
        suggested_followups = self._normalize_list(response.get("suggested_followups"))
        return UnreadSummaryResult(
            conversation_name=conversation_name,
            message_count=len(records),
            summary=summary,
            key_points=key_points,
            suggested_followups=suggested_followups,
        )

    @staticmethod
    def _to_payload(item: UnreadMessageView) -> dict[str, object]:
        return {
            "conversation_name": item.conversation_name,
            "sender": item.sender,
            "timestamp_hint": item.timestamp_hint,
            "message_text": item.message_text,
            "captured_at": item.captured_at,
            "processed": item.processed,
        }

    @staticmethod
    def _normalize_list(value: object) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        return []
