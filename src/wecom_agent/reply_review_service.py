from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib import error

from wecom_agent.config import Settings
from wecom_agent.llm_client import LLMClient
from wecom_agent.llm_requester import LLMRequester
from wecom_agent.logging_utils import get_logger
from wecom_agent.models import ConversationContext, IntentResult, ReviewVerdict, TaskRecord
from wecom_agent.prompt_loader import load_prompt_template
from wecom_agent.task_store import TaskStore


@dataclass
class ReplyReviewResult:
    verdict: ReviewVerdict
    reason: str
    revised_reply: str | None = None
    risk_labels: list[str] = field(default_factory=list)
    retry_guidance: str | None = None


class ReplyReviewService:
    def __init__(self, settings: Settings, task_store: TaskStore) -> None:
        self.settings = settings
        self.task_store = task_store
        self.logger = get_logger("reply_review_service")
        self.llm_requester = LLMRequester(LLMClient(settings, logger_name="reply_review_service"))
        base_dir = Path(__file__).resolve().parents[2]
        self.system_prompt = load_prompt_template(base_dir, "prompts/reply_review_system.txt")

    def review_reply(
        self,
        context: ConversationContext,
        intent: IntentResult,
        draft_reply: str,
    ) -> ReplyReviewResult:
        # 这是“审核器”节点：
        # 生成器给出草稿后，这里再用同一份上下文判断是否存在幻觉、越权承诺、事实不确定等风险。
        # 如果审核不通过，外层 LangGraph 会把 retry_guidance 送回生成器继续改写。
        conversation_name = context.conversation_name
        message_text = context.latest_text
        matched_task = self._resolve_matched_task(intent, message_text)
        if not self.llm_requester.is_configured():
            self.logger.warning("reply review requires llm, but llm is not configured")
            return ReplyReviewResult(
                verdict=ReviewVerdict.HUMAN_REQUIRED,
                reason="未配置大模型审核能力，默认转人工确认",
                revised_reply=draft_reply,
                risk_labels=["review_unavailable"],
            )
        try:
            tasks = self.task_store.list_tasks()[: self.settings.llm_task_context_limit]
            task_context = [
                {
                    "id": task.id,
                    "title": task.title,
                    "requester": task.requester,
                    "priority": task.priority.value,
                    "status": task.status.value,
                    "progress": task.progress,
                    "due_at": task.due_at,
                    "blocking_reason": task.blocking_reason,
                }
                for task in tasks
            ]
            payload = self.llm_requester.request_json_object(
                system_prompt=self.system_prompt,
                user_payload={
                    "conversation_name": conversation_name,
                    "message_text": message_text,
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
                        "related_topic_summaries": [asdict(item) for item in context.related_topic_summaries],
                        "tool_results": context.tool_results,
                        "latest_cursor": asdict(context.latest_cursor) if context.latest_cursor is not None else None,
                        "policy": asdict(context.policy),
                        "user_availability": asdict(context.user_availability),
                    },
                    "intent": asdict(intent),
                    "draft_reply": draft_reply,
                    "matched_task": asdict(matched_task) if matched_task is not None else None,
                    "tasks": task_context,
                },
                temperature=0.0,
            )
            verdict = self._parse_verdict(payload.get("verdict"))
            reason = str(payload.get("reason", "") or "").strip() or "完成回复审核"
            revised_reply = str(payload.get("revised_reply", "") or "").strip() or None
            retry_guidance = str(payload.get("retry_guidance", "") or "").strip() or None
            risk_labels = self._normalize_risk_labels(payload.get("risk_labels"))
            result = ReplyReviewResult(
                verdict=verdict,
                reason=reason,
                revised_reply=revised_reply,
                risk_labels=risk_labels,
                retry_guidance=retry_guidance,
            )
            self.logger.info(
                "llm reply reviewed verdict=%s risk_labels=%s",
                result.verdict.value,
                ",".join(result.risk_labels),
            )
            self.logger.debug("llm reply review payload=%s", payload)
            return result
        except (error.URLError, error.HTTPError, TimeoutError, KeyError, ValueError):
            self.logger.exception("llm reply review failed")
            return ReplyReviewResult(
                verdict=ReviewVerdict.HUMAN_REQUIRED,
                reason="回复审核失败，转人工确认",
                revised_reply=draft_reply,
                risk_labels=["review_failed"],
                retry_guidance="审核阶段失败，无法确认回复是否安全可信。",
            )

    def _resolve_matched_task(self, intent: IntentResult, message_text: str) -> TaskRecord | None:
        if intent.matched_task_id is not None:
            for task in self.task_store.list_tasks():
                if task.id == intent.matched_task_id:
                    return task
        return self.task_store.find_best_match(message_text)

    @staticmethod
    def _parse_verdict(value: object) -> ReviewVerdict:
        normalized = str(value or "").strip().lower()
        try:
            return ReviewVerdict(normalized)
        except ValueError:
            return ReviewVerdict.HUMAN_REQUIRED

    @staticmethod
    def _normalize_risk_labels(value: object) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        return []
