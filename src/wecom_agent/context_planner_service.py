from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from urllib import error

from wecom_agent.config import Settings
from wecom_agent.llm_client import LLMClient
from wecom_agent.llm_requester import LLMRequester
from wecom_agent.logging_utils import get_logger
from wecom_agent.models import ConversationContext, ToolRequestPlan
from wecom_agent.prompt_loader import load_prompt_template


class ContextPlannerService:
    """Plans whether the Agent needs more context tools before reply generation.

    这一层的目标是先用较小的基础上下文做一次判断：
    - 当前信息是否足够回复
    - 如果不够，最值得补哪些读取型 tool

    它不直接生成回复，也不执行任何副作用，只负责缩减不必要的上下文注入。
    """

    SUPPORTED_TOOLS = {
        "conversation_history_lookup",
        "conversation_summary_lookup",
        "task_lookup",
        "unread_message_lookup",
        "knowledge_lookup",
    }

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.logger = get_logger("context_planner_service")
        self.llm_requester = LLMRequester(LLMClient(settings, logger_name="context_planner_service"))
        base_dir = Path(__file__).resolve().parents[2]
        self.system_prompt = load_prompt_template(base_dir, "prompts/context_planner_system.txt")

    def plan(self, context: ConversationContext) -> ToolRequestPlan:
        if not self.llm_requester.is_configured():
            self.logger.warning("context planner requires llm, but llm is not configured")
            return ToolRequestPlan()
        try:
            payload = self.llm_requester.request_json_object(
                system_prompt=self.system_prompt,
                user_payload={
                    "conversation_name": context.conversation_name,
                    "message_text": context.latest_text,
                    "conversation_context": {
                        "conversation_name": context.conversation_name,
                        "captured_at": context.captured_at.isoformat(),
                        "new_messages": [asdict(message) for message in context.new_messages],
                        "recent_messages": [asdict(message) for message in context.recent_messages],
                        "recent_inbound_messages": [asdict(message) for message in context.recent_inbound_messages],
                        "recent_self_messages": [asdict(message) for message in context.recent_self_messages],
                        "recent_ai_messages": [asdict(message) for message in context.recent_ai_messages],
                        "recent_manual_self_messages": [asdict(message) for message in context.recent_manual_self_messages],
                        "conversation_summary": context.conversation_summary,
                        "active_topic_summary": asdict(context.active_topic_summary) if context.active_topic_summary is not None else None,
                        "latest_cursor": asdict(context.latest_cursor) if context.latest_cursor is not None else None,
                        "policy": asdict(context.policy),
                    },
                },
                temperature=0.0,
            )
            requested_tools = self._normalize_requested_tools(payload.get("requested_tools"))
            result = ToolRequestPlan(
                need_more_context=bool(payload.get("need_more_context", False)),
                requested_tools=requested_tools,
                reason=str(payload.get("reason", "") or "").strip(),
            )
            self.logger.info(
                "context planner decided conversation=%s need_more_context=%s requested_tools=%s",
                context.conversation_name,
                result.need_more_context,
                result.requested_tools,
            )
            return result
        except (error.URLError, error.HTTPError, TimeoutError, KeyError, ValueError):
            self.logger.exception("context planner failed")
            return ToolRequestPlan()

    def _normalize_requested_tools(self, value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        normalized: list[str] = []
        for item in value:
            tool_name = str(item or "").strip()
            if not tool_name or tool_name not in self.SUPPORTED_TOOLS:
                continue
            if tool_name not in normalized:
                normalized.append(tool_name)
        return normalized
