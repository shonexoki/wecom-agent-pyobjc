from __future__ import annotations

import time
from dataclasses import dataclass

from Quartz import (
    CGEventSourceSecondsSinceLastEventType,
    kCGAnyInputEventType,
    kCGEventSourceStateCombinedSessionState,
)


@dataclass
class UserActivitySnapshot:
    measured_at: float
    idle_seconds: float
    idle_threshold_seconds: float

    @property
    def is_idle(self) -> bool:
        return self.idle_seconds >= self.idle_threshold_seconds


class ActivityMonitor:
    def __init__(self, idle_threshold_seconds: float = 5.0) -> None:
        self.idle_threshold_seconds = idle_threshold_seconds

    def get_idle_seconds(self) -> float:
        idle_seconds = CGEventSourceSecondsSinceLastEventType(
            kCGEventSourceStateCombinedSessionState,
            kCGAnyInputEventType,
        )
        return max(0.0, float(idle_seconds))

    def snapshot(self) -> UserActivitySnapshot:
        return UserActivitySnapshot(
            measured_at=time.time(),
            idle_seconds=self.get_idle_seconds(),
            idle_threshold_seconds=self.idle_threshold_seconds,
        )
