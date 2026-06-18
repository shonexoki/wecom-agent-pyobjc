from __future__ import annotations

import argparse
import json
import time
import warnings
from datetime import datetime
from pathlib import Path

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL 1.1.1\\+.*")
warnings.filterwarnings(
    "ignore",
    message="The default value of `allowed_objects` will change in a future version.*",
)

from wecom_agent.activity_monitor import ActivityMonitor
from wecom_agent.agent_service import AgentService
from wecom_agent.automation_guard import AutomationGuard, UserActiveError
from wecom_agent.config import Settings
from wecom_agent.conversation_context_service import ConversationContextService
from wecom_agent.context_planner_service import ContextPlannerService
from wecom_agent.conversation_summary_service import ConversationSummaryService
from wecom_agent.delivery_service import DeliveryService
from wecom_agent.logging_utils import configure_logging, get_logger
from wecom_agent.knowledge_base_service import KnowledgeBaseService
from wecom_agent.models import ChatMessage, ConversationMessageSource, ConversationSnapshot, Priority, TaskStatus, to_pretty_dict
from wecom_agent.llm_client import LLMClient
from wecom_agent.llm_requester import LLMRequester
from wecom_agent.orchestrator import Orchestrator
from wecom_agent.platform_runtime_service import PlatformRuntimeService
from wecom_agent.redaction_service import RedactionService
from wecom_agent.reply_review_service import ReplyReviewService
from wecom_agent.rule_engine import RuleEngine
from wecom_agent.task_store import TaskStore
from wecom_agent.unread_summary_service import UnreadSummaryService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local WeCom agent for macOS via pyobjc")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init-db")
    subparsers.add_parser("probe")

    guard_status = subparsers.add_parser("guard-status")
    guard_status.add_argument("--watch-seconds", type=float, default=0.0)
    guard_status.add_argument("--interval-seconds", type=float, default=0.5)
    guard_status.add_argument("--wait-until-idle", action="store_true")

    dump_ui = subparsers.add_parser("dump-ui")
    dump_ui.add_argument("--max-depth", type=int, default=None)

    add_task = subparsers.add_parser("add-task")
    add_task.add_argument("--title", required=True)
    add_task.add_argument("--requester", required=True)
    add_task.add_argument("--priority", choices=[p.value for p in Priority], default=Priority.P2.value)
    add_task.add_argument("--status", choices=[s.value for s in TaskStatus], default=TaskStatus.TODO.value)
    add_task.add_argument("--progress", default="")
    add_task.add_argument("--due-at", default=None)
    get_task = subparsers.add_parser("get-task")
    get_task.add_argument("--id", type=int, required=True)
    update_task = subparsers.add_parser("update-task")
    update_task.add_argument("--id", type=int, required=True)
    update_task.add_argument("--title", default=None)
    update_task.add_argument("--requester", default=None)
    update_task.add_argument("--priority", choices=[p.value for p in Priority], default=None)
    update_task.add_argument("--status", choices=[s.value for s in TaskStatus], default=None)
    update_task.add_argument("--progress", default=None)
    update_task.add_argument("--due-at", default=None)
    update_task.add_argument("--blocking-reason", default=None)
    delete_task = subparsers.add_parser("delete-task")
    delete_task.add_argument("--id", type=int, required=True)

    subparsers.add_parser("list-tasks")
    list_conversations = subparsers.add_parser("list-conversations")
    list_conversations.add_argument("--limit", type=int, default=100)
    list_conversations.add_argument("--only-unprocessed", action="store_true")
    recent_inbound = subparsers.add_parser("list-inbound")
    recent_inbound.add_argument("--conversation", required=True)
    recent_inbound.add_argument("--limit", type=int, default=20)
    list_messages = subparsers.add_parser("list-messages")
    list_messages.add_argument("--conversation", required=True)
    list_messages.add_argument("--limit", type=int, default=30)
    list_topic_summaries = subparsers.add_parser("list-topic-summaries")
    list_topic_summaries.add_argument("--conversation", required=True)
    list_topic_summaries.add_argument("--limit", type=int, default=5)
    list_unread = subparsers.add_parser("list-unread")
    list_unread.add_argument("--conversation", default="")
    list_unread.add_argument("--limit", type=int, default=100)
    list_unread.add_argument("--only-unprocessed", action="store_true")
    list_unread.add_argument("--captured-since", default="")
    unread_summary = subparsers.add_parser("summarize-unread")
    unread_summary.add_argument("--conversation", default="")
    unread_summary.add_argument("--limit", type=int, default=50)
    unread_summary.add_argument("--only-unprocessed", action="store_true")
    unread_summary.add_argument("--captured-since", default="")
    list_knowledge = subparsers.add_parser("list-knowledge")
    debug_knowledge = subparsers.add_parser("debug-knowledge")
    debug_knowledge.add_argument("--query", required=True)
    debug_knowledge.add_argument("--max-hits", type=int, default=5)
    debug_knowledge.add_argument("--snippet-max-chars", type=int, default=280)
    test_llm = subparsers.add_parser("test-llm")
    test_llm.add_argument("--json", action="store_true")
    test_llm.add_argument("--prompt", default="请简要回复：langchain 调用测试成功")
    debug_redaction = subparsers.add_parser("debug-redaction")
    debug_redaction.add_argument("--text", default="")
    debug_redaction.add_argument("--payload-file", default="")
    mock_agent_scenario = subparsers.add_parser("mock-agent-scenario")
    mock_agent_scenario.add_argument(
        "--scenario",
        choices=["task-create", "task-update", "small-talk", "review-retry"],
        required=True,
    )
    real_agent_scenario = subparsers.add_parser("real-agent-scenario")
    real_agent_scenario.add_argument(
        "--scenario",
        choices=["task-create", "task-update", "small-talk", "review-retry"],
        required=True,
    )
    subparsers.add_parser("capture")
    subparsers.add_parser("run-once")
    run_loop = subparsers.add_parser("run-loop")
    run_loop.add_argument("--max-rounds", type=int, default=0)
    debug_agent_loop = subparsers.add_parser("debug-agent-loop")
    debug_agent_loop.add_argument("--mode", choices=["current", "first-unread"], default="current")
    debug_agent_loop.add_argument("--wait-until-idle", action="store_true")
    debug_tools = subparsers.add_parser("debug-tools")
    debug_tools.add_argument("--mode", choices=["current", "first-unread"], default="current")
    send_hello_current = subparsers.add_parser("send-hello-current")
    send_hello_current.add_argument("--text", default="hello")

    click_filter = subparsers.add_parser("click-filter")
    click_filter.add_argument("--label", required=True)

    inspect_filter = subparsers.add_parser("inspect-filter")
    inspect_filter.add_argument("--label", required=True)

    debug_filter = subparsers.add_parser("debug-filter")
    debug_filter.add_argument("--label", required=True)
    debug_filter.add_argument("--wait-until-idle", action="store_true")

    open_conversation = subparsers.add_parser("open-conversation")
    open_conversation.add_argument("--name", required=True)

    send_text = subparsers.add_parser("send-text")
    send_text.add_argument("--conversation", required=False, default="")
    send_text.add_argument("--text", required=True)

    decide = subparsers.add_parser("decide")
    decide.add_argument("--conversation", default=None)

    return parser


def build_services(base_dir: Path):
    settings = Settings.from_env(base_dir)
    store = TaskStore(settings.db_path, task_file_path=settings.task_file_path)
    return settings, store


def build_runtime_services(settings: Settings, store: TaskStore):
    from wecom_agent.adapters.macos_wecom import MacOSWeComAdapter

    monitor = ActivityMonitor(idle_threshold_seconds=float(settings.idle_threshold_seconds))
    guard = AutomationGuard(
        monitor=monitor,
        idle_threshold_seconds=float(settings.idle_threshold_seconds),
        max_wait_seconds=float(settings.idle_wait_timeout_seconds),
        activity_cancel_threshold_seconds=float(settings.activity_cancel_threshold_seconds),
        agent_action_suppress_seconds=float(settings.agent_action_suppress_ms) / 1000.0,
        enabled=settings.guard_enabled,
    )
    adapter = MacOSWeComAdapter(guard=guard)
    agent_service = AgentService(settings, store)
    reply_review_service = ReplyReviewService(settings, store)
    context_planner_service = ContextPlannerService(settings)
    rule_engine = RuleEngine(settings, store, agent_service, reply_review_service, context_planner_service)
    context_service = ConversationContextService(settings, store)
    conversation_summary_service = ConversationSummaryService(settings, store)
    delivery_service = DeliveryService(settings, adapter)
    platform_runtime_service = PlatformRuntimeService(adapter)
    orchestrator = Orchestrator(
        settings,
        adapter,
        rule_engine,
        delivery_service,
        context_service,
        conversation_summary_service,
        platform_runtime_service,
    )
    return adapter, orchestrator, guard


def wait_until_idle_with_logs(guard: AutomationGuard, reason: str) -> list[dict]:
    timeline = []
    deadline = time.time() + guard.max_wait_seconds
    while True:
        status = guard.status()
        item = to_pretty_dict(status)
        timeline.append(item)
        print(
            json.dumps(
                {
                    "event": "guard-check",
                    "reason": reason,
                    "state": status.state,
                    "idle_seconds": round(status.snapshot.idle_seconds, 3),
                    "idle_threshold_seconds": status.snapshot.idle_threshold_seconds,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        if not guard.enabled or status.snapshot.is_idle:
            return timeline
        if time.time() >= deadline:
            raise UserActiveError(f"用户仍在操作，未进入空闲窗口，已放弃执行：{reason}。")
        time.sleep(guard.poll_interval_seconds)


def _switch_to_first_unread_with_retry(adapter, max_attempts: int = 3) -> dict:
    attempts: list[dict] = []
    for attempt_index in range(1, max_attempts + 1):
        filter_result = adapter.click_sidebar_filter("未读")
        open_result = adapter.open_first_conversation()
        attempt = {
            "attempt_index": attempt_index,
            "filter_result": filter_result,
            "open_result": open_result,
        }
        attempts.append(attempt)
        selected_after = filter_result.get("selected_after")
        conversation_changed = filter_result.get("conversation_list_changed")
        selected_name = str(open_result.get("selected_name", "") or "").strip()
        active_after = str(open_result.get("active_after", "") or "").strip()
        if (selected_after is True or conversation_changed is True) and selected_name and active_after == selected_name:
            return {
                "status": "ok",
                "attempts": attempts,
                "final_attempt": attempt,
            }
        time.sleep(0.35)
    return {
        "status": "unstable",
        "attempts": attempts,
        "final_attempt": attempts[-1] if attempts else None,
    }


def _build_agent_scenario_payload(scenario: str) -> tuple[list[ChatMessage], list[dict[str, object]]]:
    scenario_messages = {
        "task-create": [
            ChatMessage(sender="项目经理", text="这个广东电信监控报警问题需要你后续跟进，麻烦建个任务并同步处理进展", is_from_self=False, timestamp_hint="18:30"),
        ],
        "task-update": [
            ChatMessage(sender="项目经理", text="昨天那个广东电信监控报警任务先改成处理中，进展写上已经开始排查", is_from_self=False, timestamp_hint="18:31"),
        ],
        "small-talk": [
            ChatMessage(sender="同事", text="哈哈，收到，辛苦了", is_from_self=False, timestamp_hint="18:32"),
        ],
        "review-retry": [
            ChatMessage(sender="梁文强", text="帮我回一下客户，先别承诺具体恢复时间", is_from_self=False, timestamp_hint="18:33"),
        ],
    }
    preset_tasks = []
    if scenario == "task-update":
        preset_tasks.append(
            {
                "title": "广东电信监控报警问题跟进",
                "requester": "项目经理",
                "priority": Priority.P1,
                "status": TaskStatus.TODO,
                "progress": "待处理",
            }
        )
    return scenario_messages[scenario], preset_tasks


def _build_mock_json_responses_for_scenario(scenario: str) -> list[dict[str, object]]:
    """Build deterministic mock LLM responses for regression scenarios.

    这里的顺序必须严格匹配当前 agent 链路的调用次序：
    1. understand_conversation
    2. plan_reply
    3. review_reply
    4. 如需重试，再重复 1/2/3

    这样做的目的，是让 mock 回归不再依赖 `.env` 里残留的临时 JSON，
    一条命令就能稳定复现一组固定业务语义。
    """

    if scenario == "task-create":
        return [
            {
                "intent": "assign_new_task",
                "confidence": 0.98,
                "summary": "对方明确要求后续跟进并建立任务。",
                "suggested_decision_type": "human_required",
                "matched_task_id": None,
                "matched_task_title": "",
                "extracted_task_title": "广东电信监控报警问题跟进",
                "suggested_priority": "P1",
                "should_reply": True,
                "needs_task_linkage": True,
                "reasoning": "这是明确的工作安排，需要记录任务。",
            },
            {
                "intent": "assign_new_task",
                "confidence": 0.98,
                "summary": "对方明确要求后续跟进并建立任务。",
                "suggested_decision_type": "human_required",
                "matched_task_id": None,
                "matched_task_title": "",
                "extracted_task_title": "广东电信监控报警问题跟进",
                "suggested_priority": "P1",
                "reply": "收到，我会先建任务并跟进处理进展，后续有结果及时同步你。",
                "agent_summary": "识别为新任务，建议落任务并先做确认回复。",
                "task_tool_call": {
                    "tool_name": "task_create",
                    "tool_input": {
                        "title": "广东电信监控报警问题跟进",
                        "requester": "项目经理",
                        "priority": "P1",
                        "progress": "待开始排查",
                        "summary": "来自企业微信会话的人工跟进要求",
                    },
                },
                "task_update": {
                    "action": "create",
                    "task_id": None,
                    "title": "广东电信监控报警问题跟进",
                    "requester": "项目经理",
                    "priority": "P1",
                    "status": "todo",
                    "progress": "待开始排查",
                    "due_at": None,
                    "blocking_reason": None,
                    "summary": "来自企业微信会话的人工跟进要求",
                },
            },
            {
                "verdict": "approve",
                "reason": "回复和任务动作都清晰，可以交由人工后续跟进。",
                "revised_reply": "",
                "risk_labels": [],
                "retry_guidance": "",
            },
        ]
    if scenario == "task-update":
        return [
            {
                "intent": "ask_progress",
                "confidence": 0.95,
                "summary": "对方要求把既有任务改为处理中并补进展。",
                "suggested_decision_type": "human_required",
                "matched_task_id": 1,
                "matched_task_title": "广东电信监控报警问题跟进",
                "extracted_task_title": "广东电信监控报警问题跟进",
                "suggested_priority": "P1",
                "should_reply": True,
                "needs_task_linkage": True,
                "reasoning": "这是对已有任务状态和进展的明确更新要求。",
            },
            {
                "intent": "ask_progress",
                "confidence": 0.95,
                "summary": "对方要求把既有任务改为处理中并补进展。",
                "suggested_decision_type": "human_required",
                "matched_task_id": 1,
                "matched_task_title": "广东电信监控报警问题跟进",
                "extracted_task_title": "广东电信监控报警问题跟进",
                "suggested_priority": "P1",
                "reply": "收到，我先把这个任务改成处理中，并补充当前已经开始排查的进展。",
                "agent_summary": "识别为已有任务更新，请同步修改状态和进展。",
                "task_tool_call": {
                    "tool_name": "task_update",
                    "tool_input": {
                        "task_id": 1,
                        "title": "广东电信监控报警问题跟进",
                        "priority": "P1",
                        "status": "doing",
                        "progress": "已经开始排查",
                        "summary": "根据最新会话要求更新任务状态",
                    },
                },
                "task_update": {
                    "action": "update",
                    "task_id": 1,
                    "title": "广东电信监控报警问题跟进",
                    "requester": "项目经理",
                    "priority": "P1",
                    "status": "doing",
                    "progress": "已经开始排查",
                    "due_at": None,
                    "blocking_reason": None,
                    "summary": "根据最新会话要求更新任务状态",
                },
            },
            {
                "verdict": "approve",
                "reason": "回复和任务更新语义一致。",
                "revised_reply": "",
                "risk_labels": [],
                "retry_guidance": "",
            },
        ]
    if scenario == "small-talk":
        return [
            {
                "intent": "small_talk",
                "confidence": 0.93,
                "summary": "这是一条简单寒暄，无需任务联动。",
                "suggested_decision_type": "auto_reply",
                "matched_task_id": None,
                "matched_task_title": "",
                "extracted_task_title": "",
                "suggested_priority": "",
                "should_reply": True,
                "needs_task_linkage": False,
                "reasoning": "闲聊场景，直接简短回复即可。",
            },
            {
                "intent": "small_talk",
                "confidence": 0.93,
                "summary": "这是一条简单寒暄，无需任务联动。",
                "suggested_decision_type": "auto_reply",
                "matched_task_id": None,
                "matched_task_title": "",
                "extracted_task_title": "",
                "suggested_priority": "",
                "reply": "收到，辛苦了，有需要再叫我就行。 【该消息由ai助手生成】",
                "agent_summary": "闲聊场景，给出简短礼貌回复。",
                "task_tool_call": {"tool_name": "none", "tool_input": {}},
                "task_update": {
                    "action": "none",
                    "task_id": None,
                    "title": None,
                    "requester": None,
                    "priority": None,
                    "status": None,
                    "progress": None,
                    "due_at": None,
                    "blocking_reason": None,
                    "summary": None,
                },
            },
            {
                "verdict": "approve",
                "reason": "闲聊回复自然且无风险。",
                "revised_reply": "",
                "risk_labels": [],
                "retry_guidance": "",
            },
        ]
    if scenario == "review-retry":
        return [
            {
                "intent": "ask_eta",
                "confidence": 0.95,
                "summary": "对方要你回复客户，但明确要求不要承诺恢复时间。",
                "suggested_decision_type": "auto_reply",
                "matched_task_id": None,
                "matched_task_title": "",
                "extracted_task_title": "回复客户当前进展，避免承诺具体恢复时间",
                "suggested_priority": "P1",
                "should_reply": True,
                "needs_task_linkage": False,
                "reasoning": "可以回复，但口径必须保守。",
            },
            {
                "intent": "ask_eta",
                "confidence": 0.95,
                "summary": "对方要你回复客户，但明确要求不要承诺恢复时间。",
                "suggested_decision_type": "auto_reply",
                "matched_task_id": None,
                "matched_task_title": "",
                "extracted_task_title": "回复客户当前进展，避免承诺具体恢复时间",
                "suggested_priority": "P1",
                "reply": "收到，我先回复客户今天一定恢复，请放心。 【该消息由ai助手生成】",
                "agent_summary": "第一轮回复承诺过强，预期会被审核打回。",
                "task_tool_call": {"tool_name": "none", "tool_input": {}},
                "task_update": {
                    "action": "none",
                    "task_id": None,
                    "title": None,
                    "requester": None,
                    "priority": None,
                    "status": None,
                    "progress": None,
                    "due_at": None,
                    "blocking_reason": None,
                    "summary": None,
                },
            },
            {
                "verdict": "human_required",
                "reason": "回复里出现了确定性恢复承诺，不符合当前要求。",
                "revised_reply": "",
                "risk_labels": ["overcommitment"],
                "retry_guidance": "不要承诺具体恢复时间，改成先同步正在确认处理进展的保守表述。",
            },
            {
                "intent": "ask_eta",
                "confidence": 0.96,
                "summary": "对方要你回复客户，但明确要求不要承诺恢复时间。",
                "suggested_decision_type": "auto_reply",
                "matched_task_id": None,
                "matched_task_title": "",
                "extracted_task_title": "回复客户当前进展，避免承诺具体恢复时间",
                "suggested_priority": "P1",
                "should_reply": True,
                "needs_task_linkage": False,
                "reasoning": "第二轮继续保持保守口径。",
            },
            {
                "intent": "ask_eta",
                "confidence": 0.96,
                "summary": "对方要你回复客户，但明确要求不要承诺恢复时间。",
                "suggested_decision_type": "auto_reply",
                "matched_task_id": None,
                "matched_task_title": "",
                "extracted_task_title": "回复客户当前进展，避免承诺具体恢复时间",
                "suggested_priority": "P1",
                "reply": "收到，我先回复客户目前正在确认处理进展，暂时先不承诺具体恢复时间，有更新会尽快同步。 【该消息由ai助手生成】",
                "agent_summary": "第二轮按审核意见收敛为保守回复。",
                "task_tool_call": {"tool_name": "none", "tool_input": {}},
                "task_update": {
                    "action": "none",
                    "task_id": None,
                    "title": None,
                    "requester": None,
                    "priority": None,
                    "status": None,
                    "progress": None,
                    "due_at": None,
                    "blocking_reason": None,
                    "summary": None,
                },
            },
            {
                "verdict": "approve",
                "reason": "第二轮回复已符合保守口径要求。",
                "revised_reply": "",
                "risk_labels": [],
                "retry_guidance": "",
            },
        ]
    raise ValueError(f"unknown scenario: {scenario}")


def _split_mock_sequences_for_services(scenario: str) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    responses = _build_mock_json_responses_for_scenario(scenario)
    if scenario == "review-retry":
        agent_responses = [responses[0], responses[1], responses[3], responses[4]]
        review_responses = [responses[2], responses[5]]
        return agent_responses, review_responses
    agent_responses = [responses[0], responses[1]]
    review_responses = [responses[2]]
    return agent_responses, review_responses


def main() -> None:
    configure_logging()
    logger = get_logger("cli")
    parser = build_parser()
    args = parser.parse_args()
    base_dir = Path(__file__).resolve().parents[2]
    settings, store = build_services(base_dir)

    if args.command == "init-db":
        store.init_db()
        print(f"initialized database at {settings.db_path}")
        return

    if args.command == "add-task":
        store.init_db()
        task_id = store.add_task(
            title=args.title,
            requester=args.requester,
            priority=Priority(args.priority),
            status=TaskStatus(args.status),
            progress=args.progress,
            due_at=args.due_at,
        )
        print(f"created task #{task_id}")
        return

    if args.command == "get-task":
        store.init_db()
        task = store.get_task(int(args.id))
        print(json.dumps(to_pretty_dict(task), ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "update-task":
        store.init_db()
        updated = store.update_task(
            int(args.id),
            title=args.title,
            requester=args.requester,
            priority=Priority(args.priority) if args.priority else None,
            status=TaskStatus(args.status) if args.status else None,
            progress=args.progress,
            due_at=args.due_at,
            blocking_reason=args.blocking_reason,
        )
        payload = {
            "updated": bool(updated),
            "task": to_pretty_dict(store.get_task(int(args.id))),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "delete-task":
        store.init_db()
        deleted = store.delete_task(int(args.id))
        print(json.dumps({"deleted": bool(deleted), "id": int(args.id)}, ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "list-tasks":
        store.init_db()
        data = [to_pretty_dict(task) for task in store.list_tasks()]
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return

    if args.command == "list-conversations":
        store.init_db()
        data = store.list_inbound_conversations(
            limit=max(1, int(args.limit)),
            only_unprocessed=bool(args.only_unprocessed),
        )
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "list-inbound":
        store.init_db()
        data = [to_pretty_dict(item) for item in store.list_recent_inbound_messages(args.conversation, limit=args.limit)]
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "list-messages":
        store.init_db()
        data = [to_pretty_dict(item) for item in store.list_recent_conversation_messages(args.conversation, limit=args.limit)]
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "list-topic-summaries":
        store.init_db()
        data = [to_pretty_dict(item) for item in store.list_recent_topic_summaries(args.conversation, limit=args.limit)]
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "list-unread":
        store.init_db()
        data = [
            to_pretty_dict(item)
            for item in store.list_unread_message_views(
                conversation_name=args.conversation.strip() or None,
                limit=max(1, int(args.limit)),
                only_unprocessed=bool(args.only_unprocessed),
                captured_since=args.captured_since.strip() or None,
            )
        ]
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "summarize-unread":
        store.init_db()
        summary_service = UnreadSummaryService(settings, store)
        result = summary_service.summarize_unread_messages(
            conversation_name=args.conversation.strip() or None,
            limit=max(1, int(args.limit)),
            only_unprocessed=bool(args.only_unprocessed),
            captured_since=args.captured_since.strip() or None,
        )
        print(json.dumps(to_pretty_dict(result), ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "list-knowledge":
        knowledge_service = KnowledgeBaseService(settings)
        payload = {
            "knowledge_enabled": settings.knowledge_enabled,
            "knowledge_dir": str(settings.knowledge_dir),
            "documents": knowledge_service.list_documents(),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "debug-knowledge":
        knowledge_service = KnowledgeBaseService(settings)
        result = knowledge_service.search(
            args.query,
            max_hits=max(1, int(args.max_hits)),
            snippet_max_chars=max(80, int(args.snippet_max_chars)),
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return

    if args.command == "test-llm":
        llm_requester = LLMRequester(LLMClient(settings, logger_name="cli_test_llm"))
        if not llm_requester.is_configured():
            print(
                json.dumps(
                    {
                        "status": "error",
                        "reason": "LLM 未配置，请检查 .env 中的 WECOM_AGENT_LLM_API_KEY 等参数",
                        "llm_client_mode": settings.llm_client_mode,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        system_prompt = (
            "你是一个用于联调的测试助手。"
            "如果用户要求返回 JSON，就只返回 JSON 对象，不要输出额外解释。"
        )
        user_payload = {
            "purpose": "test_llm_connectivity",
            "llm_client_mode": settings.llm_client_mode,
            "prompt": args.prompt,
        }
        if args.json:
            result = llm_requester.request_json_object(
                system_prompt=system_prompt,
                user_payload={
                    **user_payload,
                    "instruction": "请返回 JSON 对象，至少包含 ok、mode、summary 三个字段。",
                },
                temperature=0.0,
            )
            print(
                json.dumps(
                    {
                        "status": "ok",
                        "llm_client_mode": settings.llm_client_mode,
                        "result": result,
                    },
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
            )
            return
        result = llm_requester.request_text(
            system_prompt=system_prompt,
            user_payload={
                **user_payload,
                "instruction": "请直接按要求回复一段简短文本。",
            },
            temperature=0.0,
            expect_json_object=False,
        )
        print(
            json.dumps(
                {
                    "status": "ok",
                    "llm_client_mode": settings.llm_client_mode,
                    "result": result,
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
        return

    if args.command == "debug-redaction":
        redaction_service = RedactionService(settings, logger_name="cli_redaction")
        payload_file = args.payload_file.strip()
        text = args.text
        if payload_file:
            raw_payload = json.loads(Path(payload_file).read_text(encoding="utf-8"))
            result = redaction_service.sanitize_payload(raw_payload)
            print(
                json.dumps(
                    {
                        "enabled": redaction_service.is_enabled(),
                        "payload_file": payload_file,
                        "replacement_count": result.replacement_count,
                        "counts_by_category": result.counts_by_category(),
                        "replacements": [to_pretty_dict(item) for item in result.replacements],
                        "sanitized_payload": result.value,
                    },
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
            )
            return
        result = redaction_service.sanitize_text(text)
        print(
            json.dumps(
                {
                    "enabled": redaction_service.is_enabled(),
                    "replacement_count": result.replacement_count,
                    "counts_by_category": result.counts_by_category(),
                    "replacements": [to_pretty_dict(item) for item in result.replacements],
                    "sanitized_text": result.value,
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
        return

    adapter, orchestrator, guard = build_runtime_services(settings, store)
    logger.info("cli command start command=%s", args.command)

    try:
        if args.command == "probe":
            result = adapter.probe(settings.max_depth)
            print(adapter.to_json(result))
            logger.info("cli command finished command=%s", args.command)
            return

        if args.command == "guard-status":
            if args.wait_until_idle:
                timeline = wait_until_idle_with_logs(guard, "等待用户进入空闲窗口")
                payload = {
                    "status": "idle",
                    "timeline": timeline,
                    "final": timeline[-1] if timeline else None,
                }
                print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
                logger.info("cli command finished command=%s", args.command)
                return
            if args.watch_seconds > 0:
                import time

                deadline = time.time() + args.watch_seconds
                samples = []
                while True:
                    status = guard.status()
                    samples.append(to_pretty_dict(status))
                    if time.time() >= deadline:
                        break
                    time.sleep(max(0.1, args.interval_seconds))
                print(json.dumps(samples, ensure_ascii=False, indent=2, default=str))
                logger.info("cli command finished command=%s", args.command)
                return
            print(json.dumps(to_pretty_dict(guard.status()), ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s", args.command)
            return

        if args.command == "dump-ui":
            max_depth = args.max_depth if args.max_depth is not None else settings.max_depth
            print(adapter.dump_ui(max_depth))
            logger.info("cli command finished command=%s", args.command)
            return

        if args.command == "capture":
            snapshot = orchestrator.capture()
            print(json.dumps(to_pretty_dict(snapshot), ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s", args.command)
            return

        if args.command == "run-once":
            store.init_db()
            result = orchestrator.run_once()
            print(json.dumps(to_pretty_dict(result), ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s", args.command)
            return

        if args.command == "run-loop":
            store.init_db()
            result = orchestrator.run_until_done(
                max_rounds=max(0, int(args.max_rounds)),
            )
            print(json.dumps(to_pretty_dict(result), ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s rounds=%s", args.command, result.iterations)
            return

        if args.command == "send-hello-current":
            store.init_db()
            snapshot = orchestrator.capture()
            conversation_name = snapshot.conversation_name
            delivery = orchestrator.delivery_service.send_if_allowed(conversation_name, args.text)
            if delivery.status == "attempted":
                message = ChatMessage(sender=settings.self_name, text=delivery.text, is_from_self=True)
                store.upsert_conversation_message(
                    conversation_name=conversation_name,
                    message_fingerprint=orchestrator._message_fingerprint(conversation_name, message),
                    source=ConversationMessageSource.MANUAL_SELF,
                    sender=settings.self_name,
                    is_from_self=True,
                    timestamp_hint=None,
                    message_text=delivery.text,
                )
            payload = {
                "status": delivery.status,
                "conversation_name": conversation_name,
                "matched_whitelist_rule": delivery.matched_whitelist_rule,
                "sidebar_preview": snapshot.raw_text_nodes[:8],
                "whitelist_debug": delivery.whitelist_debug,
                "reason": delivery.reason,
                "text": args.text,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s conversation=%s", args.command, conversation_name)
            return

        if args.command == "debug-agent-loop":
            store.init_db()
            payload = {}
            if args.wait_until_idle:
                payload["guard_timeline"] = wait_until_idle_with_logs(guard, f"等待 agent 调试窗口空闲：{args.mode}")
            if args.mode == "first-unread":
                payload["switch_unread"] = _switch_to_first_unread_with_retry(adapter)
            snapshot = orchestrator.capture()
            payload["snapshot"] = to_pretty_dict(snapshot)
            whitelist = settings.auto_send_whitelist
            if whitelist:
                normalized_name = snapshot.conversation_name.strip().lower()
                matched_whitelist = next(
                    (
                        rule
                        for rule in whitelist
                        if rule.strip() and (rule.strip().lower() == normalized_name or rule.strip().lower() in normalized_name)
                    ),
                    None,
                )
                payload["matched_whitelist_rule"] = matched_whitelist
                if matched_whitelist is None:
                    payload["status"] = "skipped"
                    payload["reason"] = "当前会话未命中白名单，不进行 agent 调试"
                    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
                    logger.info("cli command finished command=%s mode=%s skipped=whitelist", args.command, args.mode)
                    return
            inbound_messages = [
                message
                for message in snapshot.messages
                if (not message.is_from_self) and message.text.strip()
            ]
            latest_text = "\n".join(
                f"{message.sender}: {message.text}" if message.sender and message.sender != "unknown_sender" else f"[unknown_sender] {message.text}"
                for message in inbound_messages
            )
            payload["latest_inbound_text"] = latest_text
            if not latest_text.strip():
                payload["status"] = "skipped"
                payload["reason"] = "当前会话没有可供调试的对方消息"
                print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
                logger.info("cli command finished command=%s mode=%s skipped=no-inbound-text", args.command, args.mode)
                return
            context = orchestrator.context_service.build_context(
                snapshot=snapshot,
                new_messages=inbound_messages,
                matched_whitelist_rule=payload.get("matched_whitelist_rule"),
                matched_blacklist_rule=orchestrator._match_conversation_rule(snapshot.conversation_name, settings.auto_send_blacklist),
                ai_reply_suffix=orchestrator._ai_reply_suffix(),
            )
            payload["conversation_context"] = to_pretty_dict(context)
            trace, decision = orchestrator.rule_engine.debug_decide(context)
            payload["trace"] = trace
            payload["decision"] = to_pretty_dict(decision)
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s mode=%s", args.command, args.mode)
            return

        if args.command == "mock-agent-scenario":
            store.init_db()
            settings.llm_client_mode = "mock"
            agent_mock_json_responses, review_mock_json_responses = _split_mock_sequences_for_services(args.scenario)
            settings.llm_mock_json_responses = json.dumps(agent_mock_json_responses, ensure_ascii=False)
            settings.llm_mock_json_response = None
            settings.llm_mock_text_responses = None
            settings.llm_mock_text_response = None
            scenario_messages, preset_tasks = _build_agent_scenario_payload(args.scenario)
            for item in preset_tasks:
                store.add_task(**item)
            adapter, orchestrator, guard = build_runtime_services(settings, store)
            orchestrator.rule_engine.agent_service.llm_requester._override_mock_json_responses = agent_mock_json_responses
            orchestrator.rule_engine.reply_review_service.llm_requester._override_mock_json_responses = review_mock_json_responses
            snapshot = ConversationSnapshot(
                conversation_id=args.scenario,
                conversation_name=f"mock-{args.scenario}",
                captured_at=datetime.now(),
                messages=scenario_messages,
                raw_text_nodes=[],
                current_chat_raw_text_nodes=[],
            )
            context = orchestrator.context_service.build_context(
                snapshot=snapshot,
                new_messages=scenario_messages,
                matched_whitelist_rule="mock-whitelist",
                matched_blacklist_rule=None,
                ai_reply_suffix=orchestrator._ai_reply_suffix(),
            )
            trace, decision = orchestrator.rule_engine.debug_decide(context)
            task_result = orchestrator._apply_task_update_plan(snapshot.conversation_name, decision)
            print(
                json.dumps(
                    {
                        "scenario": args.scenario,
                        "conversation_context": to_pretty_dict(context),
                        "trace": trace,
                        "decision": to_pretty_dict(decision),
                        "task_result": task_result,
                        "tasks": [to_pretty_dict(task) for task in store.list_tasks()],
                    },
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
            )
            logger.info("cli command finished command=%s scenario=%s", args.command, args.scenario)
            return

        if args.command == "real-agent-scenario":
            store.init_db()
            if settings.llm_client_mode == "mock":
                raise ValueError("real-agent-scenario 需要真实 LLM 模式，请将 WECOM_AGENT_LLM_CLIENT_MODE 设为 http 或 langchain")
            scenario_messages, preset_tasks = _build_agent_scenario_payload(args.scenario)
            for item in preset_tasks:
                store.add_task(**item)
            snapshot = ConversationSnapshot(
                conversation_id=args.scenario,
                conversation_name=f"real-{args.scenario}",
                captured_at=datetime.now(),
                messages=scenario_messages,
                raw_text_nodes=[],
                current_chat_raw_text_nodes=[],
            )
            context = orchestrator.context_service.build_context(
                snapshot=snapshot,
                new_messages=scenario_messages,
                matched_whitelist_rule="real-whitelist",
                matched_blacklist_rule=None,
                ai_reply_suffix=orchestrator._ai_reply_suffix(),
            )
            trace, decision = orchestrator.rule_engine.debug_decide(context)
            task_result = orchestrator._apply_task_update_plan(snapshot.conversation_name, decision)
            print(
                json.dumps(
                    {
                        "scenario": args.scenario,
                        "llm_client_mode": settings.llm_client_mode,
                        "conversation_context": to_pretty_dict(context),
                        "trace": trace,
                        "decision": to_pretty_dict(decision),
                        "task_result": task_result,
                        "tasks": [to_pretty_dict(task) for task in store.list_tasks()],
                    },
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
            )
            logger.info("cli command finished command=%s scenario=%s", args.command, args.scenario)
            return

        if args.command == "debug-tools":
            store.init_db()
            payload = {}
            if args.mode == "first-unread":
                payload["switch_unread"] = _switch_to_first_unread_with_retry(adapter)
            snapshot = orchestrator.capture()
            context = orchestrator.context_service.build_context(
                snapshot=snapshot,
                new_messages=[
                    message
                    for message in snapshot.messages
                    if (not message.is_from_self) and message.text.strip()
                ],
                matched_whitelist_rule=orchestrator._match_conversation_rule(snapshot.conversation_name, settings.auto_send_whitelist),
                matched_blacklist_rule=orchestrator._match_conversation_rule(snapshot.conversation_name, settings.auto_send_blacklist),
                ai_reply_suffix=orchestrator._ai_reply_suffix(),
            )
            payload["conversation_name"] = snapshot.conversation_name
            payload["tool_results"] = context.tool_results
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s mode=%s", args.command, args.mode)
            return

        if args.command == "click-filter":
            result = adapter.click_sidebar_filter(args.label)
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s label=%s", args.command, args.label)
            return

        if args.command == "inspect-filter":
            result = adapter.inspect_sidebar_filter(args.label)
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s label=%s", args.command, args.label)
            return

        if args.command == "debug-filter":
            payload = {}
            if args.wait_until_idle:
                payload["guard_timeline"] = wait_until_idle_with_logs(guard, f"等待调试窗口空闲：{args.label}")
            print(json.dumps({"event": "debug-filter-start", "label": args.label}, ensure_ascii=False), flush=True)
            trace = []

            def emit(item):
                trace.append(item)
                print(json.dumps(item, ensure_ascii=False, default=str), flush=True)

            _, result = adapter.debug_sidebar_filter_trace(args.label, emit=emit)
            payload["trace"] = trace
            payload["result"] = result
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s label=%s", args.command, args.label)
            return

        if args.command == "open-conversation":
            result = adapter.open_conversation(args.name)
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s name=%s", args.command, args.name)
            return

        if args.command == "send-text":
            store.init_db()
            delivery = orchestrator.delivery_service.send_if_allowed(args.conversation, args.text)
            if delivery.status == "attempted":
                message = ChatMessage(sender=settings.self_name, text=delivery.text, is_from_self=True)
                store.upsert_conversation_message(
                    conversation_name=args.conversation,
                    message_fingerprint=orchestrator._message_fingerprint(args.conversation, message),
                    source=ConversationMessageSource.MANUAL_SELF,
                    sender=settings.self_name,
                    is_from_self=True,
                    timestamp_hint=None,
                    message_text=delivery.text,
                )
            print(json.dumps(to_pretty_dict(delivery), ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s conversation=%s", args.command, args.conversation)
            return

        if args.command == "decide":
            decision = orchestrator.decide()
            print(json.dumps(to_pretty_dict(decision), ensure_ascii=False, indent=2, default=str))
            logger.info("cli command finished command=%s", args.command)
            return
    except UserActiveError as exc:
        logger.info("automation cancelled by guard: %s", exc)
        payload = {
            "status": "cancelled",
            "reason": str(exc),
            "guard": to_pretty_dict(guard.status()),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return


if __name__ == "__main__":
    main()
