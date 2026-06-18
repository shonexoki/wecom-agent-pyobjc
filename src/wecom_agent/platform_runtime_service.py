from __future__ import annotations

import time

from wecom_agent.logging_utils import get_logger
from wecom_agent.platform_interfaces import UnreadConversationProvider


class PlatformRuntimeService:
    def __init__(self, adapter: UnreadConversationProvider) -> None:
        self.adapter = adapter
        self.logger = get_logger("platform_runtime_service")

    def open_first_unread_conversation(self) -> dict:
        started_at = time.perf_counter()
        self.logger.info("phase-1 waiting for idle window before foreground interaction")
        if hasattr(self.adapter, "_guard_wait_until_idle"):
            self.adapter._guard_wait_until_idle("执行 run-once 前等待空闲窗口")
        if hasattr(self.adapter, "_guard_begin_fast_window"):
            self.adapter._guard_begin_fast_window(3.0)

        self.logger.info("phase-2 opening first unread conversation in foreground")
        phase2_started_at = time.perf_counter()
        try:
            filter_result = self.adapter.click_sidebar_filter("未读", fast=True)
        except RuntimeError as exc:
            reason_text = str(exc)
            if "未找到左侧分组：未读" in reason_text:
                self.logger.info(
                    "phase-2 unread filter not found in current UI tree, will treat as recoverable and retry later",
                )
                return {
                    "opened": False,
                    "reason": "未找到未读分组，可能是当前窗口结构变化或短暂未渲染完成",
                    "filter_result": {},
                    "selected_name": "",
                    "unread_filter_selected": False,
                }
            raise
        after_filter_at = time.perf_counter()
        behavior_verification = filter_result.get("behavior_verification") or {}
        self.logger.info(
            "phase-2 substep click-filter finished duration=%.3fs total_since_open_start=%.3fs selected_after=%s verified=%s reason=%s first_unread=%s",
            after_filter_at - phase2_started_at,
            after_filter_at - started_at,
            filter_result.get("selected_after"),
            behavior_verification.get("verified"),
            behavior_verification.get("reason"),
            filter_result.get("first_unread_name"),
        )

        stable_preview = filter_result.get("stable_preview") or []
        preferred_name = stable_preview[0] if stable_preview else None
        unread_filter_selected = bool(filter_result.get("selected_after") is True)
        unread_verified = bool(behavior_verification.get("verified"))
        if not unread_filter_selected or not unread_verified:
            self.logger.info(
                "phase-2 abort opening first unread because unread switch is not verified selected_after=%s verified=%s verify_reason=%s",
                filter_result.get("selected_after"),
                unread_verified,
                behavior_verification.get("reason"),
            )
            return {
                "opened": False,
                "reason": "未能成功切换到未读分组",
                "filter_result": filter_result,
                "selected_name": "",
                "unread_filter_selected": False,
            }

        if not preferred_name:
            self.logger.info(
                "phase-2 unread switch verified but preview is empty, fallback to direct first-row scan selected_after=%s verify_reason=%s",
                filter_result.get("selected_after"),
                behavior_verification.get("reason"),
            )

        try:
            result = self.adapter.open_first_conversation(preferred_name=preferred_name)
        except RuntimeError as exc:
            reason_text = str(exc)
            if "当前左侧会话列表为空" in reason_text:
                self.logger.info(
                    "phase-2 open-first returned empty list after unread switch selected_after=%s verified=%s preferred_name=%s",
                    filter_result.get("selected_after"),
                    unread_verified,
                    preferred_name,
                )
                return {
                    "opened": False,
                    "reason": "当前未读列表为空或尚未渲染完成",
                    "filter_result": filter_result,
                    "selected_name": "",
                    "unread_filter_selected": unread_filter_selected,
                }
            raise

        after_open_at = time.perf_counter()
        self.logger.info(
            "phase-2 substep open-first finished duration=%.3fs total_since_open_start=%.3fs",
            after_open_at - after_filter_at,
            after_open_at - started_at,
        )
        result["opened"] = True
        result["unread_filter_selected"] = unread_filter_selected
        return result

    def switch_back_to_single_chat(self) -> None:
        self.logger.info("phase-6 switching sidebar filter back to 单聊")
        if hasattr(self.adapter, "_guard_begin_fast_window"):
            self.adapter._guard_begin_fast_window(1.5)
        try:
            switch_back_result = self.adapter.click_sidebar_filter("单聊")
            self.logger.info(
                "run-once switched sidebar filter back to 单聊 selected_after=%s verified=%s reason=%s row_count=%s",
                switch_back_result.get("selected_after"),
                (switch_back_result.get("behavior_verification") or {}).get("verified"),
                (switch_back_result.get("behavior_verification") or {}).get("reason"),
                (switch_back_result.get("behavior_verification") or {}).get("row_count"),
            )
        except Exception:
            self.logger.exception("failed to switch sidebar filter back to 单聊 after run-once")

    def probe_more_unread_before_next_round(self) -> tuple[bool, str]:
        self.logger.info("run-until-done probing unread availability before next round")
        if hasattr(self.adapter, "_guard_begin_fast_window"):
            self.adapter._guard_begin_fast_window(1.5)

        try:
            filter_result = self.adapter.click_sidebar_filter("未读", fast=True)
            selected_after = bool(filter_result.get("selected_after") is True)
            preview = list(filter_result.get("stable_preview") or [])
            if not preview:
                preview = list(self.adapter.list_conversation_names(limit=3) or [])
                if not preview:
                    time.sleep(0.2)
                    preview = list(self.adapter.list_conversation_names(limit=3) or [])
            self.logger.info(
                "run-until-done unread probe result selected_after=%s preview=%s",
                selected_after,
                preview,
            )
            if not selected_after:
                return True, "未读探测未能确认已切到未读分组，保守继续下一轮"
            if not preview:
                return False, "未读列表已空，停止循环"
            return True, f"仍存在未读会话：{preview[0]}"
        except Exception as exc:
            self.logger.exception("run-until-done unread probe failed, will continue conservatively")
            return True, f"未读探测失败，保守继续下一轮：{exc}"
        finally:
            try:
                if hasattr(self.adapter, "_guard_begin_fast_window"):
                    self.adapter._guard_begin_fast_window(1.5)
                self.adapter.click_sidebar_filter("单聊")
            except Exception:
                self.logger.exception("failed to switch sidebar filter back to 单聊 after unread probe")
