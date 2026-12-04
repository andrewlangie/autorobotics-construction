"""Feedback decision logic (the "when do we speak up?" rule).

Rules:
  * Low    -> no feedback, High count goes back to 0.
  * Medium -> no feedback (never), High count goes back to 0.
  * High   -> add 1 to the count. Feedback fires only when the count
              reaches 3, i.e. three High predictions in a row.

What happens if the worker STAYS in a High posture after the alert?
We do not repeat the alert every second (that would be nagging; we
should prevent "technostress / alert overload").
Instead a reminder is given every REMINDER_EVERY further High predictions
in the same unbroken streak (about every 10 seconds). Set REMINDER_EVERY to
None to only ever alert once per streak.
"""
from dataclasses import dataclass, field
from typing import List, Optional

from posture.config import FEEDBACK_ACTIONS, FEEDBACK_MESSAGES, HIGH, HIGH_STREAK_TO_TRIGGER, RISK_NAMES

REMINDER_EVERY: Optional[int] = 10


@dataclass
class FeedbackEvent:
    kind: str            # "alert" (first one in a streak) or "reminder"
    level: str           # always "High"
    message: str
    action: str
    high_count: int      # how many High predictions in a row at that moment


@dataclass
class FeedbackController:
    streak_to_trigger: int = HIGH_STREAK_TO_TRIGGER
    reminder_every: Optional[int] = REMINDER_EVERY
    high_count: int = 0
    alerts_given: int = 0
    history: List[FeedbackEvent] = field(default_factory=list)

    def reset(self) -> None:
        self.high_count = 0

    def update(self, predicted_level: int) -> Optional[FeedbackEvent]:
        """Feed in one new prediction (0=Low, 1=Medium, 2=High).

        Returns a FeedbackEvent when feedback should be given now, else None.
        """
        if predicted_level not in (0, 1, 2):
            raise ValueError(f"predicted_level must be 0, 1 or 2, got {predicted_level!r}")

        if predicted_level != HIGH:
            self.high_count = 0          # Low or Medium breaks the streak; no feedback
            return None

        self.high_count += 1
        n = self.high_count
        if n < self.streak_to_trigger:
            return None
        if n == self.streak_to_trigger:
            kind = "alert"
        elif self.reminder_every and (n - self.streak_to_trigger) % self.reminder_every == 0:
            kind = "reminder"
        else:
            return None

        event = FeedbackEvent(
            kind=kind,
            level=RISK_NAMES[HIGH],
            message=FEEDBACK_MESSAGES[HIGH],
            action=FEEDBACK_ACTIONS[HIGH],
            high_count=n,
        )
        self.alerts_given += 1
        self.history.append(event)
        return event
