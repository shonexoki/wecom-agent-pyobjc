from __future__ import annotations

from dataclasses import dataclass

from wecom_agent.agent_service import AgentService
from wecom_agent.context_planner_service import ContextPlannerService
from wecom_agent.models import AgentDraft, ConversationContext, ConversationUnderstandingResult, DecisionType, IntentResult, Priority, ReplyDecision, TaskToolCall, TaskUpdatePlan, ToolRequestPlan
from wecom_agent.reply_review_service import ReplyReviewResult, ReplyReviewService


@dataclass
class TaskLinkageResult:
    """Internal business-layer task linkage result.

    这里明确使用 capability / result 术语，而不是 skill，
    避免和 Codex/平台规范里的目录化 Skill 概念混淆。
    """

    intent: IntentResult | None
    task_tool_call: TaskToolCall
    task_update: TaskUpdatePlan
    executable: bool
    normalized_fields: list[str]
    reason: str


class ContextPlanningCapability:
    """Internal capability: decide whether more read-only tools are needed."""

    def __init__(self, planner_service: ContextPlannerService) -> None:
        self.planner_service = planner_service

    def run(self, context: ConversationContext) -> ToolRequestPlan:
        return self.planner_service.plan(context)


class ConversationUnderstandingCapability:
    """Internal capability: understand intent and response posture before generation."""

    def __init__(self, agent_service: AgentService) -> None:
        self.agent_service = agent_service

    def run(self, *, context: ConversationContext) -> ConversationUnderstandingResult | None:
        return self.agent_service.understand_conversation(context=context)


class ReplyGenerationCapability:
    """Internal capability: generate a reply draft and task intent."""

    def __init__(
        self,
        agent_service: AgentService,
        understanding_capability: ConversationUnderstandingCapability,
    ) -> None:
        self.agent_service = agent_service
        self.understanding_capability = understanding_capability

    def run(
        self,
        *,
        context: ConversationContext,
        feedback: str | None,
        attempt_index: int,
    ) -> AgentDraft | None:
        understanding = self.understanding_capability.run(context=context)
        if understanding is None:
            # 这里不直接中断，让下游生成模块仍有机会基于原始上下文保守输出。
            # 但后续日志和 trace 会明确记录“理解层未产出结果”。
            pass
        return self.agent_service.plan_reply(
            context=context,
            feedback=feedback,
            attempt_index=attempt_index,
            understanding=understanding,
        )


class ReplyReviewCapability:
    """Internal capability: review a reply draft."""

    def __init__(self, review_service: ReplyReviewService) -> None:
        self.review_service = review_service

    def run(
        self,
        *,
        context: ConversationContext,
        intent: IntentResult,
        draft_reply: str,
    ) -> ReplyReviewResult:
        return self.review_service.review_reply(
            context=context,
            intent=intent,
            draft_reply=draft_reply,
        )


class TaskLinkageCapability:
    """Internal capability: normalize task linkage semantics before runtime execution.

    它不真正写库。副作用依然必须由 runtime/orchestrator 托管执行。
    它的职责是把当前决策中的任务语义先收敛成一层明确判断。
    """

    def run(self, decision: ReplyDecision) -> TaskLinkageResult:
        tool_call, tool_normalized_fields = self._normalize_task_tool_call(decision)
        task_update, update_normalized_fields = self._normalize_task_update(decision)
        normalized_fields = tool_normalized_fields + update_normalized_fields
        if decision.intent is not None and decision.intent.suggested_decision_type == DecisionType.NO_ACTION:
            return TaskLinkageResult(
                intent=decision.intent,
                task_tool_call=TaskToolCall(),
                task_update=TaskUpdatePlan(),
                executable=False,
                normalized_fields=normalized_fields,
                reason=decision.reason or "理解/决策结果已收敛为 no_action，不应触发任务联动",
            )
        if decision.decision_type != DecisionType.HUMAN_REQUIRED:
            reason = (
                decision.reason
                or f"当前决策为 {decision.decision_type.value}，不应触发需要人工后续跟进的任务副作用"
            )
            return TaskLinkageResult(
                intent=decision.intent,
                task_tool_call=TaskToolCall(),
                task_update=TaskUpdatePlan(),
                executable=False,
                normalized_fields=normalized_fields,
                reason=reason,
            )

        if tool_call.tool_name and tool_call.tool_name != "none":
            reason = decision.reason or "任务联动使用 task_tool_call 语义执行"
            return TaskLinkageResult(
                intent=decision.intent,
                task_tool_call=tool_call,
                task_update=task_update,
                executable=True,
                normalized_fields=normalized_fields,
                reason=reason,
            )

        if task_update.action and task_update.action != "none":
            reason = decision.reason or "任务联动使用兼容 task_update 语义执行"
            return TaskLinkageResult(
                intent=decision.intent,
                task_tool_call=TaskToolCall(),
                task_update=task_update,
                executable=True,
                normalized_fields=normalized_fields,
                reason=reason,
            )

        reason = decision.reason or "当前决策未产生任务联动动作"
        return TaskLinkageResult(
            intent=decision.intent,
            task_tool_call=TaskToolCall(),
            task_update=TaskUpdatePlan(),
            executable=False,
            normalized_fields=normalized_fields,
            reason=reason,
        )

    @staticmethod
    def _normalize_task_tool_call(decision: ReplyDecision) -> tuple[TaskToolCall, list[str]]:
        tool_call = decision.task_tool_call or TaskToolCall()
        if tool_call.tool_name not in {"task_create", "task_update"}:
            return tool_call, []
        tool_input = dict(tool_call.tool_input or {})
        normalized_fields: list[str] = []
        if not tool_input.get("title") and decision.intent is not None and decision.intent.extracted_task_title:
            tool_input["title"] = decision.intent.extracted_task_title
            normalized_fields.append("tool_input.title")
        if not tool_input.get("priority") and decision.intent is not None and decision.intent.suggested_priority is not None:
            tool_input["priority"] = decision.intent.suggested_priority.value
            normalized_fields.append("tool_input.priority")
        return TaskToolCall(
            tool_name=tool_call.tool_name,
            tool_input=tool_input,
        ), normalized_fields

    @staticmethod
    def _normalize_task_update(decision: ReplyDecision) -> tuple[TaskUpdatePlan, list[str]]:
        task_update = decision.task_update or TaskUpdatePlan()
        if task_update.action == "none":
            return task_update, []
        title = task_update.title
        normalized_fields: list[str] = []
        if not title and decision.intent is not None:
            title = decision.intent.extracted_task_title
            if title:
                normalized_fields.append("task_update.title")
        priority = task_update.priority
        if priority is None and decision.intent is not None and decision.intent.suggested_priority is not None:
            priority = decision.intent.suggested_priority
            normalized_fields.append("task_update.priority")
        if priority is not None and not isinstance(priority, Priority):
            priority = None
        return TaskUpdatePlan(
            action=task_update.action,
            task_id=task_update.task_id,
            title=title,
            requester=task_update.requester,
            priority=priority,
            status=task_update.status,
            progress=task_update.progress,
            due_at=task_update.due_at,
            blocking_reason=task_update.blocking_reason,
            summary=task_update.summary,
        ), normalized_fields
