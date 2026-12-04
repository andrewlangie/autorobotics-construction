"""Live posture monitor: readings in -> risk predictions + feedback out.

Feed it one pitch reading at a time (10 per second).
Every second it looks at the last 2 seconds, forecasts the risk for the next
2 seconds (Low / Medium / High) and passes that to the feedback rule.
"""
import csv
import json
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import joblib
import numpy as np

from posture import config
from posture.features import FEATURE_NAMES, reading_level, window_features
from posture.feedback import FeedbackController

MAX_GAP_SECONDS = 1.0     # a bigger gap in timestamps = sensor dropout -> start a fresh window
HISTORY_READINGS = 600    # keep the last 60 s of readings for the chart
LOG_FILE = config.PROJECT_ROOT / "posture_feedback_log.csv"


def load_model(path: Path = config.MODEL_FILE):
    if not Path(path).exists():
        raise FileNotFoundError(f"{path} not found. Train it first:  .venv/bin/python -m posture.train")
    return joblib.load(path)


def load_metadata(path: Path = config.MODEL_METADATA_FILE) -> Dict:
    return json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else {}


class PostureMonitor:
    def __init__(self, model=None, model_name: str = "", log_path: Optional[Path] = LOG_FILE):
        self.model = model if model is not None else load_model()
        self.model_name = model_name or load_metadata().get("selected_model", type(self.model).__name__)
        self.log_path = log_path
        self.lock = threading.Lock()
        self.start_session("unknown", with_exo=False)

    # ----- session -------------------------------------------------------
    def start_session(self, worker_id: str, with_exo: bool, description: str = "") -> None:
        with self.lock:
            self.worker_id = str(worker_id)
            self.with_exo = bool(with_exo)
            self.description = description
            self.window = deque(maxlen=config.WINDOW_READINGS)   # (t, angle) for the current 2 s
            self.readings = deque(maxlen=HISTORY_READINGS)       # for the chart
            self.predictions: List[Dict] = []
            self.events: List[Dict] = []
            self.feedback = FeedbackController()
            self.since_last_prediction = 0
            self.last_t: Optional[float] = None
            self.session_started = time.time()
            self.counts = {name: 0 for name in config.RISK_NAMES}

    def set_model(self, model, model_name: str) -> None:
        with self.lock:
            self.model, self.model_name = model, model_name

    # ----- main entry point ----------------------------------------------
    def add_reading(self, t: float, pitch_deg: float) -> Optional[Dict]:
        """Add one reading. Returns a prediction dict once per second, else None."""
        with self.lock:
            if self.last_t is not None and (t - self.last_t > MAX_GAP_SECONDS or t < self.last_t):
                self.window.clear()                 # gap or clock jump: don't mix old and new data
                self.since_last_prediction = 0
                self.feedback.reset()
            self.last_t = t
            self.window.append((t, float(pitch_deg)))
            self.readings.append({"t": round(t, 2), "angle": round(float(pitch_deg), 2),
                                  "level": reading_level(pitch_deg)})
            self.since_last_prediction += 1

            if len(self.window) < config.WINDOW_READINGS or self.since_last_prediction < config.STRIDE_READINGS:
                return None
            self.since_last_prediction = 0
            return self._predict()

    def _predict(self) -> Dict:
        times = [p[0] for p in self.window]
        angles = [p[1] for p in self.window]
        feats = window_features(angles, times, with_exo=self.with_exo)
        X = np.array([[feats[name] for name in FEATURE_NAMES]])

        level = int(self.model.predict(X)[0])
        probs = None
        if hasattr(self.model, "predict_proba"):
            try:
                probs = [round(float(p), 3) for p in self.model.predict_proba(X)[0]]
            except Exception:
                probs = None
        ml_level = int(np.argmax(probs)) if probs else level
        rule_level = int((feats["filtered_max"] > config.GOOD_MAX_DEG) + (feats["filtered_max"] > config.CRITICAL_MIN_DEG))

        event = self.feedback.update(level)
        pred = {
            "t": round(times[-1], 2),
            "level": level,
            "level_name": config.RISK_NAMES[level],
            "posture": config.POSTURE_NAMES[level],
            "ml_level_name": config.RISK_NAMES[ml_level],
            "rule_level_name": config.RISK_NAMES[rule_level],
            "probabilities": probs,
            "high_count": self.feedback.high_count,
            "feedback": None,
            "features": {k: round(v, 2) for k, v in feats.items()},
        }
        self.counts[pred["level_name"]] += 1
        if event is not None:
            pred["feedback"] = {"kind": event.kind, "message": event.message, "action": event.action,
                                "high_count": event.high_count}
            ev = {"t": pred["t"], "wall_time": datetime.now().strftime("%H:%M:%S"), "worker": self.worker_id,
                  "kind": event.kind, "level": event.level, "message": event.message, "action": event.action,
                  "high_count": event.high_count, "angle_now": round(angles[-1], 1)}
            self.events.append(ev)
            self._log(ev)
        self.predictions.append(pred)
        if len(self.predictions) > 300:
            self.predictions = self.predictions[-300:]
        return pred

    def _log(self, ev: Dict) -> None:
        if not self.log_path:
            return
        try:
            new = not Path(self.log_path).exists()
            with open(self.log_path, "a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(ev.keys()))
                if new:
                    w.writeheader()
                w.writerow(ev)
        except OSError:
            pass

    # ----- for the dashboard ---------------------------------------------
    def snapshot(self) -> Dict:
        with self.lock:
            latest_reading = self.readings[-1] if self.readings else None
            latest = self.predictions[-1] if self.predictions else None
            return {
                "worker_id": self.worker_id,
                "with_exo": self.with_exo,
                "description": self.description,
                "model_name": self.model_name,
                "latest_reading": latest_reading,
                "current_posture": config.POSTURE_NAMES[latest_reading["level"]] if latest_reading else None,
                "latest_prediction": latest,
                "high_count": self.feedback.high_count,
                "streak_to_trigger": self.feedback.streak_to_trigger,
                "alerts_given": len(self.events),
                "prediction_counts": dict(self.counts),
                "readings": list(self.readings)[-300:],
                "predictions": [
                    {"t": p["t"], "level": p["level"], "level_name": p["level_name"],
                     "high_count": p["high_count"], "fired": p["feedback"] is not None}
                    for p in self.predictions[-60:]
                ],
                "events": list(self.events[-20:]),
                "buffer_fill": len(self.window),
            }
