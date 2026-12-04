"""The machine-learning algorithms we compare.

Settings are fixed in advance (not tuned on the test participants), so the
comparison is fair and the scores are not over-optimistic.
"""
import warnings
from typing import Callable, Dict

import numpy as np
from sklearn.base import BaseEstimator, ClassifierMixin, clone
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier, VotingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.neighbors import KNeighborsClassifier
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC
from sklearn.tree import DecisionTreeClassifier

from posture.features import FEATURE_NAMES

SEED = 42

# scikit-learn 1.9 deprecated SVC(probability=True); it still works until 1.11,
# which is why requirements.txt asks for scikit-learn < 1.11. Hide the notice.
warnings.filterwarnings("ignore", message="The `probability` parameter", category=FutureWarning)


class PersistenceBaseline(BaseEstimator, ClassifierMixin):
    """'The next 2 seconds will look like the last 2 seconds.'

    This is just the decision-based rule (DBR) applied to the current window,
    with no learning. A model is only useful if it beats this.
    """

    def fit(self, X, y):
        self.classes_ = [0, 1, 2]
        return self

    def predict(self, X):
        peak = X[:, FEATURE_NAMES.index("filtered_max")]
        return (peak > 20).astype(int) + (peak > 45).astype(int)


class SafetyFloorHybrid(BaseEstimator, ClassifierMixin):
    """ML forecast with a decision-rule safety floor.

    final level = the higher of (ML forecast, DBR level measured right now).
    So if the worker is ALREADY bent past 45 deg, the system never forecasts
    a safer level for the next 2 seconds than what it is measuring now.
    The ML part adds the "early warning": it can predict High before it
    happens (e.g. while the worker is still bending down).
    """

    def __init__(self, base=None):
        self.base = base

    def fit(self, X, y):
        self.base_ = clone(self.base).fit(X, y)
        self.classes_ = self.base_.classes_
        return self

    def rule_level(self, X):
        return PersistenceBaseline().predict(X)

    def predict(self, X):
        return np.maximum(self.base_.predict(X), self.rule_level(X))

    def predict_proba(self, X):
        return self.base_.predict_proba(X)


def _logreg():
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=5000, class_weight="balanced", C=1.0))


def _rf():
    return RandomForestClassifier(n_estimators=300, min_samples_leaf=3, class_weight="balanced", random_state=SEED)


def _svm():
    return make_pipeline(StandardScaler(), SVC(kernel="rbf", C=1.0, class_weight="balanced", probability=True, random_state=SEED))


def _gb():
    return HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200, class_weight="balanced", random_state=SEED)


MODEL_FACTORIES: Dict[str, Callable[[], object]] = {
    "Baseline: always Low (majority)": lambda: DummyClassifier(strategy="most_frequent"),
    "Baseline: DBR persistence (no ML)": PersistenceBaseline,
    "Logistic Regression": _logreg,
    "Decision Tree": lambda: DecisionTreeClassifier(max_depth=4, min_samples_leaf=5, class_weight="balanced", random_state=SEED),
    "Random Forest": _rf,
    "K-Nearest Neighbors": lambda: make_pipeline(StandardScaler(), KNeighborsClassifier(n_neighbors=7, weights="distance")),
    "SVM (RBF kernel)": _svm,
    "Neural Network (MLP)": lambda: make_pipeline(
        StandardScaler(),
        MLPClassifier(hidden_layer_sizes=(16, 8), alpha=1e-2, max_iter=3000, random_state=SEED),
    ),
    "Gradient Boosting": _gb,
    "Ensemble (LogReg + RF + SVM + GB vote)": lambda: VotingClassifier(
        estimators=[("lr", _logreg()), ("rf", _rf()), ("svm", _svm()), ("gb", _gb())],
        voting="soft",
    ),
    "Hybrid: Random Forest + DBR safety floor": lambda: SafetyFloorHybrid(_rf()),
    "Hybrid: SVM + DBR safety floor": lambda: SafetyFloorHybrid(_svm()),
}

BASELINES = {"Baseline: always Low (majority)", "Baseline: DBR persistence (no ML)"}
