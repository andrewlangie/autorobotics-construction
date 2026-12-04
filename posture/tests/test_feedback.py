"""The feedback rule, tested against every project requirement."""
import pytest

from posture.config import FEEDBACK_MESSAGES, HIGH, LOW, MEDIUM
from posture.feedback import FeedbackController

L, M, H = LOW, MEDIUM, HIGH


def run(seq, **kwargs):
    ctrl = FeedbackController(**kwargs)
    return [i for i, lv in enumerate(seq) if ctrl.update(lv) is not None], ctrl


def test_one_or_two_highs_never_trigger():
    assert run([H])[0] == []
    assert run([H, H])[0] == []


def test_three_consecutive_highs_trigger_on_the_third():
    fired, ctrl = run([H, H, H])
    assert fired == [2]
    assert ctrl.history[0].kind == "alert"
    assert ctrl.history[0].message == FEEDBACK_MESSAGES[HIGH]


@pytest.mark.parametrize("breaker", [L, M])
def test_low_or_medium_resets_the_count(breaker):
    fired, ctrl = run([H, H, breaker, H, H])
    assert fired == []
    assert ctrl.high_count == 2   # counting restarted after the breaker


def test_after_a_reset_three_new_highs_are_needed():
    assert run([H, H, M, H, H, H])[0] == [5]
    assert run([H, H, L, H, H, H])[0] == [5]


def test_medium_never_triggers_feedback():
    assert run([M] * 200)[0] == []
    assert run([M, H, M, H, M, H, M] * 20)[0] == []


def test_low_never_triggers_feedback():
    assert run([L] * 200)[0] == []


def test_sustained_high_alerts_once_then_reminds_every_10():
    fired, ctrl = run([H] * 25)
    assert fired == [2, 12, 22]
    assert [e.kind for e in ctrl.history] == ["alert", "reminder", "reminder"]


def test_reminders_can_be_switched_off():
    assert run([H] * 25, reminder_every=None)[0] == [2]


def test_new_streak_after_feedback_alerts_again():
    assert run([H, H, H, L, H, H, H], reminder_every=None)[0] == [2, 6]


def test_rejects_invalid_levels():
    with pytest.raises(ValueError):
        FeedbackController().update(3)
    with pytest.raises(ValueError):
        FeedbackController().update("High")
