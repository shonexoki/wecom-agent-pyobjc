from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from urllib import error

from wecom_agent.config import Settings
from wecom_agent.llm_client import LLMClient
from wecom_agent.llm_requester import LLMRequester
from wecom_agent.logging_utils import get_logger
from wecom_agent.models import ChatMessage, ConversationMessageSource, ConversationTopicStatus, ConversationTopicSummary
from wecom_agent.prompt_loader import load_prompt_template
from wecom_agent.task_store import TaskStore


class ConversationSummaryService:
    """Maintains topic-oriented long-term memory for each conversation.

    第一版目标不是做复杂知识库，而是稳定完成三件事：
    1. 读取最近一段统一消息流
    2. 让 LLM 判断是否延续当前主题
    3. 生成/更新当前主题摘要并落库
    """

    def __init__(self, settings: Settings, task_store: TaskStore) -> None:
        self.settings = settings
        self.task_store = task_store
        self.logger = get_logger("conversation_summary_service")
        self.llm_requester = LLMRequester(LLMClient(settings, logger_name="conversation_summary_service"))
        base_dir = Path(__file__).resolve().parents[2]
        self.system_prompt = load_prompt_template(base_dir, "prompts/conversation_summary_system.txt")

    def refresh_summary_for_conversation(
        self,
        *,
        conversation_name: str,
        captured_at: str,
        recent_window_limit: int = 20,
    ) -> ConversationTopicSummary | None:
        if not self.llm_requester.is_configured():
            self.logger.debug("skip conversation summary refresh because llm is not configured")
            return self.task_store.get_active_topic_summary(conversation_name)

        recent_records = self.task_store.list_recent_conversation_messages(
            conversation_name,
            limit=max(10, recent_window_limit),
            sources=(
                ConversationMessageSource.INBOUND,
                ConversationMessageSource.AI_REPLY,
                ConversationMessageSource.MANUAL_SELF,
            ),
        )
        if not recent_records:
            return self.task_store.get_active_topic_summary(conversation_name)

        active_summary = self.task_store.get_active_topic_summary(conversation_name)
        payload = {
            "conversation_name": conversation_name,
            "captured_at": captured_at,
            "active_summary": asdict(active_summary) if active_summary is not None else None,
            "recent_messages": [
                {
                    "source": record.source.value,
                    "sender": record.sender,
                    "is_from_self": record.is_from_self,
                    "timestamp_hint": record.timestamp_hint,
                    "message_text": record.message_text,
                    "message_fingerprint": record.message_fingerprint,
                    "created_at": record.created_at,
                }
                for record in reversed(recent_records)
            ],
        }
        try:
            response = self.llm_requester.request_json_object(
                system_prompt=self.system_prompt,
                user_payload=payload,
                temperature=0.1,
            )
        except (error.URLError, error.HTTPError, TimeoutError, KeyError, ValueError):
            self.logger.exception("failed to refresh conversation summary via llm")
            return active_summary

        topic_title = str(response.get("topic_title", "") or "").strip() or (active_summary.topic_title if active_summary else "未命名主题")
        summary = str(response.get("summary", "") or "").strip() or (active_summary.summary if active_summary else "")
        status = self._parse_status(response.get("status"))
        continue_current_topic = bool(response.get("continue_current_topic", active_summary is not None))
        topic_id = active_summary.topic_id if (continue_current_topic and active_summary is not None) else None
        source_start = active_summary.source_message_start_fingerprint if (continue_current_topic and active_summary is not None) else recent_records[-1].message_fingerprint
        source_end = recent_records[0].message_fingerprint

        resolved_topic_id = self.task_store.upsert_topic_summary(
            conversation_name=conversation_name,
            topic_id=topic_id,
            topic_title=topic_title,
            summary=summary,
            key_points=self._normalize_text_list(response.get("key_points")),
            open_questions=self._normalize_text_list(response.get("open_questions")),
            participants=self._normalize_participants(recent_records, response.get("participants")),
            status=status,
            started_at=(active_summary.started_at if (continue_current_topic and active_summary is not None) else captured_at),
            last_active_at=captured_at,
            source_message_start_fingerprint=source_start,
            source_message_end_fingerprint=source_end,
        )
        summaries = self.task_store.list_recent_topic_summaries(conversation_name, limit=1)
        if summaries and summaries[0].topic_id == resolved_topic_id:
            self.logger.info(
                "conversation summary refreshed conversation=%s topic_id=%s topic_title=%s status=%s",
                conversation_name,
                resolved_topic_id,
                summaries[0].topic_title,
                summaries[0].status.value,
            )
            return summaries[0]
        return self.task_store.get_active_topic_summary(conversation_name)

    @staticmethod
    def _normalize_text_list(value: object) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        return []

    @staticmethod
    def _normalize_participants(records, payload_value: object) -> list[str]:
        participants = ConversationSummaryService._normalize_text_list(payload_value)
        if participants:
            return participants
        discovered: list[str] = []
        for record in records:
            sender = str(record.sender or "").strip()
            if sender and sender not in discovered:
                discovered.append(sender)
        return discovered

    @staticmethod
    def _parse_status(value: object) -> ConversationTopicStatus:
        normalized = str(value or "").strip().lower()
        try:
            return ConversationTopicStatus(normalized)
        except ValueError:
            return ConversationTopicStatus.ACTIVE
