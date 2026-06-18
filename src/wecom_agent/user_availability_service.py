from __future__ import annotations

from pathlib import Path

from wecom_agent.config import Settings
from wecom_agent.models import UserAvailabilityPolicy, UserAvailabilityStatus


class UserAvailabilityService:
    """Builds the current user availability policy from configuration.

    第一版先保持简单：
    - normal: 走当前逻辑
    - offline: AI 优先，无法准确回复时偏向实时联系，不建任务
    - unavailable: AI 优先，但不承接任务；无法准确回复时更明确地引导其它联系方式

    后续如果接日历、请假系统、OA 状态源，只需要替换这里的决策来源。
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base_dir = Path(__file__).resolve().parents[2]

    def build_policy(self) -> UserAvailabilityPolicy:
        runtime_settings = Settings.from_env(self.base_dir)
        raw_status = (runtime_settings.user_status or UserAvailabilityStatus.NORMAL.value).strip().lower()
        try:
            status = UserAvailabilityStatus(raw_status)
        except ValueError:
            status = UserAvailabilityStatus.NORMAL

        if status == UserAvailabilityStatus.OFFLINE:
            return UserAvailabilityPolicy(
                status=status,
                reason=runtime_settings.user_status_reason.strip(),
                allow_task_linkage=False,
                prefer_realtime_handoff_when_uncertain=True,
                contact_hint=runtime_settings.offline_contact_hint.strip(),
            )
        if status == UserAvailabilityStatus.UNAVAILABLE:
            return UserAvailabilityPolicy(
                status=status,
                reason=runtime_settings.user_status_reason.strip(),
                allow_task_linkage=False,
                prefer_realtime_handoff_when_uncertain=True,
                contact_hint=runtime_settings.unavailable_contact_hint.strip(),
            )
        return UserAvailabilityPolicy(
            status=UserAvailabilityStatus.NORMAL,
            reason=runtime_settings.user_status_reason.strip(),
            allow_task_linkage=True,
            prefer_realtime_handoff_when_uncertain=False,
            contact_hint="",
        )
