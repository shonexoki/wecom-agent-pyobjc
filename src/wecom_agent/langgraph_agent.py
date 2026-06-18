from __future__ import annotations

import warnings
from typing import Callable, List, Optional, TypedDict

from wecom_agent.agent_capabilities import ReplyGenerationCapability, ReplyReviewCapability
from wecom_agent.models import AgentDraft, ConversationContext, DecisionType, ReplyDecision, ReviewVerdict, TaskUpdatePlan
from wecom_agent.reply_review_service import ReplyReviewResult

try:
    from langchain_core._api.deprecation import LangChainPendingDeprecationWarning
    from langgraph.graph import END, StateGraph
except Exception:  # pragma: no cover
    END = None
    StateGraph = None
    LangChainPendingDeprecationWarning = Warning


warnings.filterwarnings(
    "ignore",
    message="The default value of `allowed_objects` will change in a future version.*",
    category=LangChainPendingDeprecationWarning,
)


class AgentLoopState(TypedDict, total=False):
    # LangGraph 里的 state 就是 Agent 在多轮节点之间共享的“运行时记忆”。
    # 这里刻意保留结构化 context，而不是只传一段 latest_text，
    # 这样后续引入更多工具或摘要时，不需要重新改整条链路。
    conversation_name: str
    context: ConversationContext
    latest_text: str
    attempt_index: int
    max_attempts: int
    feedback: Optional[str]
    draft: Optional[AgentDraft]
    review: Optional[ReplyReviewResult]
    decision: Optional[ReplyDecision]
    trace: List[dict]


def build_agent_graph(
    reply_generation_capability: ReplyGenerationCapability,
    reply_review_capability: ReplyReviewCapability,
    *,
    delivery_policy: Callable[[str, ReplyDecision], ReplyDecision],
):
    if StateGraph is None or END is None:
        raise RuntimeError("langgraph is not installed")

    # 闭环结构：
    # plan_reply -> review_reply
    #              -> (通过) finalize_decision
    #              -> (不通过但可重试) schedule_retry -> plan_reply
    # 这是当前项目最核心的 Agent 主循环。
    graph = StateGraph(AgentLoopState)

    def plan_reply(state: AgentLoopState) -> AgentLoopState:
        trace = list(state.get("trace", []))
        trace.append(
            {
                "event": "agent-attempt-start",
                "conversation_name": state["conversation_name"],
                "attempt_index": state["attempt_index"],
                "max_attempts": state["max_attempts"],
                "feedback": state.get("feedback"),
            }
        )
        context = state.get("context")
        if context is None:
            raise RuntimeError("agent loop requires structured conversation context")
        draft = reply_generation_capability.run(
            context=context,
            feedback=state.get("feedback"),
            attempt_index=state["attempt_index"],
        )
        if draft is None or not draft.reply:
            trace.append(
                {
                    "event": "agent-draft-empty",
                    "attempt_index": state["attempt_index"],
                }
            )
            return {"draft": draft, "trace": trace}
        trace.append(
            {
                "event": "agent-draft",
                "attempt_index": state["attempt_index"],
                "understanding": {
                    "available": draft.understanding is not None,
                    "alignment": draft.understanding_alignment,
                    "override_reason": draft.understanding_override_reason,
                    "intent": draft.understanding.intent.intent.value if draft.understanding is not None else None,
                    "suggested_decision_type": draft.understanding.suggested_decision_type.value if draft.understanding is not None else None,
                    "should_reply": draft.understanding.should_reply if draft.understanding is not None else None,
                    "needs_task_linkage": draft.understanding.needs_task_linkage if draft.understanding is not None else None,
                },
                "intent": draft.intent.intent.value,
                "decision_type": draft.decision_type.value,
                "reply": draft.reply,
                "task_update": {
                    "action": draft.task_update.action,
                    "task_id": draft.task_update.task_id,
                    "title": draft.task_update.title,
                    "priority": draft.task_update.priority.value if draft.task_update.priority else None,
                    "status": draft.task_update.status.value if draft.task_update.status else None,
                    "progress": draft.task_update.progress,
                    "due_at": draft.task_update.due_at,
                    "blocking_reason": draft.task_update.blocking_reason,
                    "summary": draft.task_update.summary,
                },
                "task_tool_call": {
                    "tool_name": draft.task_tool_call.tool_name,
                    "tool_input": draft.task_tool_call.tool_input,
                },
                "agent_summary": draft.agent_summary,
            }
        )
        return {"draft": draft, "trace": trace}

    def review_reply(state: AgentLoopState) -> AgentLoopState:
        trace = list(state.get("trace", []))
        draft = state.get("draft")
        if draft is None or not draft.reply:
            return {"review": None, "trace": trace}
        context = state.get("context")
        if context is None:
            raise RuntimeError("agent loop requires structured conversation context")
        review = reply_review_capability.run(
            context=context,
            intent=draft.intent,
            draft_reply=draft.reply,
        )
        trace.append(
            {
                "event": "agent-review",
                "attempt_index": state["attempt_index"],
                "verdict": review.verdict.value,
                "reason": review.reason,
                "revised_reply": review.revised_reply,
                "risk_labels": review.risk_labels,
                "retry_guidance": review.retry_guidance,
            }
        )
        return {"review": review, "trace": trace}

    def finalize_decision(state: AgentLoopState) -> AgentLoopState:
        trace = list(state.get("trace", []))
        draft = state.get("draft")
        review = state.get("review")
        attempt_index = state["attempt_index"]
        context = state.get("context")
        # 这里只有“最终业务决策”，不做真实发送。
        # 发送由 orchestrator/delivery_service 在更外层执行，保持 Agent 层纯决策化。
        if draft is None:
            decision = ReplyDecision(
                decision_type=DecisionType.HUMAN_REQUIRED,
                reason="主 agent 生成失败或 reply 为空",
                reply=None,
                intent=None,
                user_availability_status=context.user_availability.status if context is not None else None,
                task_update=TaskUpdatePlan(),
                generation_attempts=attempt_index,
                review_verdict=ReviewVerdict.HUMAN_REQUIRED,
                review_reason="主 agent 生成失败或 reply 为空",
                review_risk_labels=["agent_generation_failed"],
            )
        elif review is None:
            decision = ReplyDecision(
                decision_type=DecisionType.HUMAN_REQUIRED,
                reason="未能完成审核，转人工确认",
                reply=draft.reply,
                intent=draft.intent,
                user_availability_status=context.user_availability.status if context is not None else None,
                task_update=draft.task_update,
                generation_attempts=attempt_index,
                review_verdict=ReviewVerdict.HUMAN_REQUIRED,
                review_reason="审核未执行",
                review_risk_labels=["review_missing"],
            )
        elif review.verdict == ReviewVerdict.APPROVE:
            decision = delivery_policy(
                state["conversation_name"],
                ReplyDecision(
                    decision_type=draft.decision_type,
                    reason=draft.agent_summary or "主 agent 已生成并通过审核",
                    reply=draft.reply,
                    intent=draft.intent,
                    user_availability_status=context.user_availability.status if context is not None else None,
                    task_update=draft.task_update,
                    task_tool_call=draft.task_tool_call,
                    generation_attempts=attempt_index,
                    review_verdict=review.verdict,
                    review_reason=review.reason,
                    review_risk_labels=review.risk_labels,
                ),
            )
        elif review.verdict == ReviewVerdict.REVISE and review.revised_reply:
            decision = delivery_policy(
                state["conversation_name"],
                ReplyDecision(
                    decision_type=draft.decision_type,
                    reason=review.reason or draft.agent_summary or "审核修订了回复",
                    reply=review.revised_reply,
                    intent=draft.intent,
                    user_availability_status=context.user_availability.status if context is not None else None,
                    task_update=draft.task_update,
                    task_tool_call=draft.task_tool_call,
                    generation_attempts=attempt_index,
                    review_verdict=review.verdict,
                    review_reason=review.reason,
                    review_risk_labels=review.risk_labels,
                ),
            )
        elif review.verdict == ReviewVerdict.REJECT:
            decision = ReplyDecision(
                decision_type=DecisionType.NO_ACTION,
                reason=review.reason or "审核判定不应回复",
                reply=None,
                intent=draft.intent,
                user_availability_status=context.user_availability.status if context is not None else None,
                task_update=draft.task_update,
                task_tool_call=draft.task_tool_call,
                generation_attempts=attempt_index,
                review_verdict=review.verdict,
                review_reason=review.reason,
                review_risk_labels=review.risk_labels,
            )
        else:
            decision = ReplyDecision(
                decision_type=DecisionType.HUMAN_REQUIRED,
                reason=f"经过 {state['max_attempts']} 轮生成与审核仍未通过，转人工确认",
                reply=draft.reply,
                intent=draft.intent,
                user_availability_status=context.user_availability.status if context is not None else None,
                task_update=draft.task_update,
                task_tool_call=draft.task_tool_call,
                generation_attempts=attempt_index,
                review_verdict=review.verdict,
                review_reason=review.reason,
                review_risk_labels=review.risk_labels,
            )
        trace.append(
            {
                "event": "agent-finished",
                "attempt_index": attempt_index,
                "decision_type": decision.decision_type.value,
                "reason": decision.reason,
            }
        )
        return {"decision": decision, "trace": trace}

    def schedule_retry(state: AgentLoopState) -> AgentLoopState:
        trace = list(state.get("trace", []))
        review = state.get("review")
        feedback = None
        # retry 的关键不是“简单再试一次”，而是把审核意见显式回灌给生成器。
        # 这也是 Agent 闭环比单次 prompt 更稳的核心原因。
        if review is None:
            feedback = "上一轮未能产出有效回复和任务判断。请结合未读消息与任务清单重新输出完整 JSON。"
        else:
            feedback = review.retry_guidance or review.reason or "上一轮回复未通过审核，请重新生成更稳妥、更有事实依据的版本。"
        trace.append(
            {
                "event": "agent-retry-scheduled",
                "attempt_index": state["attempt_index"],
                "feedback_for_next_attempt": feedback,
            }
        )
        return {
            "attempt_index": state["attempt_index"] + 1,
            "feedback": feedback,
            "trace": trace,
        }

    def route_after_review(state: AgentLoopState) -> str:
        review = state.get("review")
        draft = state.get("draft")
        if draft is None or not draft.reply:
            return "retry" if state["attempt_index"] < state["max_attempts"] else "finalize"
        if review is None:
            return "retry" if state["attempt_index"] < state["max_attempts"] else "finalize"
        if review.verdict in {ReviewVerdict.APPROVE, ReviewVerdict.REVISE, ReviewVerdict.REJECT}:
            return "finalize"
        if state["attempt_index"] >= state["max_attempts"]:
            return "finalize"
        return "retry"

    graph.add_node("plan_reply", plan_reply)
    graph.add_node("review_reply", review_reply)
    graph.add_node("schedule_retry", schedule_retry)
    graph.add_node("finalize_decision", finalize_decision)

    graph.set_entry_point("plan_reply")
    graph.add_edge("plan_reply", "review_reply")
    graph.add_conditional_edges(
        "review_reply",
        route_after_review,
        {
            "retry": "schedule_retry",
            "finalize": "finalize_decision",
        },
    )
    graph.add_edge("schedule_retry", "plan_reply")
    graph.add_edge("finalize_decision", END)
    return graph.compile()
