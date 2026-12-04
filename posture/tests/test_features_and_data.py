"""Thresholds, features, windowing and the training data."""
import numpy as np
import pytest

from posture.config import HIGH, LOW, MEDIUM
from posture.dataset import build_windows, load_readings, participant_summary
from posture.features import (
    FEATURE_NAMES, pitch_from_acceleration, reading_level, spike_filter, window_features, window_level,
)


@pytest.fixture(scope="module")
def readings():
    return load_readings()


@pytest.mark.parametrize("angle,level", [
    (-10, LOW), (0, LOW), (20.0, LOW),           # <=20 is Good
    (20.01, MEDIUM), (33, MEDIUM), (45.0, MEDIUM),
    (45.01, HIGH), (80, HIGH),                   # >45 is Critical
])
def test_dbr_thresholds(angle, level):
    assert reading_level(angle) == level


def test_single_spike_is_ignored_but_held_bend_counts():
    calm = [5.0] * 20
    spike = calm.copy()
    spike[10] = 70.0
    held = calm.copy()
    held[10:13] = [70.0, 70.0, 70.0]
    assert spike_filter(spike).max() == 5.0
    assert window_level(spike) == LOW
    assert window_level(held) == HIGH


def test_pitch_from_acceleration():
    assert pitch_from_acceleration(0, 0, 1) == pytest.approx(0.0)
    assert pitch_from_acceleration(1, 0, 0) == pytest.approx(90.0)
    assert pitch_from_acceleration(0.5, 0, np.sqrt(0.75)) == pytest.approx(30.0)


def test_window_features():
    t = np.arange(20) * 0.1
    a = 10 + 20 * t                     # bending forward at 20 deg/s
    f = window_features(a, t, with_exo=True)
    assert list(f) == FEATURE_NAMES
    assert f["slope"] == pytest.approx(20.0)
    assert f["movement_speed"] == pytest.approx(20.0)
    assert f["range"] == pytest.approx(38.0)
    assert f["condition_with_exo"] == 1.0
    assert f["frac_over_20"] == pytest.approx(0.7)


def test_participant_summary_matches_pdf(readings):
    s = participant_summary(readings)
    expected = {1: (251, 128, 99, "Bad"), 3: (314, 189, 102, "Bad"), 4: (492, 93, 0, "Good"),
                5: (388, 38, 1, "Good"), 6: (568, 187, 9, "Good"), 7: (956, 121, 0, "Good")}
    for p, (total, over20, over45, overall) in expected.items():
        row = s.loc[p]
        assert (row.total_readings, row.readings_over_20, row.readings_over_45, row.overall) == (total, over20, over45, overall)


def test_pdf_window_count(readings):
    """The PDF says 2-second blocks give 144 windows."""
    counts = readings.groupby(["Participant", "Condition", "Segment"]).size()
    assert int((counts // 20).sum()) == 144


def test_windows_target_is_the_next_two_seconds(readings):
    w = build_windows(readings)
    assert len(w) == 260
    assert set(w.next_level) == {LOW, MEDIUM, HIGH}
    # spot-check: recompute one target straight from the raw readings
    row = w.iloc[37]
    rec = readings[(readings.Participant == row.participant) & (readings.Condition == row.condition)
                   & (readings.Segment == row.segment)].reset_index(drop=True)
    start = int(np.where(np.isclose(rec.Timestamp, row.start_time))[0][0])
    assert window_level(rec.Y_Pitch[start + 20:start + 40]) == row.next_level
    assert window_level(rec.Y_Pitch[start:start + 20]) == row.current_level


def test_windows_never_cross_recordings(readings):
    w = build_windows(readings)
    for (p, c, s), g in w.groupby(["participant", "condition", "segment"]):
        rec = readings[(readings.Participant == p) & (readings.Condition == c) & (readings.Segment == s)]
        # the last window must still have a full 2 s "next" window inside the same recording
        assert len(g) == (len(rec) - 40) // 10 + 1
