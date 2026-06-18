from __future__ import annotations

from dataclasses import asdict

from wecom_agent.models import ChatMessage, ConversationSnapshot, to_pretty_dict
from wecom_agent.knowledge_base_service import KnowledgeBaseService
from wecom_agent.task_store import TaskStore


class ConversationSummaryLookupTool:
    def __init__(self, task_store: TaskStore) -> None:
        self.task_store = task_store

    def run(self, conversation_name: str, limit: int = 3) -> dict[str, object]:
        active = self.task_store.get_active_topic_summary(conversation_name)
        related = self.task_store.list_recent_topic_summaries(conversation_name, limit=limit)
        return {
            "active_topic_summary": to_pretty_dict(active) if active is not None else None,
            "related_topic_summaries": [to_pretty_dict(item) for item in related],
        }


class ConversationHistoryLookupTool:
    def __init__(self, task_store: TaskStore) -> None:
        self.task_store = task_store

    def run(self, conversation_name: str, limit: int = 20) -> dict[str, object]:
        records = self.task_store.list_recent_conversation_messages(conversation_name, limit=limit)
        return {
            "recent_conversation_messages": [to_pretty_dict(item) for item in records],
        }


class TaskLookupTool:
    def __init__(self, task_store: TaskStore) -> None:
        self.task_store = task_store

    def run(self, conversation_name: str, message_text: str, limit: int = 10) -> dict[str, object]:
        tasks = self.task_store.list_tasks()[:limit]
        matched = self.task_store.find_best_match(message_text)
        return {
            "matched_task": to_pretty_dict(matched) if matched is not None else None,
            "related_tasks": [to_pretty_dict(item) for item in tasks],
            "conversation_name": conversation_name,
        }


class UnreadMessageLookupTool:
    def __init__(self, task_store: TaskStore) -> None:
        self.task_store = task_store

    def run(self, conversation_name: str, limit: int = 20) -> dict[str, object]:
        unread = self.task_store.list_unread_message_views(
            conversation_name=conversation_name,
            limit=limit,
            only_unprocessed=True,
        )
        return {
            "unread_messages": [to_pretty_dict(item) for item in unread],
        }


class KnowledgeLookupTool:
    def __init__(self, knowledge_base_service: KnowledgeBaseService) -> None:
        self.knowledge_base_service = knowledge_base_service

    def run(self, conversation_name: str, query: str, limit: int = 5) -> dict[str, object]:
        return {
            "conversation_name": conversation_name,
            **self.knowledge_base_service.search(query, max_hits=limit),
        }


class AgentToolRegistry:
    """Collects local tool outputs for the current conversation.

    当前第一版先不做“让 LLM 自主多轮调用工具”，
    而是由系统预取一批高价值工具结果，作为结构化上下文一起送给 Agent。
    这样实现简单，但已经具备工具层雏形。
    """

    def __init__(self, task_store: TaskStore, knowledge_base_service: KnowledgeBaseService) -> None:
        self.summary_lookup = ConversationSummaryLookupTool(task_store)
        self.history_lookup = ConversationHistoryLookupTool(task_store)
        self.task_lookup = TaskLookupTool(task_store)
        self.unread_lookup = UnreadMessageLookupTool(task_store)
        self.knowledge_lookup = KnowledgeLookupTool(knowledge_base_service)

    def collect(
        self,
        *,
        snapshot: ConversationSnapshot,
        new_messages: list[ChatMessage],
        task_limit: int = 10,
        history_limit: int = 20,
        unread_limit: int = 20,
        summary_limit: int = 3,
    ) -> dict[str, object]:
        latest_text = "\n".join(message.text.strip() for message in new_messages if message.text.strip()).strip()
        return {
            "conversation_summary_lookup": self.summary_lookup.run(snapshot.conversation_name, limit=summary_limit),
            "conversation_history_lookup": self.history_lookup.run(snapshot.conversation_name, limit=history_limit),
            "task_lookup": self.task_lookup.run(snapshot.conversation_name, latest_text, limit=task_limit),
            "unread_message_lookup": self.unread_lookup.run(snapshot.conversation_name, limit=unread_limit),
            "knowledge_lookup": self.knowledge_lookup.run(snapshot.conversation_name, latest_text, limit=summary_limit),
        }

    def collect_selected(
        self,
        *,
        snapshot: ConversationSnapshot,
        new_messages: list[ChatMessage],
        requested_tools: list[str],
        task_limit: int = 10,
        history_limit: int = 20,
        unread_limit: int = 20,
        summary_limit: int = 3,
    ) -> dict[str, object]:
        latest_text = "\n".join(message.text.strip() for message in new_messages if message.text.strip()).strip()
        requested = {item.strip() for item in requested_tools if item and item.strip()}
        payload: dict[str, object] = {}
        if "conversation_summary_lookup" in requested:
            payload["conversation_summary_lookup"] = self.summary_lookup.run(snapshot.conversation_name, limit=summary_limit)
        if "conversation_history_lookup" in requested:
            payload["conversation_history_lookup"] = self.history_lookup.run(snapshot.conversation_name, limit=history_limit)
        if "task_lookup" in requested:
            payload["task_lookup"] = self.task_lookup.run(snapshot.conversation_name, latest_text, limit=task_limit)
        if "unread_message_lookup" in requested:
            payload["unread_message_lookup"] = self.unread_lookup.run(snapshot.conversation_name, limit=unread_limit)
        if "knowledge_lookup" in requested:
            payload["knowledge_lookup"] = self.knowledge_lookup.run(snapshot.conversation_name, latest_text, limit=summary_limit)
        return payload
