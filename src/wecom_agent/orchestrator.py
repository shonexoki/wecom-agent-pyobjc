from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime, timedelta

from wecom_agent.automation_guard import UserActiveError
from wecom_agent.config import Settings
from wecom_agent.conversation_context_service import ConversationContextService
from wecom_agent.conversation_summary_service import ConversationSummaryService
from wecom_agent.delivery_service import DeliveryService
from wecom_agent.logging_utils import get_logger
from wecom_agent.models import AutomationLoopResult, AutomationRunResult, ChatMessage, ConversationContext, ConversationCursor, ConversationMessageSource, DecisionType, Priority, ReplyDecision, TaskStatus
from wecom_agent.platform_interfaces import ConversationInputProvider
from wecom_agent.platform_runtime_service import PlatformRuntimeService
from wecom_agent.rule_engine import RuleEngine


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        adapter: ConversationInputProvider,
        rule_engine: RuleEngine,
        delivery_service: DeliveryService,
        context_service: ConversationContextService,
        conversation_summary_service: ConversationSummaryService,
        platform_runtime_service: PlatformRuntimeService,
    ) -> None:
        self.settings = settings
        self.adapter = adapter
        self.rule_engine = rule_engine
        self.delivery_service = delivery_service
        self.context_service = context_service
        self.conversation_summary_service = conversation_summary_service
        self.platform_runtime_service = platform_runtime_service
        self.logger = get_logger("orchestrator")

    def capture(self):
        snapshot = self.adapter.capture_current_conversation(
            max_depth=self.settings.max_depth,
            max_messages=self.settings.max_messages,
            self_name=self.settings.self_name,
        )
        self.logger.info(
            "capture completed conversation=%s messages=%d raw_nodes=%d chat_nodes=%d",
            snapshot.conversation_name,
            len(snapshot.messages),
            len(snapshot.raw_text_nodes),
            len(snapshot.current_chat_raw_text_nodes),
        )
        return snapshot

    def decide(self) -> ReplyDecision:
        snapshot = self.capture()
        latest_inbound = self._latest_inbound_message(snapshot)
        context = self.context_service.build_context(
            snapshot=snapshot,
            new_messages=[latest_inbound] if latest_inbound is not None else [],
            matched_whitelist_rule=self._match_conversation_rule(snapshot.conversation_name, self.settings.auto_send_whitelist),
            matched_blacklist_rule=self._match_conversation_rule(snapshot.conversation_name, self.settings.auto_send_blacklist),
            ai_reply_suffix=self._ai_reply_suffix(),
        )
        return self.rule_engine.decide(context)

    def run_once(self) -> AutomationRunResult:
        self.logger.info("run-once started")
        unread_filter_selected = False
        opened_unread_conversation = False
        try:
            open_result = self._open_first_unread_conversation()
            unread_filter_selected = bool(open_result.get("unread_filter_selected", False))
            opened_unread_conversation = bool(open_result.get("opened", False))
            if not opened_unread_conversation:
                self.logger.info(
                    "run-once skipped before capture because unread conversation was not opened reason=%s",
                    open_result.get("reason", ""),
                )
                return AutomationRunResult(
                    conversation_name="unknown_conversation",
                    latest_message="",
                    skipped=True,
                    reason=str(open_result.get("reason", "") or "未读列表未就绪，未打开会话"),
                    latest_messages=[],
                    duplicate_messages_skipped=0,
                    opened_unread_conversation=False,
                )
            self.logger.info("opened first unread conversation selected=%s", open_result.get("selected_name", ""))
            self.logger.info("phase-3 capturing conversation snapshot in background")
            snapshot = self.capture()
            if snapshot.conversation_name == "unknown_conversation":
                self.logger.warning("run-once aborted because conversation title is unknown")
                return AutomationRunResult(
                    conversation_name="unknown_conversation",
                    latest_message="",
                    skipped=True,
                    reason=f"已尝试打开未读首个会话，但未能识别右侧会话标题：{open_result.get('selected_name', '')}",
                    latest_messages=[],
                    duplicate_messages_skipped=0,
                    opened_unread_conversation=opened_unread_conversation,
                )
            new_messages, duplicate_messages_skipped = self._new_inbound_messages(snapshot)
            if not new_messages:
                self.logger.info("run-once skipped because no new inbound messages were detected conversation=%s", snapshot.conversation_name)
                return AutomationRunResult(
                    conversation_name=snapshot.conversation_name,
                    latest_message="",
                    skipped=True,
                    reason="当前会话没有识别到新的对方消息",
                    latest_messages=[],
                    duplicate_messages_skipped=duplicate_messages_skipped,
                    opened_unread_conversation=opened_unread_conversation,
                )
            for message in new_messages:
                message_fingerprint = self._message_fingerprint(snapshot.conversation_name, message)
                self.rule_engine.task_store.upsert_inbound_message(
                    snapshot.conversation_name,
                    message_fingerprint,
                    message.sender,
                    message.timestamp_hint,
                    message.text,
                )
            matched_whitelist = self._match_conversation_rule(snapshot.conversation_name, self.settings.auto_send_whitelist)
            matched_blacklist = self._match_conversation_rule(snapshot.conversation_name, self.settings.auto_send_blacklist)
            base_context = self._build_conversation_context(
                snapshot=snapshot,
                new_messages=new_messages,
                matched_whitelist_rule=matched_whitelist,
                matched_blacklist_rule=matched_blacklist,
            )
            context_plan = self.rule_engine.plan_context_tools(base_context)
            selected_tool_results: dict[str, object] = {}
            if context_plan.need_more_context and context_plan.requested_tools:
                selected_tool_results = self.context_service.collect_selected_tool_results(
                    snapshot=snapshot,
                    new_messages=new_messages,
                    requested_tools=context_plan.requested_tools,
                )
                self.logger.info(
                    "phase-4 context enrichment conversation=%s requested_tools=%s resolved_tools=%s reason=%s",
                    snapshot.conversation_name,
                    context_plan.requested_tools,
                    sorted(selected_tool_results.keys()),
                    context_plan.reason,
                )
            else:
                self.logger.info(
                    "phase-4 context planner skipped enrichment conversation=%s reason=%s",
                    snapshot.conversation_name,
                    context_plan.reason or "基础上下文已足够",
                )
            context = self._build_conversation_context(
                snapshot=snapshot,
                new_messages=new_messages,
                matched_whitelist_rule=matched_whitelist,
                matched_blacklist_rule=matched_blacklist,
                selected_tool_results=selected_tool_results,
            )
            if self.settings.auto_send_whitelist and matched_whitelist is None:
                self.logger.info(
                    "run-once collected inbound messages for non-whitelist conversation=%s new_messages=%d",
                    snapshot.conversation_name,
                    len(new_messages),
                )
                for message in new_messages:
                    message_fingerprint = self._message_fingerprint(snapshot.conversation_name, message)
                    self.rule_engine.task_store.mark_message_processed(
                        snapshot.conversation_name,
                        message_fingerprint,
                        message.text,
                    )
                last_message = new_messages[-1]
                self.rule_engine.task_store.upsert_conversation_cursor(
                    snapshot.conversation_name,
                    self._message_fingerprint(snapshot.conversation_name, last_message),
                    last_message_sender=last_message.sender,
                    last_message_timestamp_hint=last_message.timestamp_hint,
                    last_message_text=last_message.text,
                )
                combined_text = "\n".join(
                    f"{message.sender}: {message.text}" if message.sender and message.sender != "unknown_sender" else f"[unknown_sender] {message.text}"
                    for message in new_messages
                    if message.text.strip()
                )
                return AutomationRunResult(
                    conversation_name=snapshot.conversation_name,
                    latest_message=combined_text,
                    skipped=True,
                    reason="当前会话未命中白名单，已抓取并落库新增未读消息，不执行自动回复",
                    latest_messages=new_messages,
                    duplicate_messages_skipped=duplicate_messages_skipped,
                    task_update_action="whitelist_collected_only",
                    matched_whitelist_rule=None,
                    opened_unread_conversation=opened_unread_conversation,
                )
            combined_text = "\n".join(
                f"{message.sender}: {message.text}" if message.sender and message.sender != "unknown_sender" else f"[unknown_sender] {message.text}"
                for message in new_messages
                if message.text.strip()
            )
            fingerprint = self._fingerprint(snapshot.conversation_name, combined_text)
            self.logger.info("phase-4 generating and reviewing reply in background")
            decision = self.rule_engine.decide(context)
            if decision.reply:
                decision.reply = self.delivery_service.ensure_ai_reply_suffix(decision.reply)
            self.logger.info(
                "run-once decision conversation=%s new_messages=%d decision=%s",
                snapshot.conversation_name,
                len(new_messages),
                decision.decision_type.value,
            )
            task_created_id, task_update_action = self._apply_task_update_plan(snapshot.conversation_name, decision)

            auto_replied = False
            delivery_status = None
            delivery_reason = None
            matched_delivery_whitelist = None
            if decision.reply and decision.decision_type == DecisionType.AUTO_REPLY:
                self.logger.info("phase-5 sending reply in foreground conversation=%s", snapshot.conversation_name)
                delivery = self.delivery_service.send_if_allowed(snapshot.conversation_name, decision.reply)
                auto_replied = delivery.status == "attempted"
                delivery_status = delivery.status
                delivery_reason = delivery.reason
                matched_delivery_whitelist = delivery.matched_whitelist_rule
                if auto_replied:
                    self._store_outbound_message(
                        conversation_name=snapshot.conversation_name,
                        text=delivery.text,
                        source=ConversationMessageSource.AI_REPLY,
                    )
            elif decision.reply:
                self.logger.info(
                    "run-once reply generated but not auto-sent conversation=%s decision=%s reason=%s review_verdict=%s",
                    snapshot.conversation_name,
                    decision.decision_type.value,
                    decision.reason,
                    decision.review_verdict.value if decision.review_verdict is not None else None,
                )
                self._store_outbound_message(
                    conversation_name=snapshot.conversation_name,
                    text=decision.reply,
                    source=ConversationMessageSource.DRAFT_ONLY,
                )

            self.rule_engine.task_store.mark_message_processed(
                snapshot.conversation_name,
                fingerprint,
                combined_text,
            )
            for message in new_messages:
                message_fingerprint = self._message_fingerprint(snapshot.conversation_name, message)
                self.rule_engine.task_store.mark_message_processed(
                    snapshot.conversation_name,
                    message_fingerprint,
                    message.text,
                )
            last_message = new_messages[-1]
            self.rule_engine.task_store.upsert_conversation_cursor(
                snapshot.conversation_name,
                self._message_fingerprint(snapshot.conversation_name, last_message),
                last_message_sender=last_message.sender,
                last_message_timestamp_hint=last_message.timestamp_hint,
                last_message_text=last_message.text,
            )
            self.logger.info(
                "run-once finished conversation=%s auto_replied=%s task_created_id=%s duplicate_messages_skipped=%d",
                snapshot.conversation_name,
                auto_replied,
                task_created_id,
                duplicate_messages_skipped,
            )
            self._refresh_conversation_summary(snapshot.conversation_name, snapshot.captured_at.isoformat())
            return AutomationRunResult(
                conversation_name=snapshot.conversation_name,
                latest_message=combined_text,
                skipped=False,
                reason=decision.reason,
                latest_messages=new_messages,
                duplicate_messages_skipped=duplicate_messages_skipped,
                decision_type=decision.decision_type,
                reply=decision.reply,
                auto_replied=auto_replied,
                task_created_id=task_created_id,
                task_update_action=task_update_action,
                generation_attempts=decision.generation_attempts,
                review_verdict=decision.review_verdict,
                review_reason=decision.review_reason,
                review_risk_labels=decision.review_risk_labels,
                delivery_status=delivery_status,
                delivery_reason=delivery_reason,
                matched_whitelist_rule=matched_delivery_whitelist or matched_whitelist,
                opened_unread_conversation=opened_unread_conversation,
            )
        finally:
            if opened_unread_conversation or unread_filter_selected:
                self.platform_runtime_service.switch_back_to_single_chat()
            else:
                self.logger.info("skip switching sidebar filter back to 单聊 because unread filter was not entered")

    def run_until_done(self, max_rounds: int = 0) -> AutomationLoopResult:
        self.logger.info("run-until-done started max_rounds=%d persistent_default=%s", max_rounds, max_rounds <= 0)
        run_results: list[AutomationRunResult] = []
        processed_conversations: list[str] = []
        seen_no_progress_keys: set[tuple[str, str]] = set()
        failure_count = 0
        consecutive_failures = 0
        failure_reasons: list[str] = []
        idle_waits: list[int] = []
        foreground_idle_backoff_index = 0
        background_poll_backoff_index = 0

        round_index = 0
        unlimited = max_rounds <= 0
        while unlimited or round_index < max_rounds:
            round_index += 1
            self.logger.info("run-until-done round started round=%d", round_index)
            try:
                result = self.run_once()
            except UserActiveError as exc:
                # 这里代表“本轮很可能仍有未读要处理，只是当前用户不空闲”。
                # 所以采用前台快速重试策略，而不是无未读场景下的长轮询策略。
                wait_seconds = self._next_foreground_idle_retry_seconds(foreground_idle_backoff_index)
                foreground_idle_backoff_index += 1
                idle_waits.append(wait_seconds)
                reason = str(exc) or "用户持续活跃，暂未进入空闲窗口"
                self.logger.info(
                    "run-until-done foreground idle window not available round=%d next_retry_in=%ss foreground_backoff_index=%d reason=%s",
                    round_index,
                    wait_seconds,
                    foreground_idle_backoff_index,
                    reason,
                )
                run_results.append(
                    AutomationRunResult(
                        conversation_name="unknown_conversation",
                        latest_message="",
                        skipped=True,
                        reason=reason,
                        latest_messages=[],
                    )
                )
                time.sleep(wait_seconds)
                continue
            except Exception as exc:
                failure_count += 1
                consecutive_failures += 1
                failure_reason = str(exc) or exc.__class__.__name__
                failure_reasons.append(failure_reason)
                self.logger.exception(
                    "run-until-done round failed due to non-idle related error but loop will continue round=%d consecutive_failures=%d",
                    round_index,
                    consecutive_failures,
                )
                run_results.append(
                    AutomationRunResult(
                        conversation_name="unknown_conversation",
                        latest_message="",
                        skipped=True,
                        reason=f"run-once failed: {failure_reason}",
                        latest_messages=[],
                    )
                )
                if consecutive_failures >= 3:
                    self.logger.info(
                        "run-until-done stopping because consecutive failures reached threshold round=%d threshold=%d",
                        round_index,
                        consecutive_failures,
                    )
                    return AutomationLoopResult(
                        status="stopped",
                        reason="连续失败次数过多，停止循环",
                        iterations=round_index,
                        processed_conversations=processed_conversations,
                        run_results=run_results,
                        failure_count=failure_count,
                        failure_reasons=failure_reasons,
                        idle_waits=idle_waits,
                    )
                continue

            consecutive_failures = 0
            foreground_idle_backoff_index = 0
            run_results.append(result)
            if result.conversation_name and result.conversation_name != "unknown_conversation":
                processed_conversations.append(result.conversation_name)

            no_progress_key = (result.conversation_name, result.reason)
            if result.skipped:
                if (
                    "未能成功切换到未读分组" in result.reason
                    or "当前未读列表为空或尚未渲染完成" in result.reason
                    or "未找到未读分组" in result.reason
                ):
                    wait_seconds = self._next_background_poll_seconds(background_poll_backoff_index)
                    background_poll_backoff_index += 1
                    idle_waits.append(wait_seconds)
                    self.logger.info(
                        "run-until-done no unread available round=%d reason=%s next_poll_in=%ss background_backoff_index=%d",
                        round_index,
                        result.reason,
                        wait_seconds,
                        background_poll_backoff_index,
                    )
                    time.sleep(wait_seconds)
                    continue
                if "未读" in result.reason and "未能识别" in result.reason:
                    self.logger.info("run-until-done stopping because unread conversation could not be resolved round=%d", round_index)
                    return AutomationLoopResult(
                        status="stopped",
                        reason=result.reason,
                        iterations=round_index,
                        processed_conversations=processed_conversations,
                        run_results=run_results,
                        failure_count=failure_count,
                        failure_reasons=failure_reasons,
                        idle_waits=idle_waits,
                    )
                if "没有识别到新的对方消息" in result.reason:
                    if no_progress_key in seen_no_progress_keys:
                        self.logger.info(
                            "run-until-done stopping because same conversation produced no new inbound twice conversation=%s round=%d",
                            result.conversation_name,
                            round_index,
                        )
                        return AutomationLoopResult(
                            status="completed",
                            reason="未读列表已基本处理完毕，重复遇到同一会话无新增消息，停止循环",
                            iterations=round_index,
                            processed_conversations=processed_conversations,
                            run_results=run_results,
                            failure_count=failure_count,
                            failure_reasons=failure_reasons,
                            idle_waits=idle_waits,
                        )
                    seen_no_progress_keys.add(no_progress_key)
                elif "未命中白名单" in result.reason or result.latest_messages:
                    background_poll_backoff_index = 0
                    seen_no_progress_keys.clear()
                else:
                    self.logger.info("run-until-done stopping because no actionable unread conversation remained round=%d reason=%s", round_index, result.reason)
                    return AutomationLoopResult(
                        status="completed",
                        reason=result.reason,
                        iterations=round_index,
                        processed_conversations=processed_conversations,
                        run_results=run_results,
                        failure_count=failure_count,
                        failure_reasons=failure_reasons,
                        idle_waits=idle_waits,
                    )
            else:
                background_poll_backoff_index = 0
                seen_no_progress_keys.clear()

            should_probe_next_round = unlimited or round_index < max_rounds
            if should_probe_next_round:
                has_more_unread, probe_reason = self.platform_runtime_service.probe_more_unread_before_next_round()
                if not has_more_unread:
                    wait_seconds = self._next_background_poll_seconds(background_poll_backoff_index)
                    background_poll_backoff_index += 1
                    idle_waits.append(wait_seconds)
                    self.logger.info(
                        "run-until-done unread probe found no remaining unread round=%d reason=%s next_poll_in=%ss background_backoff_index=%d",
                        round_index,
                        probe_reason,
                        wait_seconds,
                        background_poll_backoff_index,
                    )
                    time.sleep(wait_seconds)
                else:
                    background_poll_backoff_index = 0
                    foreground_idle_backoff_index = 0

        self.logger.info("run-until-done stopped by max rounds max_rounds=%d unlimited=%s", max_rounds, unlimited)
        return AutomationLoopResult(
            status="max_rounds_reached",
            reason=f"达到最大轮次限制：{max_rounds}",
            iterations=round_index,
            processed_conversations=processed_conversations,
            run_results=run_results,
            failure_count=failure_count,
            failure_reasons=failure_reasons,
            idle_waits=idle_waits,
        )

    def _next_foreground_idle_retry_seconds(self, idle_backoff_index: int) -> int:
        base = max(1, int(self.settings.idle_threshold_seconds))
        ceiling = max(base, int(self.settings.loop_idle_base_seconds))
        fib_multiplier = self._fibonacci(idle_backoff_index + 1)
        return min(ceiling, base * fib_multiplier)

    def _next_background_poll_seconds(self, idle_backoff_index: int) -> int:
        base = max(1, int(self.settings.loop_idle_base_seconds))
        ceiling = max(base, int(self.settings.loop_idle_max_seconds))
        fib_multiplier = self._fibonacci(idle_backoff_index + 1)
        return min(ceiling, base * fib_multiplier)

    @staticmethod
    def _fibonacci(n: int) -> int:
        if n <= 1:
            return 1
        a, b = 1, 1
        for _ in range(2, n + 1):
            a, b = b, a + b
        return b

    def _open_first_unread_conversation(self) -> dict:
        return self.platform_runtime_service.open_first_unread_conversation()

    @staticmethod
    def _latest_inbound_message(snapshot):
        for message in reversed(snapshot.messages):
            if not message.is_from_self and message.text.strip():
                return message
        return None

    def _new_inbound_messages(self, snapshot):
        cursor = self.rule_engine.task_store.get_conversation_cursor(snapshot.conversation_name)
        processed_texts = {
            text.strip()
            for text in self.rule_engine.task_store.list_processed_message_texts(snapshot.conversation_name, limit=100)
            if text.strip()
        }
        processed_fingerprints = self.rule_engine.task_store.list_processed_fingerprints(snapshot.conversation_name, limit=200)
        first_seen = not processed_texts
        inbound_messages = [
            message
            for message in snapshot.messages
            if (not message.is_from_self) and message.text.strip()
        ]
        self.logger.debug(
            "filtering inbound messages conversation=%s total_messages=%d inbound_messages=%d processed_texts=%d processed_fingerprints=%d first_seen=%s",
            snapshot.conversation_name,
            len(snapshot.messages),
            len(inbound_messages),
            len(processed_texts),
            len(processed_fingerprints),
            first_seen,
        )
        if cursor is not None:
            self.logger.debug(
                "loaded conversation cursor conversation=%s fingerprint=%s sender=%s timestamp_hint=%s text=%s",
                cursor.conversation_name,
                cursor.last_message_fingerprint,
                cursor.last_message_sender,
                cursor.last_message_timestamp_hint,
                self._preview_text(cursor.last_message_text),
            )
        duplicate_messages_skipped = 0
        if not inbound_messages:
            return [], 0

        last_self_message_index = self._locate_last_self_message_index(snapshot.messages)
        if last_self_message_index is not None:
            inbound_before_self = len(inbound_messages)
            inbound_messages = [
                message
                for index, message in enumerate(snapshot.messages)
                if index > last_self_message_index and (not message.is_from_self) and message.text.strip()
            ]
            skipped_due_to_self_anchor = inbound_before_self - len(inbound_messages)
            duplicate_messages_skipped += max(0, skipped_due_to_self_anchor)
            self.logger.info(
                "applied self-message anchor conversation=%s self_index=%d inbound_before=%d inbound_after=%d",
                snapshot.conversation_name,
                last_self_message_index,
                inbound_before_self,
                len(inbound_messages),
            )
            if not inbound_messages:
                self.logger.info(
                    "no inbound messages remain after self-message anchor conversation=%s",
                    snapshot.conversation_name,
                )
                return [], duplicate_messages_skipped

        last_processed_index = self._locate_last_processed_index(
            snapshot.conversation_name,
            inbound_messages,
            cursor,
            processed_fingerprints,
            processed_texts,
        )
        if last_processed_index is not None:
            self.logger.debug("resolved last processed inbound anchor index=%s conversation=%s", last_processed_index, snapshot.conversation_name)
        else:
            self.logger.debug("no processed inbound anchor resolved conversation=%s", snapshot.conversation_name)

        if last_processed_index is not None:
            for message in inbound_messages[: last_processed_index + 1]:
                duplicate_messages_skipped += 1
                self.logger.debug(
                    "skip historical inbound message sender=%s timestamp_hint=%s text=%s",
                    message.sender,
                    message.timestamp_hint,
                    self._preview_text(message.text),
                )
            result = inbound_messages[last_processed_index + 1 :]
            self.logger.debug(
                "selected tail messages after last processed anchor anchor_index=%s result_count=%d",
                last_processed_index,
                len(result),
            )
            for message in result:
                self.logger.debug(
                    "accepted inbound tail message sender=%s timestamp_hint=%s text=%s",
                    message.sender,
                    message.timestamp_hint,
                    self._preview_text(message.text),
                )
            return result, duplicate_messages_skipped

        if first_seen:
            return self._select_first_seen_inbound_tail(snapshot.conversation_name, inbound_messages, snapshot.captured_at)

        result = []
        for message in inbound_messages:
            result.append(message)
            self.logger.debug(
                "accepted inbound message without cursor sender=%s timestamp_hint=%s text=%s",
                message.sender,
                message.timestamp_hint,
                self._preview_text(message.text),
            )
        return result, duplicate_messages_skipped

    def _locate_last_processed_index(
        self,
        conversation_name: str,
        inbound_messages: list[ChatMessage],
        cursor: ConversationCursor | None,
        processed_fingerprints: set[str],
        processed_texts: set[str],
    ) -> int | None:
        if cursor is not None:
            for index in range(len(inbound_messages) - 1, -1, -1):
                message = inbound_messages[index]
                message_fingerprint = self._message_fingerprint(conversation_name, message)
                if message_fingerprint == cursor.last_message_fingerprint:
                    return index
                if self._message_matches_cursor(message, cursor):
                    return index

        for index in range(len(inbound_messages) - 1, -1, -1):
            message = inbound_messages[index]
            message_fingerprint = self._message_fingerprint(conversation_name, message)
            text = message.text.strip()
            if message_fingerprint in processed_fingerprints or text in processed_texts:
                return index
        return None

    @staticmethod
    def _message_matches_cursor(message: ChatMessage, cursor: ConversationCursor) -> bool:
        if not cursor.last_message_text.strip():
            return False
        if message.text.strip() != cursor.last_message_text.strip():
            return False
        if cursor.last_message_sender.strip() and message.sender.strip() != cursor.last_message_sender.strip():
            return False
        if (cursor.last_message_timestamp_hint or "").strip() and (message.timestamp_hint or "").strip() != (cursor.last_message_timestamp_hint or "").strip():
            return False
        return True

    @staticmethod
    def _is_recent_message(message, captured_at: datetime) -> bool:
        return Orchestrator._classify_message_recency(message, captured_at) != "old"

    @staticmethod
    def _classify_message_recency(message, captured_at: datetime) -> str:
        hint = (message.timestamp_hint or "").strip()
        if not hint:
            return "unknown"
        parsed = Orchestrator._parse_timestamp_hint(hint, captured_at)
        if parsed is None:
            get_logger("orchestrator").debug(
                "timestamp hint could not be parsed sender=%s hint=%s text=%s",
                message.sender,
                hint,
                Orchestrator._preview_text_static(message.text),
            )
            return "unknown"
        return "recent" if parsed >= captured_at - timedelta(minutes=30) else "old"

    def _select_first_seen_inbound_tail(
        self,
        conversation_name: str,
        inbound_messages: list[ChatMessage],
        captured_at: datetime,
    ) -> tuple[list[ChatMessage], int]:
        selected_reversed: list[ChatMessage] = []
        selected_indexes: set[int] = set()
        unknown_tail_count = 0
        recent_seen = False

        for index in range(len(inbound_messages) - 1, -1, -1):
            message = inbound_messages[index]
            recency = self._classify_message_recency(message, captured_at)
            self.logger.debug(
                "first-seen recency scan conversation=%s index=%d recency=%s sender=%s timestamp_hint=%s text=%s",
                conversation_name,
                index,
                recency,
                message.sender,
                message.timestamp_hint,
                self._preview_text(message.text),
            )
            if recency == "recent":
                selected_reversed.append(message)
                selected_indexes.add(index)
                recent_seen = True
                continue
            if recency == "unknown":
                if recent_seen or unknown_tail_count < 2:
                    selected_reversed.append(message)
                    selected_indexes.add(index)
                    unknown_tail_count += 1
                    continue
                break
            if selected_reversed:
                break

        if not selected_reversed and inbound_messages:
            selected_reversed.append(inbound_messages[-1])
            selected_indexes.add(len(inbound_messages) - 1)
            self.logger.debug(
                "first-seen fallback selected only latest inbound conversation=%s sender=%s timestamp_hint=%s text=%s",
                conversation_name,
                inbound_messages[-1].sender,
                inbound_messages[-1].timestamp_hint,
                self._preview_text(inbound_messages[-1].text),
            )

        result = list(reversed(selected_reversed))
        duplicate_messages_skipped = 0
        for index, message in enumerate(inbound_messages):
            if index in selected_indexes:
                self.logger.debug(
                    "accepted first-seen inbound tail sender=%s timestamp_hint=%s text=%s",
                    message.sender,
                    message.timestamp_hint,
                    self._preview_text(message.text),
                )
                continue
            duplicate_messages_skipped += 1
            self.logger.debug(
                "skip historical first-seen inbound sender=%s timestamp_hint=%s text=%s",
                message.sender,
                message.timestamp_hint,
                self._preview_text(message.text),
            )
        self.logger.info(
            "selected first-seen inbound tail conversation=%s selected=%d skipped=%d",
            conversation_name,
            len(result),
            duplicate_messages_skipped,
        )
        return result, duplicate_messages_skipped

    @staticmethod
    def _parse_timestamp_hint(hint: str, captured_at: datetime) -> datetime | None:
        normalized = hint.strip()
        if not normalized:
            return None
        dt = None
        if normalized == "刚刚":
            return captured_at
        minute_match = re.match(r"^(?P<minutes>\d{1,3})分钟前$", normalized)
        if minute_match:
            try:
                minutes = int(minute_match.group("minutes"))
                return captured_at - timedelta(minutes=minutes)
            except ValueError:
                return None
        hour_match = re.match(r"^(?P<hours>\d{1,3})小时前$", normalized)
        if hour_match:
            try:
                hours = int(hour_match.group("hours"))
                return captured_at - timedelta(hours=hours)
            except ValueError:
                return None
        if len(normalized) == 5 and normalized[2] == ":":
            try:
                hour = int(normalized[:2])
                minute = int(normalized[3:])
                dt = captured_at.replace(hour=hour, minute=minute, second=0, microsecond=0)
            except ValueError:
                return None
        elif normalized.startswith("今天 "):
            return Orchestrator._parse_timestamp_hint(normalized[3:], captured_at)
        elif normalized.startswith("前天 "):
            base = captured_at - timedelta(days=2)
            return Orchestrator._parse_timestamp_hint(normalized[3:], base)
        elif normalized.startswith("昨天 "):
            base = captured_at - timedelta(days=1)
            nested = Orchestrator._parse_timestamp_hint(normalized[3:], base)
            return nested
        elif re.match(r"^星期[一二三四五六日天]\s+\d{1,2}:\d{2}$", normalized):
            weekday_map = {
                "一": 0,
                "二": 1,
                "三": 2,
                "四": 3,
                "五": 4,
                "六": 5,
                "日": 6,
                "天": 6,
            }
            try:
                weekday_token = normalized[2]
                target_weekday = weekday_map[weekday_token]
                time_part = normalized.split(None, 1)[1]
                hour = int(time_part[:2]) if len(time_part) >= 5 and time_part[1] == ":" else int(time_part[:1])
                minute = int(time_part[-2:])
            except Exception:
                return None
            days_back = (captured_at.weekday() - target_weekday) % 7
            if days_back == 0:
                days_back = 7
            base = captured_at - timedelta(days=days_back)
            return base.replace(hour=hour, minute=minute, second=0, microsecond=0)
        elif "年" in normalized and "月" in normalized and "日" in normalized:
            match = None
            try:
                match = re.match(r"^(?P<year>\d{4})年(?P<month>\d{1,2})月(?P<day>\d{1,2})日(?:\s+(?P<hour>\d{1,2}):(?P<minute>\d{2}))?$", normalized)
            except Exception:
                match = None
            if match:
                try:
                    year = int(match.group("year"))
                    month = int(match.group("month"))
                    day = int(match.group("day"))
                    hour = int(match.group("hour") or 0)
                    minute = int(match.group("minute") or 0)
                    dt = captured_at.replace(year=year, month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
                except ValueError:
                    return None
        elif "月" in normalized and "日" in normalized:
            match = None
            try:
                match = re.match(r"^(?P<month>\d{1,2})月(?P<day>\d{1,2})日(?:\s+(?P<hour>\d{1,2}):(?P<minute>\d{2}))?$", normalized)
            except Exception:
                match = None
            if match:
                try:
                    month = int(match.group("month"))
                    day = int(match.group("day"))
                    hour = int(match.group("hour") or 0)
                    minute = int(match.group("minute") or 0)
                    dt = captured_at.replace(month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
                except ValueError:
                    return None
        if dt is None:
            return None
        if dt > captured_at + timedelta(minutes=1):
            dt = dt - timedelta(days=1)
        return dt

    @staticmethod
    def _preview_text_static(text: str, limit: int = 80) -> str:
        normalized = str(text or "").replace("\n", " ").strip()
        if len(normalized) <= limit:
            return normalized
        return normalized[: limit - 3] + "..."

    @staticmethod
    def _locate_last_self_message_index(messages: list[ChatMessage]) -> int | None:
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if message.is_from_self and message.text.strip():
                return index
        return None

    @staticmethod
    def _fingerprint(conversation_name: str, message_text: str) -> str:
        raw = f"{conversation_name}\n{message_text.strip()}".encode("utf-8")
        return hashlib.sha1(raw).hexdigest()

    @staticmethod
    def _message_fingerprint(conversation_name: str, message: ChatMessage) -> str:
        raw = (
            f"{conversation_name}\n"
            f"{message.sender.strip()}\n"
            f"{(message.timestamp_hint or '').strip()}\n"
            f"{message.text.strip()}"
        ).encode("utf-8")
        return hashlib.sha1(raw).hexdigest()

    def _apply_task_update_plan(self, conversation_name: str, decision: ReplyDecision) -> tuple[int | None, str | None]:
        linkage = self.rule_engine.task_linkage_capability.run(decision)
        self.logger.info(
            "task linkage evaluated conversation=%s executable=%s tool=%s action=%s normalized_fields=%s reason=%s",
            conversation_name,
            linkage.executable,
            linkage.task_tool_call.tool_name,
            linkage.task_update.action,
            linkage.normalized_fields,
            linkage.reason,
        )
        if not linkage.executable:
            return None, "none"

        tool_call = linkage.task_tool_call
        if tool_call.tool_name and tool_call.tool_name != "none":
            return self._execute_task_tool_call(conversation_name, decision, tool_call_override=tool_call)

        plan = linkage.task_update
        if plan.action == "none":
            self.logger.debug("agent returned no task update conversation=%s", conversation_name)
            return None, "none"

        if decision.decision_type != DecisionType.HUMAN_REQUIRED:
            self.logger.info(
                "skip task update because decision does not require human follow-up conversation=%s decision=%s action=%s",
                conversation_name,
                decision.decision_type.value,
                plan.action,
            )
            return None, "non_human_no_task"

        if plan.action == "create":
            title = (plan.title or (decision.intent.extracted_task_title if decision.intent else "") or "").strip()[:120]
            if not title:
                self.logger.warning("task create skipped because title is empty conversation=%s", conversation_name)
                return None, "create_skipped"
            existing = self.rule_engine.task_store.find_best_match(title)
            if existing is not None:
                self.logger.info("reuse existing task id=%s title=%s", existing.id, title)
                return existing.id, "reuse"
            priority = plan.priority or (decision.intent.suggested_priority if decision.intent else None) or Priority.P2
            status = plan.status or TaskStatus.TODO
            task_id = self.rule_engine.task_store.add_task(
                title=title,
                requester=plan.requester or conversation_name,
                priority=priority,
                status=status,
                progress=plan.progress or "自动从企业微信消息录入",
                due_at=plan.due_at,
            )
            self.logger.info("created task id=%s title=%s priority=%s", task_id, title, priority.value)
            return task_id, "create"

        self.logger.warning("task update action not implemented yet action=%s conversation=%s", plan.action, conversation_name)
        return None, plan.action

    def _execute_task_tool_call(
        self,
        conversation_name: str,
        decision: ReplyDecision,
        *,
        tool_call_override=None,
    ) -> tuple[int | None, str | None]:
        tool_call = tool_call_override or decision.task_tool_call
        tool_name = tool_call.tool_name.strip().lower()
        tool_input = dict(tool_call.tool_input or {})

        if decision.decision_type != DecisionType.HUMAN_REQUIRED:
            self.logger.info(
                "skip task tool execution because decision does not require human follow-up conversation=%s decision=%s tool=%s",
                conversation_name,
                decision.decision_type.value,
                tool_name,
            )
            return None, "non_human_no_task"

        if tool_name == "task_create":
            title = str(tool_input.get("title", "") or (decision.intent.extracted_task_title if decision.intent else "") or "").strip()[:120]
            if not title:
                self.logger.warning("task_create skipped because title is empty conversation=%s", conversation_name)
                return None, "task_create_skipped"
            existing = self.rule_engine.task_store.find_best_match(title)
            if existing is not None:
                self.logger.info("reuse existing task id=%s title=%s", existing.id, title)
                return existing.id, "task_create_reuse"
            priority_raw = str(tool_input.get("priority", "") or "").strip().upper()
            status_raw = str(tool_input.get("status", "") or "").strip().lower()
            try:
                priority = Priority(priority_raw) if priority_raw else (decision.intent.suggested_priority or Priority.P2)
            except ValueError:
                priority = decision.intent.suggested_priority or Priority.P2
            try:
                status = TaskStatus(status_raw) if status_raw else TaskStatus.TODO
            except ValueError:
                status = TaskStatus.TODO
            task_id = self.rule_engine.task_store.add_task(
                title=title,
                requester=str(tool_input.get("requester", "") or conversation_name).strip() or conversation_name,
                priority=priority,
                status=status,
                progress=str(tool_input.get("progress", "") or "自动从企业微信消息录入").strip() or "自动从企业微信消息录入",
                due_at=str(tool_input.get("due_at", "") or "").strip() or None,
            )
            self.logger.info("executed task_create id=%s title=%s priority=%s", task_id, title, priority.value)
            return task_id, "task_create"

        if tool_name == "task_update":
            task_id_raw = tool_input.get("task_id")
            title_hint = str(tool_input.get("title", "") or "").strip()
            target_task = None
            if task_id_raw not in (None, ""):
                try:
                    resolved_id = int(task_id_raw)
                except (TypeError, ValueError):
                    resolved_id = None
                if resolved_id is not None:
                    for item in self.rule_engine.task_store.list_tasks():
                        if item.id == resolved_id:
                            target_task = item
                            break
            if target_task is None and title_hint:
                target_task = self.rule_engine.task_store.find_best_match(title_hint)
            if target_task is None or target_task.id is None:
                self.logger.warning("task_update skipped because target task could not be resolved conversation=%s input=%s", conversation_name, tool_input)
                return None, "task_update_skipped"

            priority = None
            status = None
            priority_raw = str(tool_input.get("priority", "") or "").strip().upper()
            status_raw = str(tool_input.get("status", "") or "").strip().lower()
            if priority_raw:
                try:
                    priority = Priority(priority_raw)
                except ValueError:
                    priority = None
            if status_raw:
                try:
                    status = TaskStatus(status_raw)
                except ValueError:
                    status = None
            updated = self.rule_engine.task_store.update_task(
                target_task.id,
                title=title_hint or None,
                requester=str(tool_input.get("requester", "") or "").strip() or None,
                priority=priority,
                status=status,
                progress=str(tool_input.get("progress", "") or "").strip() or None,
                due_at=str(tool_input.get("due_at", "") or "").strip() or None,
                blocking_reason=str(tool_input.get("blocking_reason", "") or "").strip() or None,
            )
            if updated:
                self.logger.info("executed task_update id=%s title=%s", target_task.id, title_hint or target_task.title)
                return target_task.id, "task_update"
            self.logger.warning("task_update had no effect id=%s conversation=%s input=%s", target_task.id, conversation_name, tool_input)
            return target_task.id, "task_update_no_effect"

        self.logger.warning("unknown task tool requested tool=%s conversation=%s", tool_name, conversation_name)
        return None, tool_name

    @staticmethod
    def _preview_text(text: str, limit: int = 80) -> str:
        normalized = " ".join(text.split())
        if len(normalized) <= limit:
            return normalized
        return normalized[: limit - 3] + "..."

    @staticmethod
    def _match_conversation_rule(conversation_name: str, rules: tuple[str, ...]) -> str | None:
        normalized_name = conversation_name.strip().lower()
        for rule in rules:
            normalized_rule = rule.strip().lower()
            if not normalized_rule:
                continue
            if normalized_name == normalized_rule or normalized_rule in normalized_name:
                return rule
        return None

    def _build_conversation_context(
        self,
        *,
        snapshot,
        new_messages: list[ChatMessage],
        matched_whitelist_rule: str | None,
        matched_blacklist_rule: str | None,
        selected_tool_results: dict[str, object] | None = None,
        include_default_tool_results: bool = False,
    ) -> ConversationContext:
        return self.context_service.build_context(
            snapshot=snapshot,
            new_messages=new_messages,
            matched_whitelist_rule=matched_whitelist_rule,
            matched_blacklist_rule=matched_blacklist_rule,
            ai_reply_suffix=self._ai_reply_suffix(),
            selected_tool_results=selected_tool_results,
            include_default_tool_results=include_default_tool_results,
        )

    def _ai_reply_suffix(self) -> str:
        sample = self.delivery_service.ensure_ai_reply_suffix("x")
        prefix = "x\n"
        if sample.startswith(prefix):
            return sample[len(prefix) :]
        return ""

    def _refresh_conversation_summary(self, conversation_name: str, captured_at: str) -> None:
        try:
            self.conversation_summary_service.refresh_summary_for_conversation(
                conversation_name=conversation_name,
                captured_at=captured_at,
            )
        except Exception:
            self.logger.exception(
                "conversation summary refresh failed but will not break main flow conversation=%s",
                conversation_name,
            )

    def _store_outbound_message(
        self,
        *,
        conversation_name: str,
        text: str,
        source: ConversationMessageSource,
    ) -> None:
        normalized = str(text or "").strip()
        if not normalized:
            return
        message = ChatMessage(
            sender=self.settings.self_name,
            text=normalized,
            is_from_self=True,
            timestamp_hint=None,
        )
        self.rule_engine.task_store.upsert_conversation_message(
            conversation_name=conversation_name,
            message_fingerprint=self._message_fingerprint(conversation_name, message),
            source=source,
            sender=self.settings.self_name,
            is_from_self=True,
            timestamp_hint=None,
            message_text=normalized,
        )
