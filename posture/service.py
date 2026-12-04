"""Glue between the posture monitor and the dashboard web server.

Input sources (pick one at a time):
  * replay   - plays a recorded participant from posture_cleaned.xlsx in real
               time (or faster), as if the sensor were live.
  * manual   - a simulator: the dashboard slider sets a bending angle and we
               generate 10 readings/second around it. Great for demos if live sensor is unavailable.
  * polar    - a live Polar H10 sensor. The dashboard page connects to it
               over Bluetooth and POSTs batches of readings (see assets/polar_h10.js).
  * external - any other sensor/app POSTs readings to /api/posture/reading.
"""
import random
import threading
import time
import warnings
from typing import Dict, Optional

import numpy as np

from posture import config
from posture.dataset import build_windows, load_readings
from posture.features import FEATURE_NAMES, pitch_from_acceleration
from posture.models import MODEL_FACTORIES
from posture.monitor import PostureMonitor, load_metadata, load_model

MANUAL_RATE_HZ = config.SAMPLE_RATE_HZ


class PostureService:
    def __init__(self):
        self.metadata = load_metadata()
        self.full_model = load_model()
        self.model_name = self.metadata.get("selected_model", "posture model")
        self.monitor = PostureMonitor(self.full_model, self.model_name)
        self.lock = threading.Lock()
        self._readings = None          # loaded lazily
        self._heldout_cache: Dict[int, object] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.source = "idle"
        self.status = "Idle - choose a source and press Start."
        self.progress = None
        self.manual_target = 5.0
        self.ext_t0 = None

    # ----- data helpers --------------------------------------------------
    @property
    def readings(self):
        if self._readings is None:
            self._readings = load_readings()
        return self._readings

    def recordings(self):
        out = []
        for (p, c), g in self.readings.groupby(["Participant", "Condition"]):
            out.append({"participant": int(p), "condition": c, "seconds": round(float(g.Timestamp.max() - g.Timestamp.min()), 1),
                        "pct_over_45": round(float((g.Y_Pitch > 45).mean() * 100), 1)})
        return out

    def heldout_model(self, participant: int):
        """The selected algorithm retrained WITHOUT this participant (an honest 'new worker' demo)."""
        if participant not in self._heldout_cache:
            factory = MODEL_FACTORIES.get(self.model_name)
            if factory is None:
                return self.full_model
            w = build_windows(self.readings)
            w = w[w.participant != participant]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                m = factory().fit(w[FEATURE_NAMES].to_numpy(), w["next_level"].to_numpy())
            self._heldout_cache[participant] = m
        return self._heldout_cache[participant]

    # ----- control -------------------------------------------------------
    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        self._thread = None
        with self.lock:
            if self.source != "idle":
                self.status = "Stopped."
            self.source = "idle"

    def start_replay(self, participant: int, condition: str, speed: float = 1.0, held_out: bool = True) -> Dict:
        self.stop()
        rec = self.readings[(self.readings.Participant == participant) & (self.readings.Condition == condition)]
        if rec.empty:
            raise ValueError(f"No recording for participant {participant} / {condition}")
        model = self.heldout_model(participant) if held_out else self.full_model
        label = f"{self.model_name} ({'trained without this participant' if held_out else 'trained on everyone'})"
        self.monitor.set_model(model, label)
        self.monitor.start_session(f"P{participant}", with_exo=(condition == "with"),
                                   description=f"Replay of participant {participant}, {condition} exoskeleton, {speed:g}x speed")
        speed = max(0.25, min(float(speed), 20.0))
        self._stop.clear()
        self._thread = threading.Thread(target=self._replay_loop, args=(rec.copy(), speed), daemon=True)
        with self.lock:
            self.source, self.status, self.progress = "replay", "Replaying recording...", 0.0
        self._thread.start()
        return self.state()

    def _replay_loop(self, rec, speed: float) -> None:
        ts, angles = rec["Timestamp"].to_numpy(), rec["Y_Pitch"].to_numpy()
        segs = rec["Segment"].to_numpy()
        start_wall, t0, offset = time.time(), ts[0], 0.0
        for i in range(len(ts)):
            if i and segs[i] != segs[i - 1]:
                offset += 5.0   # separate segments by a gap so windows never span them
            target = (ts[i] - t0) / speed
            delay = start_wall + target - time.time()
            if delay > 0 and self._stop.wait(delay):
                return
            self.monitor.add_reading(float(ts[i] + offset), float(angles[i]))
            with self.lock:
                self.progress = round((i + 1) / len(ts), 3)
        with self.lock:
            self.source, self.status = "idle", "Replay finished."

    def start_manual(self, start_angle: float = 5.0, with_exo: bool = False) -> Dict:
        self.stop()
        self.monitor.set_model(self.full_model, f"{self.model_name} (trained on everyone)")
        self.monitor.start_session("SIM", with_exo=with_exo, description="Manual simulator: drag the angle slider")
        self.manual_target = float(start_angle)
        self._stop.clear()
        self._thread = threading.Thread(target=self._manual_loop, daemon=True)
        with self.lock:
            self.source, self.status, self.progress = "manual", "Simulator running - drag the slider.", None
        self._thread.start()
        return self.state()

    def _manual_loop(self) -> None:
        angle, t, step = self.manual_target, 0.0, 1.0 / MANUAL_RATE_HZ
        next_tick = time.time()
        while not self._stop.is_set():
            angle += 0.35 * (self.manual_target - angle)          # body moves smoothly toward the slider
            self.monitor.add_reading(t, angle + random.gauss(0, 0.6))
            t += step
            next_tick += step
            self._stop.wait(max(0.0, next_tick - time.time()))

    def set_manual_angle(self, angle: float) -> None:
        self.manual_target = float(np.clip(angle, -30, 100))

    def start_polar(self, worker_id: str = "H10", with_exo: bool = False) -> Dict:
        """Live Polar H10 session. The browser connects to the sensor over Bluetooth,
        converts its accelerometer to an angle, and POSTs batches of readings."""
        self.stop()
        self.monitor.set_model(self.full_model, f"{self.model_name} (trained on everyone)")
        self.monitor.start_session(str(worker_id), with_exo=bool(with_exo),
                                   description=f"Live Polar H10 ({'with' if with_exo else 'without'} exoskeleton)")
        self.ext_t0 = time.time()
        with self.lock:
            self.source, self.status, self.progress = "polar", "Live: receiving readings from the Polar H10.", None
        return self.state()

    def add_external(self, payload: Dict) -> Optional[Dict]:
        """A real sensor sends {"pitch": deg} or {"ax":..,"ay":..,"az":..}, optional "t" (seconds).

        Several readings at once: {"readings": [{...}, {...}]} - returns the last prediction made.
        With "source": "polar" the readings are only accepted while a Polar session is running,
        so a late batch can never restart a session that was just stopped.
        """
        if payload.get("source") == "polar":
            if self.source != "polar":
                raise ValueError("No live Polar H10 session is running - press Start.")
        elif self.source not in ("external", "polar"):
            self.stop()
            self.monitor.set_model(self.full_model, f"{self.model_name} (trained on everyone)")
            self.monitor.start_session(str(payload.get("worker_id", "EXT")), with_exo=bool(payload.get("with_exo", False)),
                                       description="External sensor stream (POST /api/posture/reading)")
            self.ext_t0 = time.time()
            with self.lock:
                self.source, self.status, self.progress = "external", "Receiving readings from an external sensor.", None
        if "readings" in payload:
            batch = payload["readings"]
            if not isinstance(batch, list) or len(batch) > 1000:
                raise ValueError('"readings" must be a list of at most 1000 readings')
            last = None
            for r in batch:
                last = self._add_one(r) or last
            return last
        return self._add_one(payload)

    def _add_one(self, payload: Dict) -> Optional[Dict]:
        if not isinstance(payload, dict):
            raise ValueError("each reading must be an object")
        if "pitch" in payload:
            pitch = float(payload["pitch"])
        elif all(k in payload for k in ("ax", "ay", "az")):
            pitch = pitch_from_acceleration(float(payload["ax"]), float(payload["ay"]), float(payload["az"]))
        else:
            raise ValueError('send {"pitch": degrees} or {"ax": .., "ay": .., "az": ..}')
        t = float(payload["t"]) if "t" in payload else time.time() - self.ext_t0
        if not (np.isfinite(pitch) and np.isfinite(t)):
            raise ValueError("pitch and t must be real numbers")
        return self.monitor.add_reading(t, pitch)

    # ----- read-outs -----------------------------------------------------
    def state(self) -> Dict:
        snap = self.monitor.snapshot()
        with self.lock:
            snap.update({"source": self.source, "status": self.status, "progress": self.progress,
                         "manual_target": self.manual_target})
        return snap

    def results(self) -> Dict:
        md = self.metadata
        rows = []
        for name, r in md.get("results", {}).items():
            s, f = r["scores"], r["feedback"]
            rows.append({"model": name, "balanced_accuracy": round(s["balanced_accuracy"], 3),
                         "macro_f1": round(s["macro_f1"], 3), "high_precision": round(s["per_class"]["High"]["precision"], 3),
                         "high_recall": round(s["per_class"]["High"]["recall"], 3),
                         "episodes": f"{f['episodes_caught']}/{f['sustained_high_episodes']}",
                         "false_alarms": f["false_alarms"], "confusion_matrix": s["confusion_matrix"]})
        rows.sort(key=lambda r: -r["macro_f1"])
        return {"selected_model": md.get("selected_model"), "selection_rule": md.get("selection_rule"),
                "n_windows": md.get("n_windows"), "class_counts": md.get("class_counts"),
                "thresholds_deg": md.get("thresholds_deg"), "high_streak_to_trigger": md.get("high_streak_to_trigger"),
                "models": rows, "recordings": self.recordings()}
