from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Iterable

from ApplicationServices import (
    AXIsProcessTrustedWithOptions,
    AXUIElementCopyAttributeNames,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXValueGetType,
    AXValueGetValue,
    kAXPressAction,
    kAXChildrenAttribute,
    kAXDescriptionAttribute,
    kAXFocusedWindowAttribute,
    kAXMainWindowAttribute,
    kAXPositionAttribute,
    kAXRoleAttribute,
    kAXSizeAttribute,
    kAXSubroleAttribute,
    kAXTitleAttribute,
    kAXValueAttribute,
)
from AppKit import NSApplicationActivateIgnoringOtherApps, NSWorkspace
from Foundation import NSDictionary
from Quartz import (
    CGPoint,
    CGRect,
    CGSize,
    CGEventCreateMouseEvent,
    CGEventCreateKeyboardEvent,
    CGEventPost,
    kCGEventLeftMouseDown,
    kCGEventLeftMouseUp,
    kCGHIDEventTap,
)

from wecom_agent.automation_guard import AutomationGuard
from wecom_agent.logging_utils import get_logger
from wecom_agent.models import ChatMessage, ConversationSnapshot


TRUST_PROMPT_KEY = "AXTrustedCheckOptionPrompt"
WINDOW_CANDIDATE_NAMES = {"企业微信", "WeCom", "WeChat Work"}
MESSAGE_ROLE_HINTS = {"AXStaticText", "AXTextArea", "AXTextField", "AXGroup", "AXRow"}
EDITABLE_ROLE_HINTS = {"AXTextArea", "AXTextField", "AXGroup"}
TIME_PATTERNS = (
    re.compile(r"^星期[一二三四五六日天]\s+\d{1,2}:\d{2}$"),
    re.compile(r"^\d{1,2}:\d{2}$"),
    re.compile(r"^\d{4}/\d{1,2}/\d{1,2}$"),
    re.compile(r"^\d{4}-\d{1,2}-\d{1,2}$"),
    re.compile(r"^\d{4}年\d{1,2}月\d{1,2}日(?:\s+\d{1,2}:\d{2})?$"),
    re.compile(r"^\d{1,2}月\d{1,2}日(?:\s+\d{1,2}:\d{2})?$"),
)
SENDER_LINE_PATTERN = re.compile(r"^[^\n:：]{1,40}[:：]?$")
STRICT_SENDER_PATTERN = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff（）()·.]{1,32}$")
TOOLBAR_TOKENS = ("快速会议", "群公告", "群成员", "搜索", "公告", "智能总结")
RETURN_KEY_CODE = 36


@dataclass
class NodeSummary:
    role: str
    title: str
    value: str
    description: str
    subrole: str
    children: int
    x: float
    y: float
    width: float
    height: float

    def joined_text(self) -> str:
        return " | ".join(filter(None, [self.title, self.value, self.description]))

    def center_x(self) -> float:
        return self.x + self.width / 2

    def center_y(self) -> float:
        return self.y + self.height / 2


@dataclass
class MessageBlock:
    sender: str
    lines: list[str]
    is_from_self: bool = False
    timestamp_hint: str | None = None

    def to_chat_message(self) -> ChatMessage:
        return ChatMessage(
            sender=self.sender,
            text="\n".join(self.lines),
            is_from_self=self.is_from_self,
            timestamp_hint=self.timestamp_hint,
        )


@dataclass
class MessageRowToken:
    role: str
    text: str
    x: float
    y: float
    width: float
    height: float


@dataclass
class ParsedMessageRow:
    sender: str | None
    timestamp_hint: str | None
    content_parts: list[str]
    message_type: str
    alignment: str = "unknown"

    def to_row(self) -> list[str]:
        result: list[str] = []
        if self.sender:
            result.append(self.sender)
        if self.timestamp_hint:
            result.append(self.timestamp_hint)
        result.extend(self.content_parts)
        return result

    def to_chat_message(self, self_name: str, fallback_sender: str = "unknown_sender") -> ChatMessage | None:
        normalized_sender = (self.sender or "").strip()
        cleaned_parts: list[str] = []
        for part in self.content_parts:
            normalized = MacOSWeComAdapter._normalize_message_piece(part)
            if not normalized:
                continue
            if cleaned_parts and MacOSWeComAdapter._line_already_present(cleaned_parts, normalized):
                continue
            cleaned_parts.append(normalized)
        if not cleaned_parts:
            return None
        is_from_self = bool(normalized_sender) and (normalized_sender == self_name or normalized_sender.startswith(self_name))
        sender = normalized_sender or fallback_sender
        if not normalized_sender:
            if self.alignment == "right":
                sender = self_name
                is_from_self = True
            elif self.alignment == "left":
                sender = fallback_sender
                is_from_self = False
        return ChatMessage(
            sender=sender,
            text="\n".join(cleaned_parts),
            is_from_self=is_from_self,
            timestamp_hint=(self.timestamp_hint or "").strip() or None,
        )


class MacOSWeComAdapter:
    def __init__(self, guard: AutomationGuard | None = None) -> None:
        self.guard = guard
        self.logger = get_logger("adapters.macos_wecom")

    def ensure_accessibility(self) -> None:
        options = NSDictionary.dictionaryWithObject_forKey_(True, TRUST_PROMPT_KEY)
        trusted = AXIsProcessTrustedWithOptions(options)
        if not trusted:
            raise RuntimeError(
                "Accessibility permission is required. "
                "Open System Settings > Privacy & Security > Accessibility and allow your terminal/Python."
            )

    def probe(self, max_depth: int) -> dict:
        app, window = self._resolve_window()
        candidates = self.collect_text_candidates(window, max_depth)
        conversation_name = self._extract_active_conversation_name(window)
        return {
            "pid": int(app.processIdentifier()),
            "app_name": str(app.localizedName() or ""),
            "window": asdict(self.summarize_node(window)),
            "active_conversation_name": conversation_name,
            "text_candidates_count": len(candidates),
            "text_candidates": [asdict(item) for item in candidates[:20]],
        }

    def dump_ui(self, max_depth: int) -> str:
        _, window = self._resolve_window()
        lines: list[str] = []
        for depth, node in self.iter_tree(window, 0, max_depth):
            summary = self.summarize_node(node)
            lines.append(
                f"{'  ' * depth}- role={summary.role!r} title={summary.title!r} "
                f"value={summary.value!r} desc={summary.description!r} "
                f"subrole={summary.subrole!r} children={summary.children}"
            )
        return "\n".join(lines)

    def capture_current_conversation(self, max_depth: int, max_messages: int, self_name: str) -> ConversationSnapshot:
        _, window = self._resolve_window()
        conversation_name = self._extract_active_conversation_name(window) or "unknown_conversation"
        conversation_rows = self._extract_conversation_list_rows(window)
        raw_texts = [" | ".join(row) for row in conversation_rows if row]
        parsed_rows = self._extract_current_chat_parsed_rows(window)
        parsed_rows = self._refine_chat_capture_if_needed(
            window,
            conversation_name=conversation_name,
            parsed_rows=parsed_rows,
            target_messages=max_messages,
        )
        row_texts = [parsed.to_row() for parsed in parsed_rows]
        current_chat_raw_texts = [
            " | ".join(
                normalized
                for normalized in (self._normalize_message_piece(item) for item in row)
                if normalized
            )
            for row in row_texts
            if row
        ]
        current_chat_raw_texts = [text for text in current_chat_raw_texts if text]
        all_messages = self._coerce_parsed_rows_to_messages(parsed_rows, conversation_name, self_name)
        messages = all_messages[-max_messages:]
        self.logger.info(
            "captured conversation conversation=%s sidebar_rows=%d chat_rows=%d effective_messages=%d kept_messages=%d max_messages=%d",
            conversation_name,
            len(conversation_rows),
            len(parsed_rows),
            len(all_messages),
            len(messages),
            max_messages,
        )
        return ConversationSnapshot(
            conversation_id=conversation_name.lower(),
            conversation_name=conversation_name,
            captured_at=datetime.now(),
            messages=messages,
            raw_text_nodes=raw_texts,
            current_chat_raw_text_nodes=current_chat_raw_texts,
        )

    def _extract_current_chat_parsed_rows(self, window) -> list[ParsedMessageRow]:
        table = self._find_message_table(window)
        if table is None:
            self.logger.warning("chat content container not found")
            return []
        return self._extract_structured_message_parsed_rows(table)

    def _refine_chat_capture_if_needed(
        self,
        window,
        *,
        conversation_name: str,
        parsed_rows: list[ParsedMessageRow],
        target_messages: int,
    ) -> list[ParsedMessageRow]:
        """Try to make one capture closer to the target recent-message window.

        当前先做轻量补采样，不引入滚动：
        1. 首次抓取如果已经足够接近目标值，直接返回
        2. 如果明显偏少，短等待后再抓一次
        3. 取“更完整”的那次结果

        这样做的目的，是减少会话刚打开时消息区尚未完全渲染导致的条数偏少。
        """

        current_count = self._count_effective_parsed_messages(parsed_rows)
        target = max(1, int(target_messages))
        min_acceptable = max(8, int(target * 0.8))
        self.logger.debug(
            "chat capture initial conversation=%s effective_messages=%d target=%d min_acceptable=%d",
            conversation_name,
            current_count,
            target,
            min_acceptable,
        )
        if current_count >= min_acceptable:
            return parsed_rows

        time.sleep(0.2)
        retry_rows = self._extract_current_chat_parsed_rows(window)
        retry_count = self._count_effective_parsed_messages(retry_rows)
        self.logger.info(
            "chat capture refinement conversation=%s initial=%d retry=%d target=%d selected=%d",
            conversation_name,
            current_count,
            retry_count,
            target,
            max(current_count, retry_count),
        )
        if retry_count > current_count:
            return retry_rows
        return parsed_rows

    @staticmethod
    def _count_effective_parsed_messages(rows: list[ParsedMessageRow]) -> int:
        count = 0
        for row in rows:
            if any(str(part or "").strip() for part in row.content_parts):
                count += 1
        return count

    def send_reply(self, conversation_name: str, reply_text: str) -> None:
        self._guard_wait_until_idle("发送企业微信回复")
        self._activate_wecom()
        _, window = self._resolve_window()
        self._guard_checkpoint("发送前校验输入框")
        self._assert_active_conversation(conversation_name, window)
        input_node = self._find_input_node(window)
        if input_node is None:
            raise RuntimeError("未定位到输入框节点。请开启 WECOM_AGENT_LOG_LEVEL=DEBUG 查看输入框候选日志并继续校准。")

        self._focus_input_node(window, input_node, stage="before-set-value")

        if not self._set_node_value(input_node, reply_text):
            raise RuntimeError("已定位到输入框，但无法通过 AXValue 写入文本。")
        self._guard_note_agent_action()
        self._guard_checkpoint("写入回复后继续发送")

        send_button = self._find_send_button(window)
        if send_button is not None:
            try:
                self.logger.debug("trying send button via AXPress")
                AXUIElementPerformAction(send_button, kAXPressAction)
                self._guard_note_agent_action()
                return
            except Exception:
                self.logger.exception("failed to press send button via AXPress")
                pass

        self._focus_input_node(window, input_node, stage="before-return-send")
        self.logger.debug("trying plain return key send after activate/focus")
        self._post_return_key()
        self._guard_note_agent_action()
        time.sleep(0.25)
        if self._is_input_cleared(input_node):
            self.logger.info("reply send likely succeeded because input value was cleared after return")
            return
        self.logger.warning("input still contains text after plain return send, retrying with mouse refocus")
        self._focus_input_node(window, input_node, stage="before-return-retry", force_mouse=True)
        self._post_return_key()
        self._guard_note_agent_action()
        time.sleep(0.25)
        if self._is_input_cleared(input_node):
            self.logger.info("reply send likely succeeded after mouse refocus retry")
            return

        try:
            self.logger.debug("trying send button via mouse click fallback")
            click_target = self._find_click_target_summary(send_button) if send_button is not None else None
            if click_target is not None and click_target.width > 0 and click_target.height > 0:
                self._mouse_click(click_target.center_x, click_target.center_y)
                self._guard_note_agent_action()
                return
        except Exception:
            self.logger.exception("failed to click send button via mouse fallback")

    def click_sidebar_filter(self, label: str, fast: bool = False) -> dict:
        started_at = time.perf_counter()
        self._guard_checkpoint(f"切换左侧分组前：{label}")
        self._activate_wecom()
        resolve_started_at = time.perf_counter()
        _, window = self._resolve_window()
        resolve_elapsed = time.perf_counter() - resolve_started_at
        before_rows = [] if fast else self._extract_conversation_list_rows(window)
        before_preview = self._conversation_preview_names(before_rows) if fast else []
        before_filter_rows = [] if fast else self._extract_sidebar_filter_rows(window)
        row = self._find_sidebar_row(window, label)
        if row is None:
            raise RuntimeError(f"未找到左侧分组：{label}")
        selected_before = self._is_node_selected(row)
        row_debug_before = None if fast else self._describe_node_for_debug(row)
        press_attempts = self._press_node_until_state_change(
            label,
            row,
            before_rows,
            expect_conversation_change=True,
            target_text=label,
            expect_selected_sidebar_filter=fast,
        )

        after_rows = []
        after_filter_rows = []
        row_after = row
        row_debug_after = None
        selected_after = self._is_node_selected(row_after) if row_after is not None else None

        if not fast or selected_after is not True:
            _, window_after = self._resolve_window()
            after_rows = [] if fast else self._extract_conversation_list_rows(window_after)
            after_filter_rows = [] if fast else self._extract_sidebar_filter_rows(window_after)
            row_after = self._find_sidebar_row(window_after, label)
            selected_after = self._is_node_selected(row_after) if row_after is not None else None
            row_debug_after = None if fast else (self._describe_node_for_debug(row_after) if row_after is not None else None)

        behavior_verification = {
            "verified": False,
            "reason": "filter_not_selected",
            "stable_preview": [],
            "row_count": 0,
        }
        if selected_after is True:
            behavior_verification = self._verify_sidebar_filter_behavior(
                label=label,
                before_rows=before_rows,
                before_preview=before_preview,
            )
        stable_preview = list(behavior_verification.get("stable_preview") or [])
        effective_change = bool(behavior_verification.get("verified")) if fast else (
            self._has_meaningful_conversation_change(before_rows, after_rows) or bool(behavior_verification.get("verified"))
        )
        elapsed = time.perf_counter() - started_at
        first_unread_name = stable_preview[0] if stable_preview else None
        self.logger.info(
            "sidebar-filter finished label=%s fast=%s duration=%.3fs selected_after=%s verified=%s reason=%s row_count=%s preview=%s first_unread=%s",
            label,
            fast,
            elapsed,
            selected_after,
            behavior_verification.get("verified"),
            behavior_verification.get("reason"),
            behavior_verification.get("row_count"),
            stable_preview[:3],
            first_unread_name,
        )
        return {
            "label": label,
            "press_attempts": press_attempts,
            "selected_before": selected_before,
            "selected_after": selected_after,
            "conversation_list_changed": effective_change,
            "before_top_conversations": self._preview_conversation_rows(before_rows),
            "after_top_conversations": self._preview_conversation_rows(after_rows),
            "before_filter_rows": [" | ".join(row) for row in before_filter_rows],
            "after_filter_rows": [" | ".join(row) for row in after_filter_rows],
            "matched_row_debug_before": row_debug_before,
            "matched_row_debug_after": row_debug_after,
            "stable_preview": stable_preview,
            "first_unread_name": first_unread_name,
            "behavior_verification": behavior_verification,
        }

    def open_conversation(self, name: str) -> dict:
        started_at = time.perf_counter()
        self._guard_checkpoint(f"打开会话前：{name}")
        self._activate_wecom()
        _, window = self._resolve_window()
        before_name = self._extract_selected_sidebar_conversation_name(window) or self._extract_active_conversation_name(window)
        row = self._find_conversation_row(window, name)
        if row is None:
            raise RuntimeError(f"未找到会话：{name}")
        press_attempts = self._press_node_until_state_change(
            name,
            row,
            before_name,
            expect_active_name=name,
            expect_selected_conversation_row=row,
            target_text=name,
        )
        attempt_changed = any(bool(item.get("changed")) for item in press_attempts)
        after_name = name if attempt_changed else self._extract_active_conversation_name_fast(name)
        elapsed = time.perf_counter() - started_at
        self.logger.info(
            "open-conversation finished name=%s duration=%.3fs before=%s after=%s attempts=%d",
            name,
            elapsed,
            before_name,
            after_name,
            len(press_attempts),
        )
        return {
            "target": name,
            "press_attempts": press_attempts,
            "active_before": before_name,
            "active_after": after_name,
            "changed": after_name == name and after_name != before_name,
        }

    def list_conversation_names(self, limit: int | None = None) -> list[str]:
        _, window = self._resolve_window()
        rows = self._extract_conversation_list_rows(window)
        names: list[str] = []
        for row in rows:
            if not row:
                continue
            if self._looks_like_non_conversation_row(row):
                continue
            name = self._normalize_text(row[0])
            if not name or name in names:
                continue
            if self._looks_like_noise(name):
                continue
            names.append(name)
            if limit is not None and len(names) >= limit:
                break
        return names

    def open_first_conversation(self, preferred_name: str | None = None) -> dict:
        started_at = time.perf_counter()
        self._guard_checkpoint("打开首个会话前")
        self._activate_wecom()
        resolve_started_at = time.perf_counter()
        _, window = self._resolve_window()
        resolve_elapsed = time.perf_counter() - resolve_started_at

        before_name_started_at = time.perf_counter()
        before_name = None
        if not preferred_name:
            before_name = self._extract_selected_sidebar_conversation_name(window) or self._extract_active_conversation_name(window)
        before_name_elapsed = time.perf_counter() - before_name_started_at

        row_lookup_started_at = time.perf_counter()
        row, selected_name = self._find_first_conversation_row(window)
        row_lookup_elapsed = time.perf_counter() - row_lookup_started_at
        if row is None or not selected_name:
            preview_rows = self._extract_conversation_list_rows(window)
            self.logger.info(
                "open-first-conversation failed to locate first row preview_rows=%s",
                self._preview_conversation_rows(preview_rows),
            )
            raise RuntimeError("当前左侧会话列表为空，无法打开首个会话。")

        target_name = selected_name
        used_preferred_name = False
        if preferred_name:
            preferred_normalized = preferred_name.strip()
            selected_normalized = selected_name.strip()
            if preferred_normalized == selected_normalized:
                target_name = preferred_name
                used_preferred_name = True
            else:
                self.logger.info(
                    "open-first-conversation preferred name mismatch, falling back to direct lookup preferred=%s first_row=%s",
                    preferred_name,
                    selected_name,
                )
                result = self.open_conversation(preferred_name)
                result["selected_name"] = preferred_name
                result["used_preferred_name"] = True
                result["fallback_from_first_row"] = selected_name
                return result

        press_started_at = time.perf_counter()
        press_attempts = self._press_node_until_state_change(
            target_name,
            row,
            before_name,
            expect_active_name=target_name,
            expect_selected_conversation_row=row,
            target_text=target_name,
        )
        press_elapsed = time.perf_counter() - press_started_at

        verify_started_at = time.perf_counter()
        attempt_changed = any(bool(item.get("changed")) for item in press_attempts)
        after_name = target_name if attempt_changed else self._extract_active_conversation_name_fast(target_name)
        verify_elapsed = time.perf_counter() - verify_started_at
        elapsed = time.perf_counter() - started_at
        self.logger.info(
            "open-first-conversation timings resolve_window=%.3fs before_name=%.3fs find_first_row=%.3fs press=%.3fs verify=%.3fs preferred=%s",
            resolve_elapsed,
            before_name_elapsed,
            row_lookup_elapsed,
            press_elapsed,
            verify_elapsed,
            preferred_name,
        )
        self.logger.info(
            "open-first-conversation finished selected=%s duration=%.3fs before=%s after=%s attempts=%d",
            target_name,
            elapsed,
            before_name,
            after_name,
            len(press_attempts),
        )
        return {
            "target": target_name,
            "selected_name": target_name,
            "press_attempts": press_attempts,
            "active_before": before_name,
            "active_after": after_name,
            "changed": after_name == target_name and after_name != before_name,
            "used_preferred_name": used_preferred_name,
            "first_row_name": selected_name,
        }

    def inspect_sidebar_filter(self, label: str) -> dict:
        _, window = self._resolve_window()
        row = self._find_sidebar_row(window, label)
        if row is None:
            raise RuntimeError(f"未找到左侧分组：{label}")
        return self._describe_node_for_debug(row)

    def debug_sidebar_filter(self, label: str) -> dict:
        _, window = self._resolve_window()
        tables = self._collect_sidebar_table_debug(window, label)
        row = self._find_sidebar_row(window, label)
        return {
            "label": label,
            "matched": row is not None,
            "matched_row": self._describe_node_for_debug(row) if row is not None else None,
            "press_candidates": self._describe_press_candidates(row, label) if row is not None else [],
            "tables": tables,
        }

    def debug_sidebar_filter_trace(self, label: str, emit=None) -> tuple[list[dict], dict]:
        trace: list[dict] = []

        def push(event: dict) -> None:
            trace.append(event)
            if emit is not None:
                emit(event)

        push({"event": "debug-start", "label": label})
        app, window = self._resolve_window()
        push(
            {
                "event": "window-resolved",
                "app_name": str(app.localizedName() or ""),
                "window_summary": asdict(self.summarize_node(window)),
            }
        )
        tables = self._collect_sidebar_table_debug(window, label, emit=push)
        push({"event": "tables-collected", "table_count": len(tables)})
        row = self._find_sidebar_row(window, label)
        push({"event": "row-matched", "matched": row is not None})
        result = {
            "label": label,
            "matched": row is not None,
            "matched_row": self._describe_node_for_debug(row) if row is not None else None,
            "press_candidates": self._describe_press_candidates(row, label) if row is not None else [],
            "tables": tables,
        }
        push({"event": "debug-finished", "matched": result["matched"]})
        return trace, result

    def _resolve_window(self):
        self.ensure_accessibility()
        apps = self._get_running_wecom_apps()
        if not apps:
            raise RuntimeError("WeCom process not found. Launch 企业微信 on macOS first.")

        app = apps[0]
        pid = app.processIdentifier()
        ax_app = AXUIElementCreateApplication(pid)
        window = self._resolve_window_from_app(ax_app)
        if window is None:
            raise RuntimeError(f"WeCom found (pid={pid}) but no accessible window was resolved.")
        return app, window

    def _activate_wecom(self) -> None:
        apps = self._get_running_wecom_apps()
        if not apps:
            return
        app = apps[0]
        try:
            app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        except Exception:
            self.logger.exception("failed to activate WeCom with NSApplicationActivateIgnoringOtherApps")
            try:
                app.activateWithOptions_(1)
            except Exception:
                self.logger.exception("failed to activate WeCom with fallback activate option")
                return
        time.sleep(0.2)
        self._guard_note_agent_action()
        self._guard_begin_fast_window(1.5)

    def _get_running_wecom_apps(self):
        apps = NSWorkspace.sharedWorkspace().runningApplications()
        matches = []
        for app in apps:
            name = str(app.localizedName() or "")
            bundle_id = str(app.bundleIdentifier() or "")
            if name in WINDOW_CANDIDATE_NAMES or bundle_id == "com.tencent.WeWorkMac":
                matches.append(app)
        return matches

    def _resolve_window_from_app(self, app_element):
        for attribute in (kAXFocusedWindowAttribute, kAXMainWindowAttribute):
            value = self.safe_copy_attribute(app_element, attribute)
            if value is not None:
                return value
        windows = self.safe_copy_attribute(app_element, "AXWindows")
        if windows:
            return windows[0]
        return None

    def safe_copy_attribute(self, element, attribute: str):
        try:
            error, value = AXUIElementCopyAttributeValue(element, attribute, None)
            if error == 0:
                return value
        except Exception:
            self.logger.exception("failed to copy AX attribute '%s'", attribute)
            return None
        return None

    def safe_copy_attribute_names(self, element) -> list[str]:
        try:
            error, names = AXUIElementCopyAttributeNames(element, None)
            if error == 0 and names is not None:
                return list(names)
        except Exception:
            self.logger.exception("failed to copy AX attribute names")
            return []
        return []

    def _node_children(self, element, include_alternates: bool = True) -> list[object]:
        primary_children = self.safe_copy_attribute(element, kAXChildrenAttribute) or []
        if not include_alternates:
            return list(primary_children)

        role = self._coerce_text(self.safe_copy_attribute(element, kAXRoleAttribute))
        if role in {"AXTable", "AXRow", "AXCell"}:
            return list(primary_children)

        seen: set[str] = set()
        result: list[object] = []
        for attribute in (kAXChildrenAttribute, "AXVisibleChildren", "AXChildrenInNavigationOrder"):
            children = self.safe_copy_attribute(element, attribute) or []
            for child in children:
                summary = self.summarize_node_shallow(child)
                key = self._summary_key(summary)
                if key in seen:
                    continue
                seen.add(key)
                result.append(child)
        return result

    def summarize_node_shallow(self, node) -> NodeSummary:
        title = self._coerce_text(self.safe_copy_attribute(node, kAXTitleAttribute))
        value = self._coerce_text(self.safe_copy_attribute(node, kAXValueAttribute))
        description = self._coerce_text(self.safe_copy_attribute(node, kAXDescriptionAttribute))
        role = self._coerce_text(self.safe_copy_attribute(node, kAXRoleAttribute))
        subrole = self._coerce_text(self.safe_copy_attribute(node, kAXSubroleAttribute))
        children = self.safe_copy_attribute(node, kAXChildrenAttribute) or []
        x, y = self._extract_point(self.safe_copy_attribute(node, kAXPositionAttribute))
        width, height = self._extract_size(self.safe_copy_attribute(node, kAXSizeAttribute))
        if x == 0.0 and y == 0.0 and width == 0.0 and height == 0.0:
            x, y, width, height = self._extract_frame(self.safe_copy_attribute(node, "AXFrame"))
        return NodeSummary(
            role=role,
            title=title,
            value=value,
            description=description,
            subrole=subrole,
            children=len(children),
            x=x,
            y=y,
            width=width,
            height=height,
        )

    @staticmethod
    def _summary_key(summary: NodeSummary) -> str:
        return "|".join(
            [
                summary.role,
                summary.subrole,
                summary.title,
                summary.value,
                summary.description,
                f"{summary.x:.2f}",
                f"{summary.y:.2f}",
                f"{summary.width:.2f}",
                f"{summary.height:.2f}",
            ]
        )

    def _describe_node_for_debug(self, node) -> dict:
        summary = self.summarize_node(node)
        children = self._node_children(node)
        child_summaries = [asdict(self.summarize_node(child)) for child in children[:5]]
        descendant_summaries = []
        for _, child in self.iter_tree(node, 0, 3):
            if child is node:
                continue
            descendant_summaries.append(asdict(self.summarize_node(child)))
            if len(descendant_summaries) >= 12:
                break
        return {
            "summary": asdict(summary),
            "attribute_names": self.safe_copy_attribute_names(node),
            "raw_attributes": self._collect_raw_geometry_attributes(node),
            "selected": self._is_node_selected(node),
            "enabled": self.safe_copy_attribute(node, "AXEnabled"),
            "actions": self.safe_copy_attribute(node, "AXActions"),
            "custom_actions": self.safe_copy_attribute(node, "AXCustomActions"),
            "children": child_summaries,
            "descendants": descendant_summaries,
        }

    def _collect_raw_geometry_attributes(self, node) -> dict:
        attributes: dict[str, object] = {}
        for name in (kAXPositionAttribute, kAXSizeAttribute, "AXFrame"):
            raw = self.safe_copy_attribute(node, name)
            attributes[name] = self._serialize_raw_attribute(raw)
        return attributes

    def _serialize_raw_attribute(self, value):
        if value is None:
            return None
        payload = {
            "repr": repr(value),
            "str": str(value),
            "type": type(value).__name__,
        }
        try:
            value_type = AXValueGetType(value)
            payload["ax_value_type"] = int(value_type)
            extracted = AXValueGetValue(value, value_type, None)
            payload["extracted_repr"] = repr(extracted)
            payload["extracted_str"] = str(extracted)
            payload["extracted_type"] = type(extracted).__name__
        except Exception:
            self.logger.exception("failed to serialize raw AX attribute")
        return payload

    def summarize_node(self, node) -> NodeSummary:
        summary = self.summarize_node_shallow(node)
        summary.children = len(self._node_children(node))
        return summary

    def iter_tree(self, node, depth: int = 0, max_depth: int = 8) -> Iterable[tuple[int, object]]:
        yield depth, node
        if depth >= max_depth:
            return
        children = self._node_children(node)
        for child in children:
            yield from self.iter_tree(child, depth + 1, max_depth)

    def collect_text_candidates(self, window, max_depth: int) -> list[NodeSummary]:
        result: list[NodeSummary] = []
        for _, node in self.iter_tree(window, 0, max_depth):
            summary = self.summarize_node(node)
            if not summary.joined_text():
                continue
            if summary.role not in MESSAGE_ROLE_HINTS:
                continue
            result.append(summary)
        return result

    def _extract_active_conversation_name(self, window) -> str | None:
        container = self._find_active_conversation_container(window)
        if container is None:
            fallback = self._extract_selected_sidebar_conversation_name(window)
            if fallback:
                self.logger.debug("active conversation title fallback from selected sidebar row=%s", fallback)
            return fallback

        candidates: list[tuple[tuple[int, float, float], str]] = []
        for _, node in self.iter_tree(container, 0, 2):
            summary = self.summarize_node(node)
            text = summary.joined_text()
            if summary.role not in {"AXTextField", "AXStaticText", "AXButton"}:
                continue
            if not text or len(text) > 80:
                continue
            if any(token in text for token in TOOLBAR_TOKENS):
                continue
            normalized = self._normalize_text(text)
            if not normalized or self._looks_like_noise(normalized):
                continue
            role_score = 0
            if summary.role == "AXTextField":
                role_score = 3
            elif summary.role == "AXStaticText":
                role_score = 2
            elif summary.role == "AXButton":
                role_score = 1
            candidates.append(((role_score, summary.width, -summary.y), normalized))
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            selected = candidates[0][1]
            self.logger.debug("active conversation title candidates=%s selected=%s", candidates[:10], selected)
            return selected
        fallback = self._extract_selected_sidebar_conversation_name(window)
        if fallback:
            self.logger.debug("active conversation title fallback from selected sidebar row=%s", fallback)
        return fallback

    def _find_active_conversation_container(self, window):
        window_summary = self.summarize_node(window)
        split_groups = []
        for _, node in self.iter_tree(window, 0, 6):
            summary = self.summarize_node(node)
            if summary.role != "AXSplitGroup":
                continue
            split_groups.append(node)

        scored: list[tuple[tuple[int, int], object]] = []
        for node in split_groups:
            node_summary = self.summarize_node(node)
            if (
                window_summary.width > 0
                and node_summary.width > 0
                and node_summary.x < window_summary.x + min(120.0, window_summary.width * 0.1)
            ):
                continue
            has_header = False
            has_message_table = False
            has_input_area = False
            nested_split_groups = 0
            for _, child in self.iter_tree(node, 0, 3):
                summary = self.summarize_node(child)
                text = summary.joined_text()
                if summary.role == "AXTextField" and text:
                    has_header = True
                if summary.role == "AXTable" and summary.children >= 5:
                    has_message_table = True
                if summary.role == "AXTextArea" and not text:
                    has_input_area = True
                if summary.role == "AXSplitGroup":
                    nested_split_groups += 1
            score = (
                int(has_header) + int(has_message_table) + int(has_input_area),
                int(node_summary.width),
                nested_split_groups,
            )
            if score[0] >= 2:
                scored.append((score, node))

        if not scored:
            return None
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored[0][1]

    def _find_message_table(self, window):
        container = self._find_chat_content_container(window)
        if container is None:
            return None
        best_table, _ = self._select_best_chat_table(container)
        return best_table

    def _select_best_chat_table(self, container) -> tuple[object | None, int]:
        candidates: list[tuple[tuple[int, float], object]] = []
        for _, node in self.iter_tree(container, 0, 5):
            summary = self.summarize_node(node)
            if summary.role != "AXTable":
                continue
            row_texts = self._extract_table_rows(node, drop_noise=False)
            if not row_texts:
                continue
            filtered_rows = [
                row
                for row in row_texts
                if row
                and not self._looks_like_conversation_preview_row(row)
                and not self._looks_like_filter_row(row)
            ]
            if not filtered_rows:
                continue
            candidates.append(((len(filtered_rows), summary.width), node))
        self.logger.debug("chat table candidates=%d", len(candidates))
        if not candidates:
            return None, 0
        candidates.sort(key=lambda item: item[0], reverse=True)
        best_table = candidates[0][1]
        best_summary = self.summarize_node(best_table)
        best_score_rows = candidates[0][0][0]
        self.logger.debug(
            "selected chat table role=%s width=%.1f children=%d score_rows=%d",
            best_summary.role,
            best_summary.width,
            best_summary.children,
            best_score_rows,
        )
        return best_table, best_score_rows

    def _extract_current_chat_rows(self, window) -> list[list[str]]:
        container = self._find_chat_content_container(window)
        if container is None:
            self.logger.warning("chat content container not found")
            return []
        best_table, _ = self._select_best_chat_table(container)
        if best_table is not None:
            best_rows = self._extract_structured_message_rows(best_table)
            if best_rows:
                content_rows = self._filter_content_rows(best_rows)
                if content_rows:
                    self.logger.debug("structured message extraction succeeded rows=%d", len(content_rows))
                    return content_rows
            best_rows = self._extract_table_rows(best_table, drop_noise=False)
            content_rows = self._filter_content_rows(best_rows)
            if content_rows:
                self.logger.debug("plain table row extraction used rows=%d", len(content_rows))
                return content_rows

        self.logger.info("falling back to text-node chat extraction")
        return self._extract_current_chat_rows_fallback(container)

    def _find_chat_content_container(self, window):
        container = self._find_active_conversation_container(window)
        if container is None:
            return None

        candidates: list[tuple[tuple[int, float], object]] = []
        container_summary = self.summarize_node(container)
        for depth, node in self.iter_tree(container, 0, 2):
            if node is container or depth == 0:
                continue
            summary = self.summarize_node(node)
            if summary.role != "AXSplitGroup":
                continue
            if summary.width <= 0 or summary.width >= container_summary.width:
                continue
            has_table = False
            has_input = False
            for _, child in self.iter_tree(node, 0, 2):
                child_summary = self.summarize_node(child)
                if child_summary.role == "AXTable" and child_summary.children >= 3:
                    has_table = True
                if child_summary.role == "AXTextArea" and not child_summary.joined_text():
                    has_input = True
            if has_table and has_input:
                candidates.append(((int(has_table) + int(has_input), summary.width), node))

        if not candidates:
            return container
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    def _extract_message_rows(self, table) -> list[list[str]]:
        return self._extract_table_rows(table, drop_noise=True)

    def _extract_structured_message_rows(self, table) -> list[list[str]]:
        return [parsed.to_row() for parsed in self._extract_structured_message_parsed_rows(table)]

    def _extract_structured_message_parsed_rows(self, table) -> list[ParsedMessageRow]:
        rows: list[ParsedMessageRow] = []
        total_rows = 0
        for row in self._node_children(table):
            summary = self.summarize_node(row)
            if summary.role != "AXRow":
                continue
            total_rows += 1
            parsed = self._parse_message_row(row)
            if parsed.content_parts:
                cleaned = parsed.to_row()
                self.logger.debug(
                    "structured row parsed type=%s sender=%s timestamp=%s alignment=%s parts=%d preview=%s",
                    parsed.message_type,
                    parsed.sender or "unknown_sender",
                    parsed.timestamp_hint or "",
                    parsed.alignment,
                    len(parsed.content_parts),
                    " | ".join(cleaned[:3]),
                )
                rows.append(parsed)
        self.logger.debug("structured parsed row extraction parsed=%d kept=%d", total_rows, len(rows))
        return rows

    def _extract_structured_message_rows_legacy(self, table) -> list[list[str]]:
        rows: list[list[str]] = []
        total_rows = 0
        for row in self._node_children(table):
            summary = self.summarize_node(row)
            if summary.role != "AXRow":
                continue
            total_rows += 1
            structured = self._extract_structured_message_row(row)
            if structured:
                rows.append(structured)
        self.logger.debug("structured row extraction parsed=%d kept=%d", total_rows, len(rows))
        return rows

    def _extract_structured_message_row(self, row) -> list[str]:
        parsed = self._parse_message_row(row)
        cleaned = parsed.to_row()
        self.logger.debug(
            "structured row parsed type=%s sender=%s timestamp=%s alignment=%s parts=%d preview=%s",
            parsed.message_type,
            parsed.sender or "unknown_sender",
            parsed.timestamp_hint or "",
            parsed.alignment,
            len(parsed.content_parts),
            " | ".join(cleaned[:3]),
        )
        return cleaned

    @staticmethod
    def _coerce_parsed_rows_to_messages(rows: list[ParsedMessageRow], conversation_name: str, self_name: str) -> list[ChatMessage]:
        messages: list[ChatMessage] = []
        fallback_sender = conversation_name if MacOSWeComAdapter._looks_like_single_chat_conversation_name(conversation_name) else "unknown_sender"
        for row in rows:
            message = row.to_chat_message(self_name, fallback_sender=fallback_sender)
            if message is None:
                continue
            if not message.text.strip():
                continue
            messages.append(message)
        get_logger("adapters.macos_wecom").debug(
            "coerced parsed rows to messages conversation=%s rows=%d messages=%d",
            conversation_name,
            len(rows),
            len(messages),
        )
        return messages

    def _parse_message_row(self, row) -> ParsedMessageRow:
        tokens, has_image = self._collect_row_tokens(row)
        row_summary = self.summarize_node(row)
        alignment = self._infer_row_alignment(tokens, row_summary)
        for parser in (
            self._parse_image_reference_row,
            self._parse_quote_row,
            self._parse_image_row,
            self._parse_text_row,
        ):
            parsed = parser(tokens, has_image, alignment)
            if parsed is not None:
                self.logger.debug(
                    "row parser matched parser=%s tokens=%d has_image=%s",
                    parser.__name__,
                    len(tokens),
                    has_image,
                )
                return parsed
        fallback_parts = self._dedupe_content_parts(
            [self._normalize_message_piece(token.text) for token in tokens if not self._is_chat_time_separator(token.text)]
        )
        if has_image and "【图片】" not in fallback_parts:
            fallback_parts.append("【图片】")
        timestamp_hint = next((token.text for token in tokens if self._is_chat_time_separator(token.text)), None)
        self.logger.debug("row parser fell back tokens=%d has_image=%s", len(tokens), has_image)
        return ParsedMessageRow(
            sender=None,
            timestamp_hint=timestamp_hint,
            content_parts=fallback_parts,
            message_type="fallback",
            alignment=alignment,
        )

    def _collect_row_tokens(self, row) -> tuple[list[MessageRowToken], bool]:
        tokens: list[MessageRowToken] = []
        seen: set[tuple[str, str, float, float]] = set()
        has_image = False
        for _, node in self.iter_tree(row, 0, 6):
            if node is row:
                continue
            summary = self.summarize_node(node)
            if summary.role == "AXImage":
                if self._looks_like_message_image(summary):
                    has_image = True
                continue
            if summary.role not in {"AXButton", "AXStaticText", "AXTextArea", "AXTextField"}:
                continue
            text = self._normalize_text(summary.joined_text())
            if not text or self._looks_like_row_action(text):
                continue
            key = (summary.role, text, round(summary.x, 1), round(summary.y, 1))
            if key in seen:
                continue
            seen.add(key)
            tokens.append(
                MessageRowToken(
                    role=summary.role,
                    text=text,
                    x=summary.x,
                    y=summary.y,
                    width=summary.width,
                    height=summary.height,
                )
            )
        tokens.sort(key=lambda item: (round(item.y, 1), round(item.x, 1), item.role))
        return tokens, has_image

    def _parse_text_row(self, tokens: list[MessageRowToken], has_image: bool, alignment: str) -> ParsedMessageRow | None:
        sender, timestamp_hint, content_parts = self._split_row_tokens(tokens)
        if not content_parts and not has_image:
            return None
        if has_image and "【图片】" not in content_parts:
            content_parts.append("【图片】")
        return ParsedMessageRow(
            sender=sender,
            timestamp_hint=timestamp_hint,
            content_parts=content_parts,
            message_type="text+image" if has_image else "text",
            alignment=alignment,
        )

    def _parse_image_row(self, tokens: list[MessageRowToken], has_image: bool, alignment: str) -> ParsedMessageRow | None:
        if not has_image:
            return None
        sender, timestamp_hint, content_parts = self._split_row_tokens(tokens)
        if "【图片】" not in content_parts:
            content_parts.append("【图片】")
        return ParsedMessageRow(
            sender=sender,
            timestamp_hint=timestamp_hint,
            content_parts=self._dedupe_content_parts(content_parts),
            message_type="image",
            alignment=alignment,
        )

    def _parse_quote_row(self, tokens: list[MessageRowToken], has_image: bool, alignment: str) -> ParsedMessageRow | None:
        joined = "\n".join(token.text for token in tokens)
        if "已处理" not in joined and "引用" not in joined and "@" not in joined:
            return None
        sender, timestamp_hint, content_parts = self._split_row_tokens(tokens)
        if not content_parts and not has_image:
            return None
        if has_image and "【图片】" not in content_parts:
            content_parts.append("【图片】")
        return ParsedMessageRow(
            sender=sender,
            timestamp_hint=timestamp_hint,
            content_parts=content_parts,
            message_type="quote",
            alignment=alignment,
        )

    def _parse_image_reference_row(self, tokens: list[MessageRowToken], has_image: bool, alignment: str) -> ParsedMessageRow | None:
        if not has_image:
            return None
        joined = "\n".join(token.text for token in tokens)
        if "@" not in joined and "引用" not in joined:
            return None
        sender, timestamp_hint, content_parts = self._split_row_tokens(tokens)
        if "【图片】" not in content_parts:
            content_parts.append("【图片】")
        return ParsedMessageRow(
            sender=sender,
            timestamp_hint=timestamp_hint,
            content_parts=self._dedupe_content_parts(content_parts),
            message_type="image-quote",
            alignment=alignment,
        )

    def _split_row_tokens(self, tokens: list[MessageRowToken]) -> tuple[str | None, str | None, list[str]]:
        sender: str | None = None
        timestamp_hint: str | None = None
        content_parts: list[str] = []
        for token in tokens:
            text = token.text
            if timestamp_hint is None and self._is_chat_time_separator(text):
                timestamp_hint = text
                continue
            if sender is None and self._looks_like_structured_sender_token(token):
                sender = text
                continue
            normalized = self._normalize_message_piece(text)
            if not normalized:
                continue
            if normalized == sender or normalized == timestamp_hint:
                continue
            content_parts.append(normalized)
        return sender, timestamp_hint, self._dedupe_content_parts(content_parts)

    @staticmethod
    def _dedupe_content_parts(parts: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in parts:
            normalized = MacOSWeComAdapter._normalize_text(item)
            if not normalized:
                continue
            if normalized in cleaned:
                continue
            cleaned.append(normalized)
        return cleaned

    @staticmethod
    def _infer_row_alignment(tokens: list[MessageRowToken], row_summary: NodeSummary) -> str:
        if not tokens or row_summary.width <= 0:
            return "unknown"
        content_tokens = [
            token
            for token in tokens
            if not MacOSWeComAdapter._is_chat_time_separator(token.text)
        ]
        if not content_tokens:
            content_tokens = list(tokens)
        centers = [token.x + token.width / 2 for token in content_tokens if token.width > 0]
        if not centers:
            centers = [token.x for token in content_tokens]
        if not centers:
            return "unknown"
        bubble_center = sum(centers) / len(centers)
        row_mid_x = row_summary.x + row_summary.width / 2
        if bubble_center >= row_mid_x + row_summary.width * 0.12:
            return "right"
        if bubble_center <= row_mid_x - row_summary.width * 0.12:
            return "left"
        return "unknown"

    def _extract_current_chat_rows_fallback(self, container) -> list[list[str]]:
        text_nodes = self._collect_chat_text_nodes(container)
        if not text_nodes:
            self.logger.warning("chat text-node fallback found no text nodes")
            return []

        rows: list[list[str]] = []
        current_bucket: list[str] = []
        for summary in text_nodes:
            text = self._normalize_text(summary.joined_text())
            if not text:
                continue
            if self._is_chat_time_separator(text):
                if current_bucket:
                    rows.append(current_bucket)
                    current_bucket = []
                continue
            if self._looks_like_noise(text):
                continue
            if text in current_bucket:
                continue
            current_bucket.append(text)
        if current_bucket:
            rows.append(current_bucket)
        self.logger.debug("text-node fallback rows=%d", len(rows))
        return self._filter_content_rows(rows)

    def _collect_chat_text_nodes(self, container) -> list[NodeSummary]:
        candidates: list[NodeSummary] = []
        seen: set[tuple[float, float, str]] = set()
        for _, node in self.iter_tree(container, 0, 6):
            summary = self.summarize_node(node)
            if summary.role not in {"AXStaticText", "AXTextArea", "AXTextField"}:
                continue
            text = self._normalize_text(summary.joined_text())
            if not text:
                continue
            key = (summary.x, summary.y, text)
            if key in seen:
                continue
            seen.add(key)
            candidates.append(summary)
        candidates.sort(key=lambda item: (round(item.y, 1), round(item.x, 1)))
        return candidates

    def _filter_content_rows(self, rows: list[list[str]]) -> list[list[str]]:
        filtered: list[list[str]] = []
        for row in rows:
            cleaned = []
            for item in row:
                text = self._normalize_text(item)
                if not text:
                    continue
                if self._is_chat_time_separator(text):
                    continue
                cleaned.append(text)
            if not cleaned:
                continue
            if self._looks_like_conversation_preview_row(cleaned) or self._looks_like_filter_row(cleaned):
                continue
            filtered.append(cleaned)
        return filtered

    def _extract_table_rows(self, table, drop_noise: bool) -> list[list[str]]:
        rows: list[list[str]] = []
        children = self._node_children(table)
        for row in children:
            summary = self.summarize_node(row)
            if summary.role != "AXRow":
                continue
            texts = self._extract_texts_from_node(row)
            cleaned = []
            for text in texts:
                normalized = self._normalize_text(text)
                if not normalized:
                    continue
                if drop_noise and self._looks_like_noise(normalized):
                    continue
                if normalized in cleaned:
                    continue
                cleaned.append(normalized)
            cleaned = [text for text in cleaned if text]
            if cleaned:
                rows.append(cleaned)
        return rows

    def _extract_texts_from_node(self, node) -> list[str]:
        values: list[str] = []
        has_large_image = False
        for _, child in self.iter_tree(node, 0, 6):
            summary = self.summarize_node(child)
            if summary.role == "AXImage":
                if self._looks_like_message_image(summary):
                    has_large_image = True
                continue
            text = summary.joined_text()
            if summary.role not in {"AXStaticText", "AXTextArea", "AXTextField"}:
                continue
            if not text:
                continue
            values.append(text)
        if has_large_image:
            values.append("【图片】")
        return values

    @staticmethod
    def _coerce_text(value) -> str:
        if value is None:
            return ""
        try:
            return str(value).strip()
        except Exception:
            return ""

    @staticmethod
    def _coerce_row_messages(rows: list[list[str]], conversation_name: str, self_name: str) -> list[ChatMessage]:
        blocks: list[MessageBlock] = []
        current_block: MessageBlock | None = None
        last_sender = ""
        current_timestamp_hint: str | None = None
        for row in rows:
            original = [item for item in row if item]
            time_tokens = [item for item in original if MacOSWeComAdapter._is_chat_time_separator(item)]
            if time_tokens:
                current_timestamp_hint = MacOSWeComAdapter._normalize_text(time_tokens[-1])
            filtered = [item for item in original if item and not MacOSWeComAdapter._is_chat_time_separator(item)]
            if not filtered:
                continue

            sender = last_sender
            pieces: list[str] = []
            sender_detected = False
            if len(filtered) >= 2 and MacOSWeComAdapter._looks_like_sender_name(filtered[0]):
                sender = filtered[0]
                pieces = filtered[1:]
                sender_detected = True
            elif len(filtered) >= 2 and MacOSWeComAdapter._looks_like_inline_sender(filtered[0]):
                sender_part, content_part = MacOSWeComAdapter._split_inline_sender(filtered[0])
                sender = sender_part or sender
                pieces = [content_part] if content_part else []
                pieces.extend(filtered[1:])
                sender_detected = bool(sender_part)
            elif len(filtered) == 1 and MacOSWeComAdapter._looks_like_inline_sender(filtered[0]):
                sender_part, content_part = MacOSWeComAdapter._split_inline_sender(filtered[0])
                sender = sender_part or sender
                pieces = [content_part] if content_part else []
                sender_detected = bool(sender_part)
            else:
                pieces = filtered

            cleaned_pieces = []
            for piece in pieces:
                text = MacOSWeComAdapter._normalize_message_piece(piece)
                if not text:
                    continue
                cleaned_pieces.append(text)
            if not cleaned_pieces:
                continue

            starts_new_block = (
                current_block is None
                or sender_detected
                or (sender and sender != last_sender)
                or bool(time_tokens)
            )
            if starts_new_block:
                resolved_sender = sender or last_sender or ""
                is_from_self = bool(resolved_sender) and (resolved_sender == self_name or resolved_sender.startswith(self_name))
                current_block = MessageBlock(
                    sender=resolved_sender,
                    lines=[],
                    is_from_self=is_from_self,
                    timestamp_hint=current_timestamp_hint,
                )
                blocks.append(current_block)

            for piece in cleaned_pieces:
                if current_block is None:
                    continue
                if MacOSWeComAdapter._line_already_present(current_block.lines, piece):
                    continue
                current_block.lines.append(piece)

            if sender:
                last_sender = sender

        messages: list[ChatMessage] = []
        for block in blocks:
            if not block.lines:
                continue
            message = block.to_chat_message()
            message.text = MacOSWeComAdapter._normalize_text(message.text)
            if not message.text:
                continue
            if not message.sender:
                message.sender = "unknown_sender"
            messages.append(message)
        get_logger("adapters.macos_wecom").debug(
            "coerced messages conversation=%s rows=%d blocks=%d messages=%d",
            conversation_name,
            len(rows),
            len(blocks),
            len(messages),
        )
        return messages

    @staticmethod
    def _line_already_present(lines: list[str], candidate: str) -> bool:
        normalized = candidate.strip()
        if not normalized:
            return True
        for existing in lines:
            if normalized == existing or normalized in existing or existing in normalized:
                return True
        return False

    def _find_input_node(self, window):
        container = self._find_chat_content_container(window)
        if container is None:
            self.logger.warning("chat content container not found for input search, falling back to full window scan")
            container = window
        window_summary = self.summarize_node(window)
        container_summary = self.summarize_node(container)

        input_candidates = []
        fallback_candidates = []
        for _, node in self.iter_tree(container, 0, 6):
            summary = self.summarize_node(node)
            text = summary.joined_text()
            raw_debug = " | ".join(filter(None, [summary.title, summary.value, summary.description, summary.subrole]))
            area = summary.width * summary.height
            position_score = summary.y + summary.x * 0.01
            in_lower_half = summary.y >= (window_summary.y + window_summary.height * 0.45) if window_summary.height > 0 else False
            in_right_side = summary.x >= (window_summary.x + window_summary.width * 0.25) if window_summary.width > 0 else False
            in_chat_lower_area = summary.y >= (container_summary.y + container_summary.height * 0.55) if container_summary.height > 0 else False
            wide_enough_for_editor = summary.width >= max(container_summary.width * 0.45, 260.0) if container_summary.width > 0 else summary.width >= 260.0
            too_high = summary.y <= (container_summary.y + container_summary.height * 0.35) if container_summary.height > 0 else False
            looks_like_search = any(token in raw_debug for token in ("搜索", "Search", "查找"))

            if summary.role not in {"AXTextArea", "AXTextField", "AXGroup", "AXScrollArea"}:
                continue
            if area <= 0:
                continue
            if looks_like_search:
                self.logger.debug(
                    "skip input candidate because it looks like search role=%s x=%.1f y=%.1f width=%.1f height=%.1f debug=%s",
                    summary.role,
                    summary.x,
                    summary.y,
                    summary.width,
                    summary.height,
                    raw_debug,
                )
                continue
            if summary.role == "AXTextField" and too_high and summary.height <= 60:
                self.logger.debug(
                    "skip top text field candidate role=%s x=%.1f y=%.1f width=%.1f height=%.1f debug=%s",
                    summary.role,
                    summary.x,
                    summary.y,
                    summary.width,
                    summary.height,
                    raw_debug,
                )
                continue

            # 优先命中真实输入控件特征，比如 WEWInputTextView / 文本输入区
            if "文本输入区" in raw_debug or "WEWInputTextView" in raw_debug:
                input_candidates.append(
                    (
                        6,
                        int(in_chat_lower_area),
                        int(wide_enough_for_editor),
                        int(in_lower_half),
                        int(in_right_side),
                        position_score,
                        area,
                        node,
                        raw_debug,
                    )
                )
                continue

            if summary.role == "AXTextArea" and not text and in_chat_lower_area and wide_enough_for_editor:
                input_candidates.append(
                    (
                        5,
                        int(in_chat_lower_area),
                        int(wide_enough_for_editor),
                        int(in_lower_half),
                        int(in_right_side),
                        position_score,
                        area,
                        node,
                        raw_debug,
                    )
                )
                continue

            if summary.role in {"AXTextArea", "AXTextField"} and not text and in_lower_half and in_right_side:
                fallback_candidates.append(
                    (
                        4,
                        int(in_chat_lower_area),
                        int(wide_enough_for_editor),
                        int(in_lower_half),
                        int(in_right_side),
                        position_score,
                        area,
                        node,
                        raw_debug,
                    )
                )
                continue

            if summary.role in {"AXTextArea", "AXTextField"}:
                fallback_candidates.append(
                    (
                        1,
                        int(in_chat_lower_area),
                        int(wide_enough_for_editor),
                        int(in_lower_half),
                        int(in_right_side),
                        position_score,
                        area,
                        node,
                        raw_debug,
                    )
                )

        if input_candidates:
            input_candidates.sort(key=lambda item: item[:7], reverse=True)
            selected = input_candidates[0]
            self.logger.debug(
                "selected input node role=%s x=%.1f y=%.1f area=%.1f debug=%s candidates=%s",
                self.summarize_node(selected[7]).role,
                self.summarize_node(selected[7]).x,
                self.summarize_node(selected[7]).y,
                selected[6],
                selected[8],
                [
                    (score, chat_lower, wide, lower, right, round(pos, 1), round(area, 1), debug)
                    for score, chat_lower, wide, lower, right, pos, area, _, debug in input_candidates[:8]
                ],
            )
            return selected[7]

        if fallback_candidates:
            fallback_candidates.sort(key=lambda item: item[:7], reverse=True)
            selected = fallback_candidates[0]
            self.logger.debug(
                "fallback input node role=%s x=%.1f y=%.1f area=%.1f debug=%s candidates=%s",
                self.summarize_node(selected[7]).role,
                self.summarize_node(selected[7]).x,
                self.summarize_node(selected[7]).y,
                selected[6],
                selected[8],
                [
                    (score, chat_lower, wide, lower, right, round(pos, 1), round(area, 1), debug)
                    for score, chat_lower, wide, lower, right, pos, area, _, debug in fallback_candidates[:8]
                ],
            )
            return selected[7]

        self.logger.warning("failed to find input node under chat container")
        return None

    def _find_send_button(self, window):
        container = self._find_chat_content_container(window)
        if container is None:
            self.logger.warning("chat content container not found for send button search, falling back to full window scan")
            container = window

        for _, node in self.iter_tree(container, 0, 6):
            summary = self.summarize_node(node)
            text = summary.joined_text()
            if "发送" in text or "Send" in text:
                return node
        return None

    def _find_sidebar_filter_table(self, window):
        for _, node in self.iter_tree(window, 0, 4):
            summary = self.summarize_node(node)
            if summary.role != "AXTable":
                continue
            row_texts = self._extract_table_rows(node, drop_noise=False)
            if not row_texts:
                continue
            has_unread = any("未读" in row for row in row_texts)
            has_at_me = any("@我" in row for row in row_texts)
            if has_unread and has_at_me:
                return node
        return None

    def _extract_sidebar_filter_rows(self, window) -> list[list[str]]:
        table = self._find_sidebar_filter_table(window)
        if table is None:
            return []
        return self._extract_table_rows(table, drop_noise=False)

    def _collect_sidebar_table_debug(self, window, target_text: str, emit=None) -> list[dict]:
        tables: list[dict] = []
        table_index = 0
        for _, node in self.iter_tree(window, 0, 5):
            summary = self.summarize_node(node)
            if summary.role != "AXTable":
                continue
            if emit is not None:
                emit(
                    {
                        "event": "table-scan-start",
                        "table_index": table_index,
                        "summary": asdict(summary),
                        "ax_children_count": len(self.safe_copy_attribute(node, kAXChildrenAttribute) or []),
                    }
                )
            row_texts = self._extract_table_rows(node, drop_noise=False)
            if not row_texts:
                if emit is not None:
                    emit({"event": "table-scan-empty", "table_index": table_index})
                table_index += 1
                continue
            table_info = {
                "table_index": table_index,
                "summary": asdict(summary),
                "row_count": len(row_texts),
                "preview_rows": [" | ".join(row[:4]) for row in row_texts[:8]],
                "matching_rows": [],
            }
            children = self._node_children(node)
            for row_idx, row in enumerate(children):
                row_summary = self.summarize_node(row)
                if row_summary.role != "AXRow":
                    continue
                texts = []
                for text in self._extract_texts_from_node(row):
                    normalized = self._normalize_text(text)
                    if not normalized or normalized in texts:
                        continue
                    texts.append(normalized)
                if any(target_text == text or target_text in text for text in texts):
                    table_info["matching_rows"].append(
                        {
                            "row_index": row_idx,
                            "texts": texts,
                            "row_summary": asdict(row_summary),
                            "row_debug": self._describe_node_for_debug(row),
                        }
                    )
                    if emit is not None:
                        emit(
                            {
                                "event": "table-row-match",
                                "table_index": table_index,
                                "row_index": row_idx,
                                "texts": texts,
                            }
                        )
            tables.append(table_info)
            if emit is not None:
                emit(
                    {
                        "event": "table-scan-finished",
                        "table_index": table_index,
                        "row_count": len(row_texts),
                        "match_count": len(table_info["matching_rows"]),
                    }
                )
            table_index += 1
        return tables

    def _find_sidebar_conversation_table(self, window):
        window_summary = self.summarize_node(window)
        candidates: list[tuple[tuple[int, int, int, float], object, dict[str, object]]] = []

        for _, node in self.iter_tree(window, 0, 5):
            summary = self.summarize_node(node)
            if summary.role != "AXTable":
                continue
            row_texts = self._extract_table_rows(node, drop_noise=False)
            if not row_texts:
                continue

            flat = [text for row in row_texts for text in row]
            normalized_rows = [row for row in row_texts if row]
            if not normalized_rows:
                continue
            if all(self._looks_like_filter_row(row) for row in normalized_rows):
                continue

            preview_like_count = sum(1 for row in normalized_rows if self._looks_like_conversation_preview_row(row))
            non_filter_rows = [row for row in normalized_rows if not self._looks_like_filter_row(row)]
            conversation_like_rows = [
                row
                for row in non_filter_rows
                if not self._looks_like_non_conversation_row(row) and self._extract_conversation_name_from_row_texts(row)
            ]
            conversation_like_count = len(conversation_like_rows)
            if conversation_like_count == 0:
                continue

            left_sidebar_like = (
                summary.x <= window_summary.x + max(420.0, window_summary.width * 0.45)
                and summary.width <= max(520.0, window_summary.width * 0.55)
            )
            if not left_sidebar_like:
                continue

            if "未读" in flat and "@我" in flat and conversation_like_count <= 2:
                continue

            debug_info = {
                "x": summary.x,
                "width": summary.width,
                "rows": len(normalized_rows),
                "preview_like_count": preview_like_count,
                "conversation_like_count": conversation_like_count,
                "preview_rows": [" | ".join(row[:4]) for row in normalized_rows[:5]],
            }
            score = (
                int(preview_like_count > 0),
                conversation_like_count,
                len(normalized_rows),
                summary.width,
            )
            candidates.append((score, node, debug_info))

        if not candidates:
            self.logger.debug("sidebar conversation table not found")
            return None

        candidates.sort(key=lambda item: item[0], reverse=True)
        best_score, best_node, best_debug = candidates[0]
        self.logger.debug(
            "selected sidebar list table score=%s rows=%s preview_rows=%s fallback_candidates=%d",
            best_score,
            best_debug.get("rows"),
            best_debug.get("preview_rows"),
            len(candidates),
        )
        return best_node

    def _verify_sidebar_filter_behavior(
        self,
        label: str,
        before_rows: list[list[str]],
        before_preview: list[str],
        max_wait_seconds: float = 1.0,
    ) -> dict:
        deadline = time.perf_counter() + max_wait_seconds
        previous_preview: list[str] | None = None
        previous_row_count: int | None = None
        stable_hits = 0
        last_preview: list[str] = []
        last_row_count = 0
        before_count = len(before_rows)

        while time.perf_counter() < deadline:
            _, window = self._resolve_window()
            current_rows = self._extract_conversation_list_rows(window)
            current_preview = self._conversation_preview_names(current_rows)
            row_count = len(current_rows)
            if current_preview == previous_preview and row_count == previous_row_count:
                stable_hits += 1
            else:
                stable_hits = 1
            previous_preview = list(current_preview)
            previous_row_count = row_count
            last_preview = list(current_preview)
            last_row_count = row_count
            if stable_hits >= 2:
                break
            time.sleep(0.08)

        if label == "未读":
            verified = last_row_count > 0 and bool(last_preview)
            reason = "unread_list_ready" if verified else "unread_list_empty_or_unstable"
        elif label == "单聊":
            verified = last_row_count >= max(3, before_count + 1) or (
                last_row_count >= 3 and last_preview != before_preview
            )
            reason = "single_list_ready" if verified else "single_list_not_confirmed"
        else:
            verified = last_row_count > 0
            reason = "list_ready" if verified else "list_empty_or_unstable"

        self.logger.info(
            "sidebar-filter verify label=%s before_count=%d after_count=%d stable_hits=%d preview=%s verified=%s reason=%s",
            label,
            before_count,
            last_row_count,
            stable_hits,
            last_preview[:3],
            verified,
            reason,
        )
        return {
            "verified": verified,
            "reason": reason,
            "stable_preview": last_preview,
            "row_count": last_row_count,
        }

    def _extract_conversation_list_rows(self, window) -> list[list[str]]:
        table = self._find_sidebar_conversation_table(window)
        if table is None:
            return []
        return self._extract_table_rows(table, drop_noise=False)

    def _extract_selected_sidebar_conversation_name(self, window) -> str | None:
        table = self._find_sidebar_conversation_table(window)
        if table is None:
            return None
        for row in self._node_children(table):
            row_summary = self.summarize_node(row)
            if row_summary.role != "AXRow":
                continue
            if self._is_node_selected(row) is not True:
                continue
            texts: list[str] = []
            for text in self._extract_texts_from_node(row):
                normalized = self._normalize_text(text)
                if not normalized or normalized in texts:
                    continue
                texts.append(normalized)
            for candidate in texts:
                if self._looks_like_noise(candidate):
                    continue
                if candidate in {"静音", "置顶", "未读"}:
                    continue
                return candidate
        return None

    def _find_sidebar_row(self, window, label: str):
        table = self._find_sidebar_filter_table(window)
        if table is None:
            return None
        return self._find_row_in_table_by_text(table, label)

    def _find_conversation_row(self, window, name: str):
        table = self._find_sidebar_conversation_table(window)
        if table is None:
            return None
        return self._find_row_in_table_by_text(table, name)

    def _find_first_conversation_row(self, window):
        table = self._find_sidebar_conversation_table(window)
        if table is None:
            return None, None
        for row in self._node_children(table):
            summary = self.summarize_node(row)
            if summary.role != "AXRow":
                continue
            texts: list[str] = []
            for text in self._extract_texts_from_node(row):
                normalized = self._normalize_text(text)
                if not normalized or normalized in texts:
                    continue
                texts.append(normalized)
            if not texts:
                continue
            if self._looks_like_non_conversation_row(texts):
                continue
            selected_name = self._extract_conversation_name_from_row_texts(texts)
            if not selected_name:
                continue
            return row, selected_name
        return None, None

    def _find_row_in_table_by_text(self, table, target_text: str):
        normalized_target = self._normalize_text(target_text)
        children = self._node_children(table)
        fuzzy_match = None
        for row in children:
            summary = self.summarize_node(row)
            if summary.role != "AXRow":
                continue
            texts = []
            for text in self._extract_texts_from_node(row):
                normalized = self._normalize_text(text)
                if not normalized or normalized in texts:
                    continue
                texts.append(normalized)
            if any(text == normalized_target for text in texts):
                return row
            if fuzzy_match is None and any(normalized_target in text for text in texts):
                fuzzy_match = row
        return fuzzy_match

    def _extract_conversation_name_from_row_texts(self, texts: list[str]) -> str | None:
        for candidate in texts:
            normalized = self._normalize_text(candidate)
            if not normalized:
                continue
            if self._looks_like_noise(normalized):
                continue
            if normalized in {"静音", "置顶", "未读"}:
                continue
            return normalized
        return None

    def _press_node_until_state_change(
        self,
        target_name: str,
        node,
        before_state,
        expect_conversation_change: bool = False,
        expect_active_name: str | None = None,
        expect_selected_conversation_row=None,
        target_text: str | None = None,
        expect_selected_sidebar_filter: bool = False,
    ) -> list[dict]:
        attempts: list[dict] = []
        for method in self._build_press_candidates(node, target_text=target_text):
            attempt_started_at = time.perf_counter()
            self._guard_checkpoint(f"执行自动化点击前：{method['method']}")
            self._invoke_press_candidate(method)
            time.sleep(0.12)
            changed = False
            selected_after = None
            if expect_selected_sidebar_filter:
                _, current_window = self._resolve_window()
                current_row = self._find_sidebar_row(current_window, target_name)
                selected_after = self._is_node_selected(current_row) if current_row is not None else None
                changed = selected_after is True
            elif expect_conversation_change:
                _, current_window = self._resolve_window()
                current_rows = self._extract_conversation_list_rows(current_window)
                current_row = self._find_sidebar_row(current_window, target_name)
                selected_after = self._is_node_selected(current_row) if current_row is not None else None
                changed = self._has_meaningful_conversation_change(before_state, current_rows) or selected_after is True
            elif expect_active_name is not None:
                if expect_selected_conversation_row is not None:
                    selected_after = self._is_node_selected(expect_selected_conversation_row)
                    if selected_after is True:
                        changed = True
                if not changed:
                    current_name = self._extract_selected_conversation_name_fast(expect_active_name)
                    changed = current_name == expect_active_name
            attempts.append(
                {
                    "method": method["method"],
                    "changed": changed,
                    "selected_after": selected_after,
                    "candidate": self._serialize_press_candidate(method),
                    "duration_seconds": round(time.perf_counter() - attempt_started_at, 3),
                }
            )
            self.logger.debug(
                "press-attempt finished target=%s method=%s changed=%s duration=%.3fs",
                target_name,
                method["method"],
                changed,
                time.perf_counter() - attempt_started_at,
            )
            if changed:
                return attempts
        return attempts

    def _extract_active_conversation_name_fast(self, expected_name: str | None = None) -> str | None:
        _, window = self._resolve_window()
        selected_sidebar_name = self._extract_selected_sidebar_conversation_name(window)
        if expected_name:
            normalized_expected = self._normalize_text(expected_name)
            normalized_selected = self._normalize_text(selected_sidebar_name or "")
            if normalized_selected == normalized_expected:
                self.logger.debug(
                    "fast active conversation resolved from selected sidebar row expected=%s selected=%s",
                    expected_name,
                    selected_sidebar_name,
                )
                return selected_sidebar_name
        return self._extract_active_conversation_name(window)

    def _extract_selected_conversation_name_fast(self, expected_name: str | None = None) -> str | None:
        _, window = self._resolve_window()
        selected_sidebar_name = self._extract_selected_sidebar_conversation_name(window)
        if not expected_name:
            return selected_sidebar_name
        normalized_expected = self._normalize_text(expected_name)
        normalized_selected = self._normalize_text(selected_sidebar_name or "")
        if normalized_selected == normalized_expected:
            self.logger.debug(
                "fast selected sidebar conversation matched expected=%s selected=%s",
                expected_name,
                selected_sidebar_name,
            )
            return selected_sidebar_name
        return None

    def _build_press_candidates(self, node, target_text: str | None = None) -> list[dict]:
        candidates: list[dict] = []
        if target_text:
            text_summary = self._find_text_summary(node, target_text)
            if text_summary is not None and text_summary.width > 0 and text_summary.height > 0:
                candidates.append({"method": "text_mouse_click", "summary": text_summary, "kind": "mouse"})

        candidates.append({"method": "row_press", "node": node, "kind": "axpress"})
        children = self._node_children(node)
        for child in children:
            candidates.append({"method": "child_press", "node": child, "kind": "axpress"})

        clickable = self._find_clickable_descendant(node)
        if clickable is not None:
            candidates.append({"method": "descendant_press", "node": clickable, "kind": "axpress"})

        target_summary = self._find_click_target_summary(node)
        if target_summary is not None and target_summary.width > 0 and target_summary.height > 0:
            candidates.append({"method": "mouse_click", "summary": target_summary, "kind": "mouse"})
        return candidates

    def _describe_press_candidates(self, node, target_text: str | None = None) -> list[dict]:
        return [self._serialize_press_candidate(candidate) for candidate in self._build_press_candidates(node, target_text=target_text)]

    def _serialize_press_candidate(self, candidate: dict) -> dict:
        payload = {
            "method": candidate.get("method"),
            "kind": candidate.get("kind"),
        }
        summary = candidate.get("summary")
        if summary is not None:
            payload["summary"] = asdict(summary)
        node = candidate.get("node")
        if node is not None:
            payload["node_summary"] = asdict(self.summarize_node(node))
            payload["node_raw_attributes"] = self._collect_raw_geometry_attributes(node)
        return payload

    def _invoke_press_candidate(self, candidate: dict) -> None:
        if candidate["kind"] == "axpress":
            try:
                AXUIElementPerformAction(candidate["node"], kAXPressAction)
            except Exception:
                self.logger.exception("failed to invoke AXPress candidate '%s'", candidate.get("method"))
                pass
            self._guard_note_agent_action()
            return
        if candidate["kind"] == "mouse":
            self._activate_wecom()
            summary = candidate["summary"]
            self._post_left_click(summary.center_x(), summary.center_y())
            self._guard_note_agent_action()
            return

    @staticmethod
    def _has_meaningful_conversation_change(before_rows: list[list[str]], after_rows: list[list[str]]) -> bool:
        if not before_rows or not after_rows:
            return False
        before = MacOSWeComAdapter._normalize_conversation_rows(before_rows)
        after = MacOSWeComAdapter._normalize_conversation_rows(after_rows)
        if not before or not after:
            return False
        return before != after

    def _find_clickable_descendant(self, node):
        for _, child in self.iter_tree(node, 0, 3):
            if child is node:
                continue
            actions = self.safe_copy_attribute(child, "AXActions") or []
            if kAXPressAction in actions:
                return child
        return None

    def _find_click_target_summary(self, node) -> NodeSummary | None:
        candidates: list[NodeSummary] = []
        for _, child in self.iter_tree(node, 0, 3):
            summary = self.summarize_node(child)
            if summary.width <= 0 or summary.height <= 0:
                continue
            if summary.role in {"AXCell", "AXStaticText", "AXTextArea", "AXTextField", "AXRow"} or summary.joined_text():
                candidates.append(summary)
        if not candidates:
            return None
        candidates.sort(key=lambda item: item.width * item.height, reverse=True)
        return candidates[0]

    def _find_text_summary(self, node, target_text: str) -> NodeSummary | None:
        normalized_target = self._normalize_text(target_text)
        for _, child in self.iter_tree(node, 0, 4):
            summary = self.summarize_node(child)
            text = self._normalize_text(summary.joined_text())
            if summary.role not in {"AXStaticText", "AXTextField", "AXTextArea"}:
                continue
            if text != normalized_target:
                continue
            if summary.width <= 0 or summary.height <= 0:
                continue
            return summary
        return None

    def _is_node_selected(self, node) -> bool | None:
        if node is None:
            return None
        value = self.safe_copy_attribute(node, "AXSelected")
        if value is None:
            return None
        try:
            return bool(value)
        except Exception:
            self.logger.exception("failed to coerce AXSelected value to bool")
            return None

    @staticmethod
    def _preview_conversation_rows(rows: list[list[str]]) -> list[str]:
        preview = []
        for row in rows[:5]:
            if not row:
                continue
            preview.append(" | ".join(row[:3]))
        return preview

    @staticmethod
    def _conversation_preview_names(rows: list[list[str]], limit: int = 3) -> list[str]:
        names: list[str] = []
        for row in rows:
            if not row:
                continue
            first = row[0].strip()
            if not first:
                continue
            names.append(first)
            if len(names) >= limit:
                break
        return names

    def _wait_conversation_preview_stable(self, before_preview: list[str], max_wait_seconds: float = 1.2) -> list[str]:
        deadline = time.perf_counter() + max_wait_seconds
        previous_preview: list[str] | None = None
        while time.perf_counter() < deadline:
            _, window = self._resolve_window()
            current_rows = self._extract_conversation_list_rows(window)
            current_preview = self._conversation_preview_names(current_rows)
            if not current_preview:
                time.sleep(0.08)
                continue
            if previous_preview is not None and current_preview == previous_preview:
                if current_preview != before_preview or not before_preview:
                    self.logger.debug(
                        "conversation preview stabilized preview=%s before_preview=%s",
                        current_preview,
                        before_preview,
                    )
                    return current_preview
            previous_preview = current_preview
            time.sleep(0.08)
        self.logger.debug(
            "conversation preview did not stabilize within timeout last_preview=%s before_preview=%s",
            previous_preview or [],
            before_preview,
        )
        return previous_preview or []

    @staticmethod
    def _normalize_conversation_rows(rows: list[list[str]]) -> list[list[str]]:
        normalized_rows: list[list[str]] = []
        for row in rows:
            cleaned = []
            for item in row:
                text = item.strip()
                if MacOSWeComAdapter._is_time_separator(text):
                    continue
                if text in {"刚刚", "昨天", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"}:
                    continue
                if text.endswith("分钟前") or text.endswith("小时前"):
                    continue
                cleaned.append(text)
            if cleaned:
                normalized_rows.append(cleaned)
        return normalized_rows

    def _set_node_value(self, node, text: str) -> bool:
        try:
            error = AXUIElementSetAttributeValue(node, kAXValueAttribute, text)
            return error == 0
        except Exception:
            self.logger.exception("failed to set node AXValue")
            return False

    def _extract_point(self, value) -> tuple[float, float]:
        if value is None:
            return 0.0, 0.0
        try:
            value_type = AXValueGetType(value)
            point = AXValueGetValue(value, value_type, None)
            return self._coerce_point_like(point)
        except Exception:
            self.logger.exception("failed to extract AX point")
            return 0.0, 0.0
        return 0.0, 0.0

    def _extract_size(self, value) -> tuple[float, float]:
        if value is None:
            return 0.0, 0.0
        try:
            value_type = AXValueGetType(value)
            size = AXValueGetValue(value, value_type, None)
            return self._coerce_size_like(size)
        except Exception:
            self.logger.exception("failed to extract AX size")
            return 0.0, 0.0
        return 0.0, 0.0

    def _extract_frame(self, value) -> tuple[float, float, float, float]:
        if value is None:
            return 0.0, 0.0, 0.0, 0.0
        try:
            value_type = AXValueGetType(value)
            frame = AXValueGetValue(value, value_type, None)
            if isinstance(frame, (tuple, list)) and len(frame) >= 2 and isinstance(frame[0], bool):
                if not frame[0]:
                    return 0.0, 0.0, 0.0, 0.0
                frame = frame[1]
            if frame is None:
                return 0.0, 0.0, 0.0, 0.0
            if hasattr(frame, "origin") and hasattr(frame, "size"):
                x, y = self._coerce_point_like(frame.origin)
                width, height = self._coerce_size_like(frame.size)
                return (x, y, width, height)
            if isinstance(frame, (tuple, list)) and len(frame) >= 2:
                origin = frame[0]
                size = frame[1]
                x, y = self._coerce_point_like(origin)
                width, height = self._coerce_size_like(size)
                if width == 0.0 and height == 0.0 and len(frame) >= 4:
                    return (
                        self._coerce_scalar(frame[0]),
                        self._coerce_scalar(frame[1]),
                        self._coerce_scalar(frame[2]),
                        self._coerce_scalar(frame[3]),
                    )
                return (x, y, width, height)
        except Exception:
            self.logger.exception("failed to extract AX frame")
            return 0.0, 0.0, 0.0, 0.0
        return 0.0, 0.0, 0.0, 0.0

    def _coerce_point_like(self, value) -> tuple[float, float]:
        if value is None:
            return 0.0, 0.0
        if isinstance(value, (tuple, list)) and len(value) >= 2 and isinstance(value[0], bool):
            if not value[0]:
                return 0.0, 0.0
            return self._coerce_point_like(value[1])
        if hasattr(value, "pointValue"):
            try:
                return self._coerce_point_like(value.pointValue())
            except Exception:
                self.logger.exception("failed to coerce pointValue")
        if hasattr(value, "x") and hasattr(value, "y"):
            return float(value.x), float(value.y)
        if isinstance(value, (tuple, list)) and len(value) >= 2:
            first = value[0]
            second = value[1]
            if self._is_scalar(first) and self._is_scalar(second):
                return float(first), float(second)
            if len(value) == 1:
                return self._coerce_point_like(value[0])
            if not self._is_scalar(first):
                return self._coerce_point_like(first)
        return 0.0, 0.0

    def _coerce_size_like(self, value) -> tuple[float, float]:
        if value is None:
            return 0.0, 0.0
        if isinstance(value, (tuple, list)) and len(value) >= 2 and isinstance(value[0], bool):
            if not value[0]:
                return 0.0, 0.0
            return self._coerce_size_like(value[1])
        if hasattr(value, "sizeValue"):
            try:
                return self._coerce_size_like(value.sizeValue())
            except Exception:
                self.logger.exception("failed to coerce sizeValue")
        if hasattr(value, "width") and hasattr(value, "height"):
            return float(value.width), float(value.height)
        if isinstance(value, (tuple, list)) and len(value) >= 2:
            first = value[0]
            second = value[1]
            if self._is_scalar(first) and self._is_scalar(second):
                return float(first), float(second)
            if len(value) == 1:
                return self._coerce_size_like(value[0])
            if not self._is_scalar(first):
                return self._coerce_size_like(first)
        return 0.0, 0.0

    @staticmethod
    def _is_scalar(value) -> bool:
        return isinstance(value, (int, float))

    @staticmethod
    def _coerce_scalar(value) -> float:
        if isinstance(value, (int, float)):
            return float(value)
        return 0.0

    @staticmethod
    def _normalize_text(text: str) -> str:
        return "\n".join(line.strip() for line in text.splitlines() if line.strip()).strip()

    @staticmethod
    def _is_time_separator(text: str) -> bool:
        normalized = text.strip()
        return any(pattern.match(normalized) for pattern in TIME_PATTERNS)

    @staticmethod
    def _extract_sender_from_line(text: str) -> str | None:
        line = text.strip()
        if not line or "\n" in line or len(line) > 40:
            return None
        if line.startswith("@"):
            return None
        if any(pattern.match(line) for pattern in TIME_PATTERNS):
            return None
        if line.endswith(":") or line.endswith("："):
            return line[:-1].strip()
        if SENDER_LINE_PATTERN.match(line) and any(ch.isdigit() for ch in line):
            return line
        return None

    @staticmethod
    def _looks_like_noise(text: str) -> bool:
        normalized = text.strip()
        if not normalized:
            return True
        if any(token in normalized for token in TOOLBAR_TOKENS):
            return True
        if normalized in {"群公告", "群成员·31", "外部", "内部聊天", "单聊", "群聊", "未读", "@我"}:
            return True
        return False

    @staticmethod
    def _looks_like_non_conversation_row(row: list[str]) -> bool:
        if not row:
            return True
        first = row[0].strip() if row and row[0] else ""
        joined = " | ".join(item.strip() for item in row if item and item.strip())
        if not first or not joined:
            return True
        if "工作签名" in first or "工作签名" in joined:
            return True
        if first.startswith("工作签名") or joined.startswith("工作签名"):
            return True
        return False

    @staticmethod
    def _looks_like_non_text_marker(text: str) -> bool:
        normalized = text.strip()
        if not normalized:
            return True
        if normalized in {"[表情]", "[文件]", "[链接]"}:
            return True
        return False

    @staticmethod
    def _looks_like_row_action(text: str) -> bool:
        normalized = text.strip()
        if not normalized:
            return True
        if normalized in {"按钮", "按鈕", "button", "引用消息", "消息引用"}:
            return True
        return False

    @staticmethod
    def _normalize_message_piece(text: str) -> str:
        normalized = MacOSWeComAdapter._normalize_text(text)
        if not normalized:
            return ""

        replacements = {
            "[图片]": "【图片】",
            "图片": "【图片】",
            "图像": "【图片】",
        }
        if normalized in replacements:
            return replacements[normalized]
        for marker, placeholder in replacements.items():
            normalized = normalized.replace(marker, placeholder)
        if MacOSWeComAdapter._looks_like_non_text_marker(normalized):
            return ""
        return normalized

    @staticmethod
    def _looks_like_sender_name(text: str) -> bool:
        normalized = text.strip()
        if not normalized or len(normalized) > 32:
            return False
        if "\n" in normalized:
            return False
        if any(pattern.match(normalized) for pattern in TIME_PATTERNS):
            return False
        if normalized.startswith("@"):
            return False
        if normalized.endswith(("。", "？", "！", "，", ",", "：", ":", ";", "；")):
            return False
        if any(ch in normalized for ch in "[]"):
            return False
        return bool(STRICT_SENDER_PATTERN.match(normalized))

    @staticmethod
    def _looks_like_structured_sender(summary: NodeSummary, text: str) -> bool:
        normalized = text.strip()
        if not MacOSWeComAdapter._looks_like_sender_name(normalized):
            return False
        if summary.role == "AXButton":
            return True
        if summary.role == "AXTextField" and len(normalized) <= 24:
            return True
        return False

    @staticmethod
    def _looks_like_structured_sender_token(token: MessageRowToken) -> bool:
        if not MacOSWeComAdapter._looks_like_sender_name(token.text):
            return False
        if token.role == "AXButton":
            return True
        if token.role == "AXTextField" and len(token.text.strip()) <= 24:
            return True
        return False

    @staticmethod
    def _looks_like_inline_sender(text: str) -> bool:
        if "\n" in text:
            return False
        for sep in ("：", ":"):
            if sep not in text:
                continue
            prefix, _ = text.split(sep, 1)
            if MacOSWeComAdapter._looks_like_sender_name(prefix.strip()):
                return True
        return False

    @staticmethod
    def _looks_like_conversation_preview_row(row: list[str]) -> bool:
        if len(row) < 2:
            return False
        has_preview = any(":" in item or "：" in item or item.startswith("[") for item in row[1:])
        has_time = any(MacOSWeComAdapter._is_time_separator(item) or item.endswith("前") or item in {"昨天", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日", "刚刚"} for item in row)
        return has_preview and has_time

    @staticmethod
    def _looks_like_filter_row(row: list[str]) -> bool:
        normalized = [item.strip() for item in row if item and item.strip()]
        if not normalized:
            return True
        if len(normalized) == 1 and normalized[0] in {"未读", "@我", "单聊", "群聊", "内部聊天", "外部聊天", "标记"}:
            return True
        return False

    @staticmethod
    def _looks_like_single_chat_conversation_name(name: str) -> bool:
        normalized = name.strip()
        if not normalized:
            return False
        group_markers = ("群", "项目", "支持", "沟通", "讨论", "外部群")
        if any(marker in normalized for marker in group_markers):
            return False
        return True

    @staticmethod
    def _is_chat_time_separator(text: str) -> bool:
        normalized = text.strip()
        if MacOSWeComAdapter._is_time_separator(normalized):
            return True
        if re.match(r"^(昨天|今天|前天)\s+\d{1,2}:\d{2}$", normalized):
            return True
        if re.match(r"^星期[一二三四五六日天]\s+\d{1,2}:\d{2}$", normalized):
            return True
        if re.match(r"^\d{1,2}月\d{1,2}日(?:\s+\d{1,2}:\d{2})?$", normalized):
            return True
        return False

    @staticmethod
    def _split_inline_sender(text: str) -> tuple[str | None, str | None]:
        for sep in ("：", ":"):
            if sep in text:
                sender, content = text.split(sep, 1)
                sender = sender.strip()
                if not MacOSWeComAdapter._looks_like_sender_name(sender):
                    return None, text.strip() or None
                return sender or None, content.strip() or None
        return None, text.strip() or None

    @staticmethod
    def _looks_like_message_image(summary: NodeSummary) -> bool:
        if summary.width < 60 or summary.height < 60:
            return False
        text = summary.joined_text()
        if any(token in text for token in ("badge", "gray", "头像", "成员", "表情")):
            return False
        return True

    @staticmethod
    def _post_return_key() -> None:
        down = CGEventCreateKeyboardEvent(None, RETURN_KEY_CODE, True)
        up = CGEventCreateKeyboardEvent(None, RETURN_KEY_CODE, False)
        CGEventPost(kCGHIDEventTap, down)
        CGEventPost(kCGHIDEventTap, up)

    def _focus_input_node(self, window, input_node, stage: str, force_mouse: bool = False) -> None:
        self._activate_wecom()
        summary = self.summarize_node(input_node)
        self.logger.debug(
            "focusing input node stage=%s role=%s x=%.1f y=%.1f width=%.1f height=%.1f",
            stage,
            summary.role,
            summary.x,
            summary.y,
            summary.width,
            summary.height,
        )
        if not force_mouse:
            try:
                AXUIElementPerformAction(input_node, kAXPressAction)
                self._guard_note_agent_action()
                time.sleep(0.05)
            except Exception:
                self.logger.exception("failed to focus input node via AXPress stage=%s", stage)

        click_target = summary
        if click_target.width <= 0 or click_target.height <= 0:
            click_target = self._find_click_target_summary(input_node) or self._find_click_target_summary(window) or summary
        if click_target.width > 0 and click_target.height > 0:
            self.logger.debug(
                "clicking input focus target stage=%s center_x=%.1f center_y=%.1f",
                stage,
                click_target.center_x(),
                click_target.center_y(),
            )
            self._post_left_click(click_target.center_x(), click_target.center_y())
            self._guard_note_agent_action()
            time.sleep(0.05)
        else:
            self.logger.warning("no clickable geometry for input focus stage=%s", stage)

    def _is_input_cleared(self, input_node) -> bool:
        current_value = self._coerce_text(self.safe_copy_attribute(input_node, kAXValueAttribute)).strip()
        self.logger.debug("post-send input value=%r", current_value)
        return current_value == ""

    def _assert_active_conversation(self, expected_conversation_name: str, window) -> None:
        actual_name = self._extract_active_conversation_name(window) or ""
        normalized_expected = expected_conversation_name.strip().lower()
        normalized_actual = actual_name.strip().lower()
        self.logger.debug(
            "verifying active conversation before send expected=%s actual=%s",
            expected_conversation_name,
            actual_name,
        )
        if not normalized_expected:
            raise RuntimeError("发送前缺少目标会话名称，已中止发送。")
        if normalized_actual != normalized_expected and normalized_expected not in normalized_actual:
            raise RuntimeError(
                f"发送前检测到当前会话窗口不匹配，期望：{expected_conversation_name}，实际：{actual_name or 'unknown_conversation'}。"
            )

    @staticmethod
    def _post_left_click(x: float, y: float) -> None:
        point = CGPoint(x=x, y=y)
        down = CGEventCreateMouseEvent(None, kCGEventLeftMouseDown, point, 0)
        up = CGEventCreateMouseEvent(None, kCGEventLeftMouseUp, point, 0)
        CGEventPost(kCGHIDEventTap, down)
        CGEventPost(kCGHIDEventTap, up)

    def _guard_wait_until_idle(self, reason: str) -> None:
        if self.guard is None:
            return
        self.guard.wait_until_idle(reason)

    def _guard_checkpoint(self, reason: str) -> None:
        if self.guard is None:
            return
        self.guard.checkpoint(reason)

    def _guard_note_agent_action(self) -> None:
        if self.guard is None:
            return
        self.guard.note_agent_action()

    def _guard_begin_fast_window(self, duration_seconds: float) -> None:
        if self.guard is None:
            return
        self.guard.begin_fast_window(duration_seconds)

    @staticmethod
    def to_json(value: dict) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
