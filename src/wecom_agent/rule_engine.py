from __future__ import annotations

from wecom_agent.agent_capabilities import (
    ConversationUnderstandingCapability,
    ContextPlanningCapability,
    ReplyGenerationCapability,
    ReplyReviewCapability,
    TaskLinkageCapability,
)
from wecom_agent.agent_service import AgentService
from wecom_agent.config import Settings
from wecom_agent.context_planner_service import ContextPlannerService
from wecom_agent.langgraph_agent import build_agent_graph
from wecom_agent.logging_utils import get_logger
from wecom_agent.models import ConversationContext, DecisionType, ReplyDecision, TaskToolCall, TaskUpdatePlan, ToolRequestPlan, UserAvailabilityStatus
from wecom_agent.reply_review_service import ReplyReviewService
from wecom_agent.task_store import TaskStore


class RuleEngine:
    """Owns the Agent decision graph plus delivery policy downgrade rules.

    名字虽然叫 RuleEngine，但现在它不再做旧式规则匹配。
    它的主要职责是：
    1. 驱动 LangGraph Agent 闭环
    2. 在 Agent 已经给出 AUTO_REPLY 后，再叠加白名单/黑名单发送策略
    """

    def __init__(
        self,
        settings: Settings,
        task_store: TaskStore,
        agent_service: AgentService,
        reply_review_service: ReplyReviewService,
        context_planner_service: ContextPlannerService,
    ) -> None:
        self.settings = settings
        self.task_store = task_store
        self.agent_service = agent_service
        self.reply_review_service = reply_review_service
        self.context_planner_service = context_planner_service
        self.logger = get_logger("rule_engine")
        self.context_planning_capability = ContextPlanningCapability(context_planner_service)
        self.conversation_understanding_capability = ConversationUnderstandingCapability(agent_service)
        self.reply_generation_capability = ReplyGenerationCapability(
            agent_service,
            self.conversation_understanding_capability,
        )
        self.reply_review_capability = ReplyReviewCapability(reply_review_service)
        self.task_linkage_capability = TaskLinkageCapability()
        self.graph = build_agent_graph(
            self.reply_generation_capability,
            self.reply_review_capability,
            delivery_policy=self._apply_delivery_policy,
        )

    def plan_context_tools(self, context: ConversationContext) -> ToolRequestPlan:
        return self.context_planning_capability.run(context)

    def decide(self, context: ConversationContext) -> ReplyDecision:
        _, decision = self.debug_decide(context)
        return decision

    def debug_decide(self, context: ConversationContext) -> tuple[list[dict], ReplyDecision]:
        # debug_decide 会把完整 trace 一起返回，方便后续做命令行调试或可视化。
        state = self.graph.invoke(
            {
                "conversation_name": context.conversation_name,
                "context": context,
                "latest_text": context.latest_text,
                "attempt_index": 1,
                "max_attempts": max(1, int(self.settings.llm_reply_review_max_attempts)),
                "feedback": None,
                "trace": [],
            }
        )
        trace = list(state.get("trace", []))
        decision = state.get("decision")
        if decision is None:
            raise RuntimeError("langgraph agent finished without decision")
        return trace, decision

    def _apply_delivery_policy(self, conversation_name: str, decision: ReplyDecision) -> ReplyDecision:
        decision = self._apply_user_availability_policy(decision)
        # 这里的策略只负责“能不能自动发”，不推翻 Agent 对意图/任务的理解。
        # 所以如果不允许自动发，就把 AUTO_REPLY 降级成 DRAFT_ONLY，而不是直接丢弃 reply。
        if decision.decision_type != DecisionType.AUTO_REPLY:
            return decision

        matched_blacklist = self._match_substring_rule(conversation_name, self.settings.auto_send_blacklist)
        if matched_blacklist is not None:
            self.logger.info("conversation hit auto-send blacklist conversation=%s rule=%s", conversation_name, matched_blacklist)
            return ReplyDecision(
                decision_type=DecisionType.DRAFT_ONLY if decision.reply else DecisionType.NO_ACTION,
                reason=f"命中自动发送黑名单规则：{matched_blacklist}",
                reply=decision.reply,
                intent=decision.intent,
                task_update=decision.task_update,
                generation_attempts=decision.generation_attempts,
                review_verdict=decision.review_verdict,
                review_reason=decision.review_reason,
                review_risk_labels=decision.review_risk_labels,
            )

        whitelist = self.settings.auto_send_whitelist
        if whitelist:
            matched_whitelist = self._match_substring_rule(conversation_name, whitelist)
            if matched_whitelist is None:
                return ReplyDecision(
                    decision_type=DecisionType.DRAFT_ONLY if decision.reply else DecisionType.NO_ACTION,
                    reason="当前会话未命中自动发送白名单，降级为草稿/建议模式",
                    reply=decision.reply,
                    intent=decision.intent,
                    task_update=decision.task_update,
                    generation_attempts=decision.generation_attempts,
                    review_verdict=decision.review_verdict,
                    review_reason=decision.review_reason,
                    review_risk_labels=decision.review_risk_labels,
                )
            self.logger.info("conversation hit auto-send whitelist conversation=%s rule=%s", conversation_name, matched_whitelist)

        return decision

    def _apply_user_availability_policy(self, decision: ReplyDecision) -> ReplyDecision:
        status = decision.user_availability_status
        if status in {UserAvailabilityStatus.OFFLINE, UserAvailabilityStatus.UNAVAILABLE}:
            if decision.task_tool_call.tool_name != "none" or decision.task_update.action != "none":
                self.logger.info(
                    "user availability policy cleared task linkage status=%s reason=%s",
                    status.value,
                    decision.reason,
                )
            decision.task_tool_call = TaskToolCall()
            decision.task_update = TaskUpdatePlan()
        return decision

    @staticmethod
    def _match_substring_rule(conversation_name: str, rules: tuple[str, ...]) -> str | None:
        normalized_name = conversation_name.strip().lower()
        for rule in rules:
            normalized_rule = rule.strip().lower()
            if not normalized_rule:
                continue
            if normalized_name == normalized_rule or normalized_rule in normalized_name:
                return rule
        return None
