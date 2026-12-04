"""Leave-one-participant-out (LOPO) testing.

Train on 5 people, test on the 6th person (whom the model has never seen),
repeat for all 6, then score all of the held-out predictions together.
This is the honest test for "will it work on a new worker?".
"""
from typing import Dict, List

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.metrics import (
    accuracy_score, balanced_accuracy_score, confusion_matrix, f1_score, precision_recall_fscore_support,
)

from posture.config import HIGH, RISK_NAMES
from posture.features import FEATURE_NAMES
from posture.feedback import FeedbackController

LABELS = [0, 1, 2]
EARLY_TOLERANCE = 2   # an alert up to 2 windows (~2 s) before a true High episode still counts


def lopo_predictions(model, windows: pd.DataFrame) -> np.ndarray:
    """Out-of-sample prediction for every window (each from a model that never saw that person)."""
    X = windows[FEATURE_NAMES].to_numpy()
    y = windows["next_level"].to_numpy()
    groups = windows["participant"].to_numpy()
    preds = np.empty_like(y)
    for person in np.unique(groups):
        test = groups == person
        m = clone(model)
        m.fit(X[~test], y[~test])
        preds[test] = m.predict(X[test])
    return preds


def classification_scores(y_true: np.ndarray, y_pred: np.ndarray) -> Dict:
    p, r, f, s = precision_recall_fscore_support(y_true, y_pred, labels=LABELS, zero_division=0)
    return {
        "balanced_accuracy": float(balanced_accuracy_score(y_true, y_pred)),
        "macro_f1": float(f1_score(y_true, y_pred, labels=LABELS, average="macro", zero_division=0)),
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "per_class": {
            RISK_NAMES[i]: {"precision": float(p[i]), "recall": float(r[i]), "f1": float(f[i]), "support": int(s[i])}
            for i in LABELS
        },
        "confusion_matrix": confusion_matrix(y_true, y_pred, labels=LABELS).tolist(),
    }


def _runs_of_high(levels: List[int], min_len: int) -> List[tuple]:
    runs, start = [], None
    for i, lv in enumerate(list(levels) + [-1]):
        if lv == HIGH and start is None:
            start = i
        elif lv != HIGH and start is not None:
            if i - start >= min_len:
                runs.append((start, i - 1))
            start = None
    return runs


def feedback_scores(windows: pd.DataFrame, y_pred: np.ndarray) -> Dict:
    """Run predictions through the real feedback rule, recording by recording.

    * A "sustained High episode" = 3+ windows in a row whose true next-2-s
      level is High (what the rule is meant to catch).
    * Caught = a feedback alert fired during the episode or up to 2 s before it.
    * False alarm = a first alert fired when no true High was within +-2 windows.
    """
    df = windows.assign(pred=y_pred)
    episodes = caught = alerts = false_alarms = medium_feedback = 0
    seconds = 0.0
    for _, rec in df.sort_values("start_time").groupby(["participant", "condition", "segment"]):
        truth = rec["next_level"].tolist()
        pred = rec["pred"].tolist()
        seconds += len(rec)  # one window per second (stride = 1 s)

        ctrl = FeedbackController(reminder_every=None)
        fired_at = []
        for i, lv in enumerate(pred):
            ev = ctrl.update(int(lv))
            if ev is not None:
                fired_at.append(i)
                if lv != HIGH:
                    medium_feedback += 1
        alerts += len(fired_at)
        for i in fired_at:
            lo, hi = max(0, i - EARLY_TOLERANCE), min(len(truth), i + EARLY_TOLERANCE + 1)
            if HIGH not in truth[lo:hi]:
                false_alarms += 1
        for start, end in _runs_of_high(truth, 3):
            episodes += 1
            if any(start - EARLY_TOLERANCE <= i <= end for i in fired_at):
                caught += 1

    return {
        "sustained_high_episodes": episodes,
        "episodes_caught": caught,
        "episode_recall": caught / episodes if episodes else None,
        "alerts_fired": alerts,
        "false_alarms": false_alarms,
        "false_alarms_per_10_min": false_alarms / (seconds / 600.0) if seconds else 0.0,
        "feedback_on_medium": medium_feedback,
    }


def per_participant_accuracy(windows: pd.DataFrame, y_pred: np.ndarray) -> Dict[str, float]:
    out = {}
    for person in sorted(windows["participant"].unique()):
        mask = (windows["participant"] == person).to_numpy()
        out[str(person)] = float(accuracy_score(windows["next_level"].to_numpy()[mask], y_pred[mask]))
    return out
