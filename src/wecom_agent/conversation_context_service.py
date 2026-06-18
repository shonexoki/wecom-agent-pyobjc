from __future__ import annotations

from wecom_agent.agent_tools import AgentToolRegistry
from wecom_agent.config import Settings
from wecom_agent.knowledge_base_service import KnowledgeBaseService
from wecom_agent.logging_utils import get_logger
from wecom_agent.models import ChatMessage, ConversationContext, ConversationMessageSource, ConversationPolicy, ConversationSnapshot
from wecom_agent.task_store import TaskStore
from wecom_agent.user_availability_service import UserAvailabilityService


class ConversationContextService:
    """Builds the structured context consumed by the Agent loop.

    这里建议把它理解成“上下文装配层”，职责不是做业务决策，而是把不同来源的数据
    组织成 LLM 容易理解的输入结构。后续如果接别的社交平台，只要还能产出
    ConversationSnapshot，这一层就可以复用。
    """

    def __init__(self, settings: Settings, task_store: TaskStore) -> None:
        self.settings = settings
        self.task_store = task_store
        self.tool_registry = AgentToolRegistry(task_store, KnowledgeBaseService(settings))
        self.user_availability_service = UserAvailabilityService(settings)
        self.logger = get_logger("conversation_context_service")

    def build_context(
        self,
        *,
        snapshot: ConversationSnapshot,
        new_messages: list[ChatMessage],
        matched_whitelist_rule: str | None,
        matched_blacklist_rule: str | None = None,
        ai_reply_suffix: str = "",
        selected_tool_results: dict[str, object] | None = None,
        include_default_tool_results: bool = False,
    ) -> ConversationContext:
        # 这里先保留一个“短上下文窗口”。
        # 目标不是把整段聊天全塞给 LLM，而是优先提供：
        # 1. 本轮新增消息
        # 2. 最近若干条上下文
        # 3. 相关任务
        # 4. 历史游标
        recent_messages = self._build_recent_message_window(snapshot=snapshot, limit=12)
        recent_inbound_messages = [message for message in recent_messages if (not message.is_from_self) and message.text.strip()]
        recent_self_messages = [message for message in recent_messages if message.is_from_self and message.text.strip()]
        recent_ai_messages = self._select_recent_ai_messages(recent_self_messages, ai_reply_suffix=ai_reply_suffix)
        recent_manual_self_messages = self._select_recent_manual_self_messages(recent_self_messages, ai_reply_suffix=ai_reply_suffix)
        active_topic_summary = self.task_store.get_active_topic_summary(snapshot.conversation_name)
        related_topic_summaries = []
        if selected_tool_results and "conversation_summary_lookup" in selected_tool_results:
            related_topic_summaries = self.task_store.list_recent_topic_summaries(snapshot.conversation_name, limit=3)
        tool_results = dict(selected_tool_results or {})
        if include_default_tool_results and not tool_results:
            tool_results = self.tool_registry.collect(snapshot=snapshot, new_messages=new_messages)
        related_tasks = []
        if "task_lookup" in tool_results:
            related_tasks = self.task_store.list_tasks()[: self.settings.llm_task_context_limit]
        cursor = self.task_store.get_conversation_cursor(snapshot.conversation_name)
        policy = ConversationPolicy(
            matched_whitelist_rule=matched_whitelist_rule,
            matched_blacklist_rule=matched_blacklist_rule,
            auto_send_allowed=matched_whitelist_rule is not None and matched_blacklist_rule is None,
            ai_reply_suffix=ai_reply_suffix,
        )
        user_availability = self.user_availability_service.build_policy()
        context = ConversationContext(
            conversation_name=snapshot.conversation_name,
            captured_at=snapshot.captured_at,
            new_messages=list(new_messages),
            recent_messages=recent_messages,
            recent_inbound_messages=recent_inbound_messages,
            recent_self_messages=recent_self_messages,
            recent_ai_messages=recent_ai_messages,
            recent_manual_self_messages=recent_manual_self_messages,
            active_topic_summary=active_topic_summary,
            related_topic_summaries=related_topic_summaries,
            tool_results=tool_results,
            related_tasks=related_tasks,
            conversation_summary=(
                active_topic_summary.summary
                if active_topic_summary is not None and active_topic_summary.summary.strip()
                else self._build_summary_placeholder(
                    snapshot=snapshot,
                    recent_messages=recent_messages,
                    recent_inbound_messages=recent_inbound_messages,
                    recent_ai_messages=recent_ai_messages,
                    recent_manual_self_messages=recent_manual_self_messages,
                )
            ),
            latest_cursor=cursor,
            policy=policy,
            user_availability=user_availability,
        )
        self.logger.debug(
            "built conversation context conversation=%s status=%s allow_task_linkage=%s handoff_when_uncertain=%s new_messages=%d recent_messages=%d recent_self_messages=%d recent_ai_messages=%d recent_manual_self_messages=%d related_topics=%d related_tasks=%d tools=%s",
            context.conversation_name,
            context.user_availability.status.value,
            context.user_availability.allow_task_linkage,
            context.user_availability.prefer_realtime_handoff_when_uncertain,
            len(context.new_messages),
            len(context.recent_messages),
            len(context.recent_self_messages),
            len(context.recent_ai_messages),
            len(context.recent_manual_self_messages),
            len(context.related_topic_summaries),
            len(context.related_tasks),
            sorted(context.tool_results.keys()),
        )
        return context

    def collect_selected_tool_results(
        self,
        *,
        snapshot: ConversationSnapshot,
        new_messages: list[ChatMessage],
        requested_tools: list[str],
    ) -> dict[str, object]:
        """Resolve only the tool results explicitly requested by the planner.

        这里故意不把 orchestrator 暴露到底层 registry 细节，
        保持“上下文装配层”仍然是 tools 与 orchestration 之间的唯一入口。
        """

        return self.tool_registry.collect_selected(
            snapshot=snapshot,
            new_messages=new_messages,
            requested_tools=requested_tools,
        )

    @staticmethod
    def _select_recent_messages(messages: list[ChatMessage], limit: int) -> list[ChatMessage]:
        filtered = [message for message in messages if message.text.strip()]
        if limit <= 0:
            return filtered
        return filtered[-limit:]

    def _build_recent_message_window(self, *, snapshot: ConversationSnapshot, limit: int) -> list[ChatMessage]:
        """Prefer persisted conversation stream, fallback to current UI snapshot.

        这样设计的原因是：
        1. UI 当前窗口只能看到“此刻屏幕上抽到的内容”
        2. 统一消息流才能稳定拿到历史 AI 回复 / 人工回复
        3. 如果数据库里还没积累够，再回退到 snapshot，保证兼容现有行为
        """

        recent_records = self.task_store.list_recent_conversation_messages(
            snapshot.conversation_name,
            limit=max(limit * 2, 20),
            sources=(
                ConversationMessageSource.INBOUND,
                ConversationMessageSource.AI_REPLY,
                ConversationMessageSource.MANUAL_SELF,
            ),
        )
        persisted_messages = [
            ChatMessage(
                sender=record.sender,
                text=record.message_text,
                is_from_self=record.is_from_self,
                timestamp_hint=record.timestamp_hint,
            )
            for record in reversed(recent_records)
            if record.message_text.strip()
        ]
        if persisted_messages:
            merged = persisted_messages + [
                message
                for message in snapshot.messages
                if message.text.strip() and not self._contains_equivalent_message(persisted_messages, message)
            ]
            return self._select_recent_messages(merged, limit=limit)
        return self._select_recent_messages(snapshot.messages, limit=limit)

    @staticmethod
    def _contains_equivalent_message(messages: list[ChatMessage], target: ChatMessage) -> bool:
        for message in messages:
            if (
                message.sender.strip() == target.sender.strip()
                and message.text.strip() == target.text.strip()
                and (message.timestamp_hint or "").strip() == (target.timestamp_hint or "").strip()
                and bool(message.is_from_self) == bool(target.is_from_self)
            ):
                return True
        return False

    @staticmethod
    def _select_recent_ai_messages(messages: list[ChatMessage], *, ai_reply_suffix: str) -> list[ChatMessage]:
        suffix = (ai_reply_suffix or "").strip()
        if not suffix:
            return []
        return [message for message in messages if message.text.strip().endswith(suffix)]

    @staticmethod
    def _select_recent_manual_self_messages(messages: list[ChatMessage], *, ai_reply_suffix: str) -> list[ChatMessage]:
        suffix = (ai_reply_suffix or "").strip()
        if not suffix:
            return list(messages)
        return [message for message in messages if not message.text.strip().endswith(suffix)]

    def _build_summary_placeholder(
        self,
        *,
        snapshot: ConversationSnapshot,
        recent_messages: list[ChatMessage],
        recent_inbound_messages: list[ChatMessage],
        recent_ai_messages: list[ChatMessage],
        recent_manual_self_messages: list[ChatMessage],
    ) -> str:
        """Build a lightweight summary placeholder for the current iteration.

        当前还没有长期记忆/摘要表，所以这里先给 LLM 一个稳定的概览字符串，
        避免 `conversation_summary` 永远为空。
        后续如果落真实摘要表，这里可以直接改成“优先读长期摘要，必要时再补临时概览”。
        """

        parts = [
            f"会话名: {snapshot.conversation_name}",
            f"当前抓取消息数: {len(snapshot.messages)}",
            f"最近窗口消息数: {len(recent_messages)}",
            f"最近窗口对方消息数: {len(recent_inbound_messages)}",
            f"最近窗口AI回复数: {len(recent_ai_messages)}",
            f"最近窗口人工回复数: {len(recent_manual_self_messages)}",
        ]
        return "；".join(parts)
