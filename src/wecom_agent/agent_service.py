from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from urllib import error

from wecom_agent.config import Settings
from wecom_agent.llm_client import LLMClient
from wecom_agent.llm_requester import LLMRequester
from wecom_agent.logging_utils import get_logger
from wecom_agent.models import AgentDraft, ConversationContext, ConversationUnderstandingResult, DecisionType, IntentResult, IntentType, Priority, TaskRecord, TaskStatus, TaskToolCall, TaskUpdatePlan
from wecom_agent.prompt_loader import load_prompt_template
from wecom_agent.task_store import TaskStore


class AgentService:
    def __init__(self, settings: Settings, task_store: TaskStore) -> None:
        self.settings = settings
        self.task_store = task_store
        self.logger = get_logger("agent_service")
        self.llm_requester = LLMRequester(LLMClient(settings, logger_name="agent_service"))
        base_dir = Path(__file__).resolve().parents[2]
        self.system_prompt = load_prompt_template(base_dir, "prompts/agent_reply_system.txt")
        self.understanding_system_prompt = load_prompt_template(base_dir, "prompts/conversation_understanding_system.txt")

    def understand_conversation(self, *, context: ConversationContext) -> ConversationUnderstandingResult | None:
        if not self.llm_requester.is_configured():
            self.logger.warning("conversation understanding requires llm, but llm is not configured")
            return None

        message_text = context.latest_text
        matched_task = self.task_store.find_best_match(message_text)
        try:
            payload = self.llm_requester.request_json_object(
                system_prompt=self.understanding_system_prompt,
                user_payload={
                    "conversation_name": context.conversation_name,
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
                    "matched_task": asdict(matched_task) if matched_task is not None else None,
                },
                temperature=0.0,
            )
            result = self._understanding_from_payload(payload, matched_task, context)
            self.logger.info(
                "conversation understood conversation=%s intent=%s decision_type=%s should_reply=%s needs_task_linkage=%s",
                context.conversation_name,
                result.intent.intent.value,
                result.suggested_decision_type.value,
                result.should_reply,
                result.needs_task_linkage,
            )
            self.logger.debug("conversation understanding payload=%s", json.dumps(payload, ensure_ascii=False))
            return result
        except (error.URLError, error.HTTPError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
            self.logger.exception("conversation understanding failed")
            return None

    def plan_reply(
        self,
        *,
        context: ConversationContext,
        feedback: str | None,
        attempt_index: int,
        understanding: ConversationUnderstandingResult | None = None,
    ) -> AgentDraft | None:
        # 这是“生成器”节点：
        # 输入是结构化会话上下文，输出是 AgentDraft。
        # 它不直接发消息，只负责做出一版带解释的草稿，供后续审核节点继续处理。
        if not self.llm_requester.is_configured():
            self.logger.warning("agent planning requires llm, but llm is not configured")
            return None

        tasks = list(context.related_tasks or self.task_store.list_tasks()[: self.settings.llm_task_context_limit])
        task_context = [asdict(task) for task in tasks]
        message_text = context.latest_text
        matched_task = self.task_store.find_best_match(message_text)
        resolved_understanding = understanding or self.understand_conversation(context=context)
        try:
            payload = self.llm_requester.request_json_object(
                system_prompt=self.system_prompt,
                user_payload={
                    "conversation_name": context.conversation_name,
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
                    "conversation_understanding": asdict(resolved_understanding) if resolved_understanding is not None else None,
                    "matched_task": asdict(matched_task) if matched_task is not None else None,
                    "tasks": task_context,
                    "attempt_index": attempt_index,
                    "feedback": feedback or "",
                },
                temperature=0.2,
            )
            draft = self._agent_draft_from_payload(payload, matched_task, context.conversation_name, resolved_understanding)
            self.logger.info(
                "agent planned conversation=%s intent=%s decision_type=%s task_action=%s",
                context.conversation_name,
                draft.intent.intent.value,
                draft.decision_type.value,
                draft.task_tool_call.tool_name or draft.task_update.action,
            )
            self.logger.debug("agent plan payload=%s", json.dumps(payload, ensure_ascii=False))
            return draft
        except (error.URLError, error.HTTPError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
            self.logger.exception("agent planning failed")
            return None

    def _agent_draft_from_payload(
        self,
        payload: dict[str, object],
        matched_task: TaskRecord | None,
        conversation_name: str,
        understanding: ConversationUnderstandingResult | None,
    ) -> AgentDraft:
        default_intent = understanding.intent.intent.value if understanding is not None else IntentType.UNKNOWN.value
        intent_raw = str(payload.get("intent", default_intent)).strip().lower()
        try:
            intent_type = IntentType(intent_raw)
        except ValueError:
            intent_type = understanding.intent.intent if understanding is not None else IntentType.UNKNOWN

        default_decision = (
            understanding.suggested_decision_type.value
            if understanding is not None
            else DecisionType.HUMAN_REQUIRED.value
        )
        decision_type_raw = str(payload.get("suggested_decision_type", default_decision)).strip().lower()
        try:
            decision_type = DecisionType(decision_type_raw)
        except ValueError:
            decision_type = understanding.suggested_decision_type if understanding is not None else DecisionType.HUMAN_REQUIRED

        default_priority = (
            understanding.intent.suggested_priority.value
            if understanding is not None and understanding.intent.suggested_priority is not None
            else ""
        )
        priority_raw = str(payload.get("suggested_priority", default_priority) or "").strip().upper()
        suggested_priority = None
        if priority_raw:
            try:
                suggested_priority = Priority(priority_raw)
            except ValueError:
                suggested_priority = understanding.intent.suggested_priority if understanding is not None else None

        matched_task_id = payload.get("matched_task_id")
        if matched_task_id in (None, "") and understanding is not None and understanding.intent.matched_task_id is not None:
            matched_task_id = understanding.intent.matched_task_id
        if matched_task_id is None and matched_task is not None:
            matched_task_id = matched_task.id

        intent = IntentResult(
            intent=intent_type,
            confidence=float(payload.get("confidence", 0.0) or 0.0),
            summary=(
                str(payload.get("summary", "") or "").strip()
                or (understanding.intent.summary if understanding is not None else "")
                or "LLM完成综合判断"
            ),
            suggested_decision_type=decision_type,
            matched_task_id=int(matched_task_id) if matched_task_id not in (None, "") else None,
            matched_task_title=(
                str(payload.get("matched_task_title", "") or "").strip()
                or (understanding.intent.matched_task_title if understanding is not None else None)
                or (matched_task.title if matched_task is not None else None)
            ),
            extracted_task_title=(
                str(payload.get("extracted_task_title", "") or "").strip()
                or (understanding.intent.extracted_task_title if understanding is not None else None)
            ),
            suggested_priority=suggested_priority,
        )

        task_update_payload = payload.get("task_update")
        task_update = self._task_update_from_payload(task_update_payload, conversation_name)
        task_tool_call = self._task_tool_call_from_payload(payload.get("task_tool_call"), task_update)
        alignment = self._resolve_understanding_alignment(
            understanding=understanding,
            generated_intent=intent,
            generated_decision_type=decision_type,
        )

        return AgentDraft(
            understanding=understanding,
            intent=intent,
            decision_type=decision_type,
            understanding_alignment=alignment,
            understanding_override_reason=str(payload.get("understanding_override_reason", "") or "").strip() or None,
            reply=str(payload.get("reply", "") or "").strip() or None,
            task_update=task_update,
            task_tool_call=task_tool_call,
            agent_summary=str(payload.get("agent_summary", "") or "").strip() or intent.summary,
        )

    def _understanding_from_payload(
        self,
        payload: dict[str, object],
        matched_task: TaskRecord | None,
        context: ConversationContext,
    ) -> ConversationUnderstandingResult:
        intent_raw = str(payload.get("intent", IntentType.UNKNOWN.value)).strip().lower()
        try:
            intent_type = IntentType(intent_raw)
        except ValueError:
            intent_type = IntentType.UNKNOWN

        decision_type_raw = str(payload.get("suggested_decision_type", DecisionType.HUMAN_REQUIRED.value)).strip().lower()
        try:
            decision_type = DecisionType(decision_type_raw)
        except ValueError:
            decision_type = DecisionType.HUMAN_REQUIRED

        priority_raw = str(payload.get("suggested_priority", "") or "").strip().upper()
        suggested_priority = None
        if priority_raw:
            try:
                suggested_priority = Priority(priority_raw)
            except ValueError:
                suggested_priority = None

        matched_task_id = payload.get("matched_task_id")
        if matched_task_id is None and matched_task is not None:
            matched_task_id = matched_task.id

        intent = IntentResult(
            intent=intent_type,
            confidence=float(payload.get("confidence", 0.0) or 0.0),
            summary=str(payload.get("summary", "") or "LLM完成会话理解").strip() or "LLM完成会话理解",
            suggested_decision_type=decision_type,
            matched_task_id=int(matched_task_id) if matched_task_id not in (None, "") else None,
            matched_task_title=(
                str(payload.get("matched_task_title", "") or "").strip()
                or (matched_task.title if matched_task is not None else None)
            ),
            extracted_task_title=str(payload.get("extracted_task_title", "") or "").strip() or None,
            suggested_priority=suggested_priority,
        )
        return ConversationUnderstandingResult(
            intent=intent,
            suggested_decision_type=decision_type,
            should_reply=bool(payload.get("should_reply", True)),
            needs_task_linkage=(
                bool(payload.get("needs_task_linkage", False))
                and context.user_availability.allow_task_linkage
            ),
            can_answer_confidently=bool(payload.get("can_answer_confidently", True)),
            should_handoff_realtime=bool(payload.get("should_handoff_realtime", False)),
            reasoning=str(payload.get("reasoning", "") or "").strip(),
        )

    @staticmethod
    def _resolve_understanding_alignment(
        *,
        understanding: ConversationUnderstandingResult | None,
        generated_intent: IntentResult,
        generated_decision_type: DecisionType,
    ) -> str:
        if understanding is None:
            return "no_understanding"
        intent_same = understanding.intent.intent == generated_intent.intent
        decision_same = understanding.suggested_decision_type == generated_decision_type
        if intent_same and decision_same:
            return "aligned"
        if intent_same and not decision_same:
            return "decision_overridden"
        if (not intent_same) and decision_same:
            return "intent_overridden"
        return "intent_and_decision_overridden"

    def _task_update_from_payload(self, payload: object, conversation_name: str) -> TaskUpdatePlan:
        if not isinstance(payload, dict):
            return TaskUpdatePlan()
        action = str(payload.get("action", "none") or "none").strip().lower() or "none"

        priority = None
        priority_raw = str(payload.get("priority", "") or "").strip().upper()
        if priority_raw:
            try:
                priority = Priority(priority_raw)
            except ValueError:
                priority = None

        status = None
        status_raw = str(payload.get("status", "") or "").strip().lower()
        if status_raw:
            try:
                status = TaskStatus(status_raw)
            except ValueError:
                status = None

        task_id = payload.get("task_id")
        return TaskUpdatePlan(
            action=action,
            task_id=int(task_id) if task_id not in (None, "") else None,
            title=str(payload.get("title", "") or "").strip() or None,
            requester=str(payload.get("requester", "") or "").strip() or conversation_name,
            priority=priority,
            status=status,
            progress=str(payload.get("progress", "") or "").strip() or None,
            due_at=str(payload.get("due_at", "") or "").strip() or None,
            blocking_reason=str(payload.get("blocking_reason", "") or "").strip() or None,
            summary=str(payload.get("summary", "") or "").strip() or None,
        )

    def _task_tool_call_from_payload(self, payload: object, fallback_plan: TaskUpdatePlan) -> TaskToolCall:
        if isinstance(payload, dict):
            tool_name = str(payload.get("tool_name", "none") or "none").strip().lower() or "none"
            tool_input = payload.get("tool_input")
            if not isinstance(tool_input, dict):
                tool_input = {}
            return TaskToolCall(
                tool_name=tool_name,
                tool_input={str(key): value for key, value in tool_input.items()},
            )
        if fallback_plan.action == "create":
            return TaskToolCall(
                tool_name="task_create",
                tool_input={
                    "task_id": fallback_plan.task_id,
                    "title": fallback_plan.title,
                    "requester": fallback_plan.requester,
                    "priority": fallback_plan.priority.value if fallback_plan.priority else None,
                    "status": fallback_plan.status.value if fallback_plan.status else None,
                    "progress": fallback_plan.progress,
                    "due_at": fallback_plan.due_at,
                    "blocking_reason": fallback_plan.blocking_reason,
                    "summary": fallback_plan.summary,
                },
            )
        if fallback_plan.action == "update":
            return TaskToolCall(
                tool_name="task_update",
                tool_input={
                    "task_id": fallback_plan.task_id,
                    "title": fallback_plan.title,
                    "requester": fallback_plan.requester,
                    "priority": fallback_plan.priority.value if fallback_plan.priority else None,
                    "status": fallback_plan.status.value if fallback_plan.status else None,
                    "progress": fallback_plan.progress,
                    "due_at": fallback_plan.due_at,
                    "blocking_reason": fallback_plan.blocking_reason,
                    "summary": fallback_plan.summary,
                },
            )
        return TaskToolCall()
