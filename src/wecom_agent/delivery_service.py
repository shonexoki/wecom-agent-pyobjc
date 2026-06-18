from __future__ import annotations

from dataclasses import dataclass, field

from wecom_agent.config import Settings
from wecom_agent.logging_utils import get_logger
from wecom_agent.platform_interfaces import MessageSender


@dataclass
class DeliveryResult:
    status: str
    conversation_name: str
    text: str
    matched_whitelist_rule: str | None = None
    reason: str | None = None
    whitelist_debug: list[dict] = field(default_factory=list)


class DeliveryService:
    def __init__(self, settings: Settings, sender: MessageSender) -> None:
        self.settings = settings
        self.sender = sender
        self.logger = get_logger("delivery_service")

    def send_if_allowed(self, conversation_name: str, text: str) -> DeliveryResult:
        final_text = self.ensure_ai_reply_suffix(text)
        matched_whitelist, whitelist_debug = self._match_whitelist(conversation_name)
        if self.settings.auto_send_whitelist and matched_whitelist is None:
            self.logger.info(
                "delivery skipped because conversation is not in whitelist conversation=%s",
                conversation_name,
            )
            return DeliveryResult(
                status="skipped",
                conversation_name=conversation_name,
                text=final_text,
                matched_whitelist_rule=None,
                reason="当前会话未命中白名单，不发送消息",
                whitelist_debug=whitelist_debug,
            )

        if hasattr(self.sender, "_guard_begin_fast_window"):
            self.sender._guard_begin_fast_window(1.5)
        self.sender.send_reply(conversation_name, final_text)
        self.logger.info(
            "delivery attempted conversation=%s matched_whitelist=%s",
            conversation_name,
            matched_whitelist,
        )
        return DeliveryResult(
            status="attempted",
            conversation_name=conversation_name,
            text=final_text,
            matched_whitelist_rule=matched_whitelist,
            whitelist_debug=whitelist_debug,
        )

    def ensure_ai_reply_suffix(self, text: str) -> str:
        normalized = str(text or "").strip()
        if not normalized:
            return ""
        suffix = str(self.settings.ai_reply_suffix or "").strip()
        if not suffix:
            return normalized
        if normalized.endswith(suffix):
            return normalized
        return f"{normalized}\n{suffix}"

    def _match_whitelist(self, conversation_name: str) -> tuple[str | None, list[dict]]:
        whitelist = self.settings.auto_send_whitelist
        if not whitelist:
            return None, []
        normalized_name = conversation_name.strip().lower()
        matched_whitelist = None
        whitelist_debug: list[dict] = []
        for rule in whitelist:
            normalized_rule = rule.strip().lower()
            if not normalized_rule:
                continue
            matched = normalized_rule == normalized_name or normalized_rule in normalized_name
            whitelist_debug.append(
                {
                    "rule": rule,
                    "normalized_rule": normalized_rule,
                    "normalized_conversation_name": normalized_name,
                    "matched": matched,
                }
            )
            if matched and matched_whitelist is None:
                matched_whitelist = rule
        return matched_whitelist, whitelist_debug
