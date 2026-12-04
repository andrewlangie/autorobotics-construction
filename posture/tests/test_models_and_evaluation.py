"""Model testing is honest (no leakage) and the saved model works."""
import json

import numpy as np
import pandas as pd
import pytest
from sklearn.base import BaseEstimator, ClassifierMixin

from posture import config
from posture.dataset import build_windows, load_readings
from posture.evaluate import feedback_scores, lopo_predictions
from posture.features import FEATURE_NAMES
from posture.models import MODEL_FACTORIES, PersistenceBaseline, SafetyFloorHybrid
from posture.monitor import load_model


@pytest.fixture(scope="module")
def windows():
    return build_windows(load_readings())


class Spy(BaseEstimator, ClassifierMixin):
    """Remembers which rows it was trained on."""
    trained_on = []

    def fit(self, X, y):
        Spy.trained_on.append({tuple(r) for r in X})
        return self

    def predict(self, X):
        Spy.trained_on.append(("predict", {tuple(r) for r in X}))
        return np.zeros(len(X), dtype=int)


def test_leave_one_participant_out_never_trains_on_the_test_person(windows):
    Spy.trained_on = []
    lopo_predictions(Spy(), windows)
    calls = Spy.trained_on
    assert len(calls) == 2 * windows.participant.nunique()
    for fit_rows, (_, test_rows) in zip(calls[0::2], calls[1::2]):
        assert fit_rows.isdisjoint(test_rows)


def test_every_algorithm_runs(windows):
    X, y = windows[FEATURE_NAMES].to_numpy(), windows.next_level.to_numpy()
    for name, factory in MODEL_FACTORIES.items():
        preds = factory().fit(X, y).predict(X)
        assert set(preds) <= {0, 1, 2}, name
    assert len(MODEL_FACTORIES) >= 8


def test_safety_floor_never_forecasts_below_current_level(windows):
    X, y = windows[FEATURE_NAMES].to_numpy(), windows.next_level.to_numpy()
    hybrid = SafetyFloorHybrid(MODEL_FACTORIES["Logistic Regression"]()).fit(X, y)
    assert (hybrid.predict(X) >= PersistenceBaseline().predict(X)).all()


def test_feedback_scoring_on_a_tiny_example():
    w = pd.DataFrame({"participant": 1, "condition": "with", "segment": 1,
                      "start_time": np.arange(8.0), "next_level": [0, 2, 2, 2, 2, 0, 0, 0]})
    good = feedback_scores(w, np.array([0, 2, 2, 2, 2, 0, 0, 0]))
    assert (good["sustained_high_episodes"], good["episodes_caught"], good["false_alarms"]) == (1, 1, 0)
    late_and_wrong = feedback_scores(w, np.array([0, 0, 0, 0, 0, 2, 2, 2]))
    assert late_and_wrong["episodes_caught"] == 0 and late_and_wrong["false_alarms"] == 1
    assert feedback_scores(w, np.array([1] * 8))["alerts_fired"] == 0


def test_saved_model_and_metadata_match_the_code(windows):
    meta = json.loads(config.MODEL_METADATA_FILE.read_text())
    assert meta["features"] == FEATURE_NAMES
    assert meta["selected_model"] in MODEL_FACTORIES
    assert meta["high_streak_to_trigger"] == 3
    model = load_model()
    preds = model.predict(windows[FEATURE_NAMES].to_numpy()[:5])
    assert set(preds) <= {0, 1, 2}
