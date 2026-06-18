from __future__ import annotations

import time
from dataclasses import dataclass

from wecom_agent.activity_monitor import ActivityMonitor, UserActivitySnapshot


class AutomationGuardError(RuntimeError):
    pass


class UserActiveError(AutomationGuardError):
    pass


@dataclass
class AutomationGuardStatus:
    state: str
    snapshot: UserActivitySnapshot
    suppress_until: float


class AutomationGuard:
    def __init__(
        self,
        monitor: ActivityMonitor,
        idle_threshold_seconds: float,
        poll_interval_seconds: float = 0.2,
        max_wait_seconds: float = 10.0,
        activity_cancel_threshold_seconds: float = 1.0,
        agent_action_suppress_seconds: float = 0.8,
        enabled: bool = True,
    ) -> None:
        self.monitor = monitor
        self.idle_threshold_seconds = idle_threshold_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.max_wait_seconds = max_wait_seconds
        self.activity_cancel_threshold_seconds = activity_cancel_threshold_seconds
        self.agent_action_suppress_seconds = agent_action_suppress_seconds
        self.enabled = enabled
        self._suppress_until = 0.0
        self._fast_until = 0.0

    def snapshot(self) -> UserActivitySnapshot:
        return self.monitor.snapshot()

    def status(self) -> AutomationGuardStatus:
        snapshot = self.snapshot()
        state = "idle" if snapshot.is_idle else "active"
        if self._is_suppressed(snapshot.measured_at):
            state = "suppressed"
        return AutomationGuardStatus(
            state=state,
            snapshot=snapshot,
            suppress_until=self._suppress_until,
        )

    def wait_until_idle(self, reason: str, max_wait_seconds: float | None = None) -> UserActivitySnapshot:
        if not self.enabled:
            return self.snapshot()
        deadline = time.time() + (self.max_wait_seconds if max_wait_seconds is None else max_wait_seconds)
        while True:
            snapshot = self.snapshot()
            if snapshot.is_idle:
                return snapshot
            if time.time() >= deadline:
                raise UserActiveError(
                    f"用户仍在操作，未进入空闲窗口，已放弃执行：{reason}。"
                )
            time.sleep(self.poll_interval_seconds)

    def watch_until_idle(self, reason: str, max_wait_seconds: float | None = None) -> list[AutomationGuardStatus]:
        timeline: list[AutomationGuardStatus] = []
        if not self.enabled:
            timeline.append(self.status())
            return timeline
        deadline = time.time() + (self.max_wait_seconds if max_wait_seconds is None else max_wait_seconds)
        while True:
            status = self.status()
            timeline.append(status)
            if status.snapshot.is_idle:
                return timeline
            if time.time() >= deadline:
                raise UserActiveError(
                    f"用户仍在操作，未进入空闲窗口，已放弃执行：{reason}。"
                )
            time.sleep(self.poll_interval_seconds)

    def checkpoint(self, reason: str) -> UserActivitySnapshot:
        snapshot = self.snapshot()
        if not self.enabled:
            return snapshot
        if self._is_fast_window(snapshot.measured_at):
            return snapshot
        if self._is_suppressed(snapshot.measured_at):
            return snapshot
        if snapshot.idle_seconds < self.activity_cancel_threshold_seconds:
            raise UserActiveError(f"检测到新的用户操作，已中止当前自动化步骤：{reason}。")
        return snapshot

    def note_agent_action(self, suppress_seconds: float | None = None) -> None:
        duration = self.agent_action_suppress_seconds if suppress_seconds is None else suppress_seconds
        self._suppress_until = max(self._suppress_until, time.time() + duration)

    def begin_fast_window(self, duration_seconds: float) -> None:
        self._fast_until = max(self._fast_until, time.time() + max(0.0, duration_seconds))

    def end_fast_window(self) -> None:
        self._fast_until = 0.0

    def _is_suppressed(self, now: float) -> bool:
        return now < self._suppress_until

    def _is_fast_window(self, now: float) -> bool:
        return now < self._fast_until
