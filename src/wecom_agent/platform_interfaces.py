from __future__ import annotations

from typing import Protocol

from wecom_agent.models import ConversationSnapshot

class MessageSender(Protocol):
    def send_reply(self, conversation_name: str, text: str) -> None:
        ...


class ConversationInputProvider(Protocol):
    def capture_current_conversation(self, max_depth: int, max_messages: int, self_name: str) -> ConversationSnapshot:
        ...


class UnreadConversationProvider(Protocol):
    def click_sidebar_filter(self, label: str, fast: bool = False) -> dict:
        ...

    def open_first_conversation(self, preferred_name: str | None = None) -> dict:
        ...

    def list_conversation_names(self, limit: int | None = None) -> list[str]:
        ...
