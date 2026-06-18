from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class StrEnum(str, Enum):
    pass


class Priority(StrEnum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class TaskStatus(StrEnum):
    TODO = "todo"
    DOING = "doing"
    BLOCKED = "blocked"
    DONE = "done"


class IntentType(StrEnum):
    ASK_PROGRESS = "ask_progress"
    ASSIGN_NEW_TASK = "assign_new_task"
    ASK_ETA = "ask_eta"
    SMALL_TALK = "small_talk"
    UNKNOWN = "unknown"


class DecisionType(StrEnum):
    AUTO_REPLY = "auto_reply"
    DRAFT_ONLY = "draft_only"
    HUMAN_REQUIRED = "human_required"
    NO_ACTION = "no_action"


class ReviewVerdict(StrEnum):
    APPROVE = "approve"
    REVISE = "revise"
    HUMAN_REQUIRED = "human_required"
    REJECT = "reject"


class ConversationMessageSource(StrEnum):
    INBOUND = "inbound"
    AI_REPLY = "ai_reply"
    MANUAL_SELF = "manual_self"
    DRAFT_ONLY = "draft_only"


class ConversationTopicStatus(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"
    STALE = "stale"


class UserAvailabilityStatus(StrEnum):
    NORMAL = "normal"
    OFFLINE = "offline"
    UNAVAILABLE = "unavailable"


@dataclass
class ChatMessage:
    sender: str
    text: str
    is_from_self: bool = False
    timestamp_hint: str | None = None


@dataclass
class ConversationSnapshot:
    conversation_id: str
    conversation_name: str
    captured_at: datetime
    messages: list[ChatMessage] = field(default_factory=list)
    raw_text_nodes: list[str] = field(default_factory=list)
    current_chat_raw_text_nodes: list[str] = field(default_factory=list)


@dataclass
class ConversationPolicy:
    matched_whitelist_rule: str | None = None
    matched_blacklist_rule: str | None = None
    auto_send_allowed: bool = False
    ai_reply_suffix: str = ""


@dataclass
class UserAvailabilityPolicy:
    """Current user availability policy injected as explicit runtime fact.

    这层的目标是把“当前人处于什么状态”从 prompt 猜测里拿出来，
    变成结构化事实。后续无论是下班、临时忙碌、请假，还是别的状态，
    都统一由这份 policy 驱动回复和任务分流。
    """

    status: UserAvailabilityStatus = UserAvailabilityStatus.NORMAL
    reason: str = ""
    allow_task_linkage: bool = True
    prefer_realtime_handoff_when_uncertain: bool = False
    contact_hint: str = ""


@dataclass
class ConversationContext:
    conversation_name: str
    captured_at: datetime
    # 本轮新增的对方消息。Agent 的主要决策对象就是这一批消息。
    new_messages: list[ChatMessage] = field(default_factory=list)
    # 当前会话的近窗口消息，用于让 LLM 快速理解“最近在聊什么”。
    recent_messages: list[ChatMessage] = field(default_factory=list)
    # 近窗口中的对方消息切片，便于单独观察“对方最近连续说了什么”。
    recent_inbound_messages: list[ChatMessage] = field(default_factory=list)
    # 近窗口中的我方消息切片，包含人工和 AI 两类回复。
    recent_self_messages: list[ChatMessage] = field(default_factory=list)
    # 近窗口中的 AI 自动回复。当前通过统一后缀识别，后续可切到更稳定的消息表字段。
    recent_ai_messages: list[ChatMessage] = field(default_factory=list)
    # 近窗口中的人工发送消息。它和 recent_ai_messages 拆开后，LLM 更容易判断人工是否已介入。
    recent_manual_self_messages: list[ChatMessage] = field(default_factory=list)
    active_topic_summary: "ConversationTopicSummary | None" = None
    related_topic_summaries: list["ConversationTopicSummary"] = field(default_factory=list)
    tool_results: dict[str, Any] = field(default_factory=dict)
    related_tasks: list["TaskRecord"] = field(default_factory=list)
    # 长期摘要入口。当前先预留字符串字段，后续可接入独立摘要表/记忆层。
    conversation_summary: str = ""
    latest_cursor: "ConversationCursor | None" = None
    policy: ConversationPolicy = field(default_factory=ConversationPolicy)
    user_availability: UserAvailabilityPolicy = field(default_factory=UserAvailabilityPolicy)

    @property
    def latest_text(self) -> str:
        return "\n".join(
            self._format_message(message)
            for message in self.new_messages
            if message.text.strip()
        ).strip()

    @property
    def recent_history_text(self) -> str:
        return "\n".join(
            self._format_message(message)
            for message in self.recent_messages
            if message.text.strip()
        ).strip()

    @staticmethod
    def _format_message(message: ChatMessage) -> str:
        sender = message.sender.strip() or ("self" if message.is_from_self else "unknown_sender")
        return f"{sender}: {message.text.strip()}"


@dataclass
class ConversationCursor:
    conversation_name: str
    last_message_fingerprint: str
    last_message_sender: str = ""
    last_message_timestamp_hint: str | None = None
    last_message_text: str = ""
    updated_at: str | None = None


@dataclass
class InboundMessageRecord:
    conversation_name: str
    message_fingerprint: str
    sender: str
    timestamp_hint: str | None = None
    message_text: str = ""
    captured_at: str | None = None


@dataclass
class ConversationMessageRecord:
    conversation_name: str
    message_fingerprint: str
    source: ConversationMessageSource
    sender: str
    is_from_self: bool = False
    timestamp_hint: str | None = None
    message_text: str = ""
    created_at: str | None = None


@dataclass
class ConversationTopicSummary:
    id: int | None
    conversation_name: str
    topic_id: str
    topic_title: str
    summary: str
    key_points: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    participants: list[str] = field(default_factory=list)
    status: ConversationTopicStatus = ConversationTopicStatus.ACTIVE
    started_at: str | None = None
    last_active_at: str | None = None
    source_message_start_fingerprint: str | None = None
    source_message_end_fingerprint: str | None = None
    updated_at: str | None = None


@dataclass
class UnreadMessageView:
    conversation_name: str
    message_fingerprint: str
    sender: str
    timestamp_hint: str | None = None
    message_text: str = ""
    captured_at: str | None = None
    processed: bool = False
    processed_at: str | None = None


@dataclass
class TaskRecord:
    id: int | None
    title: str
    requester: str
    priority: Priority
    status: TaskStatus
    progress: str = ""
    due_at: str | None = None
    blocking_reason: str = ""
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class IntentResult:
    intent: IntentType
    confidence: float
    summary: str
    suggested_decision_type: DecisionType | None = None
    matched_task_id: int | None = None
    matched_task_title: str | None = None
    extracted_task_title: str | None = None
    suggested_priority: Priority | None = None


@dataclass
class ConversationUnderstandingResult:
    intent: IntentResult
    suggested_decision_type: DecisionType
    should_reply: bool = True
    needs_task_linkage: bool = False
    can_answer_confidently: bool = True
    should_handoff_realtime: bool = False
    reasoning: str = ""


@dataclass
class TaskUpdatePlan:
    action: str = "none"
    task_id: int | None = None
    title: str | None = None
    requester: str | None = None
    priority: Priority | None = None
    status: TaskStatus | None = None
    progress: str | None = None
    due_at: str | None = None
    blocking_reason: str | None = None
    summary: str | None = None


@dataclass
class TaskToolCall:
    tool_name: str = "none"
    tool_input: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolRequestPlan:
    # Agent 在正式生成回复前，可以先做一次轻量规划：
    # 判断当前基础上下文是否足够，以及是否需要额外查询某些读取型 tool。
    need_more_context: bool = False
    requested_tools: list[str] = field(default_factory=list)
    reason: str = ""


@dataclass
class AgentDraft:
    understanding: ConversationUnderstandingResult | None
    intent: IntentResult
    decision_type: DecisionType
    understanding_alignment: str = "no_understanding"
    understanding_override_reason: str | None = None
    reply: str | None = None
    task_update: TaskUpdatePlan = field(default_factory=TaskUpdatePlan)
    task_tool_call: TaskToolCall = field(default_factory=TaskToolCall)
    agent_summary: str = ""


@dataclass
class ReplyDecision:
    decision_type: DecisionType
    reason: str
    reply: str | None = None
    intent: IntentResult | None = None
    user_availability_status: UserAvailabilityStatus | None = None
    task_update: TaskUpdatePlan = field(default_factory=TaskUpdatePlan)
    task_tool_call: TaskToolCall = field(default_factory=TaskToolCall)
    generation_attempts: int = 0
    review_verdict: ReviewVerdict | None = None
    review_reason: str | None = None
    review_risk_labels: list[str] = field(default_factory=list)


@dataclass
class AutomationRunResult:
    conversation_name: str
    latest_message: str
    skipped: bool
    reason: str
    latest_messages: list[ChatMessage] = field(default_factory=list)
    duplicate_messages_skipped: int = 0
    decision_type: DecisionType | None = None
    reply: str | None = None
    auto_replied: bool = False
    task_created_id: int | None = None
    task_update_action: str | None = None
    generation_attempts: int = 0
    review_verdict: ReviewVerdict | None = None
    review_reason: str | None = None
    review_risk_labels: list[str] = field(default_factory=list)
    delivery_status: str | None = None
    delivery_reason: str | None = None
    matched_whitelist_rule: str | None = None
    opened_unread_conversation: bool = False


@dataclass
class AutomationLoopResult:
    status: str
    reason: str
    iterations: int = 0
    processed_conversations: list[str] = field(default_factory=list)
    run_results: list[AutomationRunResult] = field(default_factory=list)
    failure_count: int = 0
    failure_reasons: list[str] = field(default_factory=list)
    idle_waits: list[int] = field(default_factory=list)


def to_pretty_dict(value: Any) -> Any:
    if hasattr(value, "__dataclass_fields__"):
        return {key: to_pretty_dict(val) for key, val in asdict(value).items()}
    if isinstance(value, list):
        return [to_pretty_dict(item) for item in value]
    if isinstance(value, dict):
        return {key: to_pretty_dict(val) for key, val in value.items()}
    return value
