"""Closed-loop check-ins: ask the worker whether a High prediction was right, and save the answer.

Follows "Closed-Loop Feedback in CHAP: Step-by-Step Guide" (Nov 11, 2026), steps 5-8:

    5. Decide whether to ask: only after a High prediction, at most once every MIN_GAP_MIN
       minutes, only about a moment from the last MAX_AGE_MIN minutes, one question open at a time.
    6. Ask: "Were you feeling stressed at that time?" and "Was your mind working hard?"
       (Yes / A little / No), plus "What was going on?" with the predicted cause filled in.
       The worker can also report at any time ("How do you feel? Tell CHAP").
    7. Store: live_output/<worker>/checkins.csv (for Excel) and checkins.json (with the sensor
       features of that moment). A question nobody answers within EXPIRE_MIN is saved as "no answer".
    8. Measure agreement: predictions per level and how often High was confirmed, per source.

Sources (who made the prediction):
    frustration   -- DBR frustration rules on the Empatica feed (live poller)
    mental_demand -- ML mental-demand model on the Empatica feed (live poller)
    fatigue       -- Polar H10 fatigue rules (polar_coach.py via polar_status.json)
    self_report   -- the worker pressed "How do you feel? Tell CHAP"

Fatigue is not in the guide; for our team (Frustration + Fatigue) a fatigue-triggered question
also asks "Were you feeling physically tired?" so a fatigue High can be confirmed too.
"""
from __future__ import annotations

import csv
import json
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT_ROOT = ROOT / "live_output"

# ---- Settings (guide: "Design choices and settings") ---------------------------------
ASK_STRESS = {"high"}                 # frustration levels that trigger a question
ASK_LOAD = {"high", "very_high"}      # mental-demand levels that trigger a question
ASK_FATIGUE = {"high"}                # fatigue levels that trigger a question (our addition)
MIN_GAP_MIN = 15                      # gap between questions
MAX_AGE_MIN = 30                      # oldest moment asked about (wristband data arrives late)
EXPIRE_MIN = 10                       # unanswered question closes and is saved as "no answer"
LITTLE_COUNTS_AS_YES = True           # "A little" counts as stressed / working hard / tired

ANSWERS = ("yes", "a_little", "no")
ANSWER_LABELS = {"yes": "Yes", "a_little": "A little", "no": "No"}
SOURCE_LABELS = {
    "frustration": "Frustration (DBR rules)",
    "mental_demand": "Mental demand (ML)",
    "fatigue": "Fatigue (Polar H10)",
    "self_report": "Self-report",
}
QUESTIONS = {
    "stressed": "Were you feeling stressed at that time?",
    "mind": "Was your mind working hard?",
    "tired": "Were you feeling physically tired?",
    "what": "What was going on?",
}
# the same questions in the present tense, for "How do you feel? Tell CHAP"
SELF_QUESTIONS = {
    "stressed": "Are you feeling stressed?",
    "mind": "Is your mind working hard?",
    "tired": "Are you feeling physically tired?",
    "what": "What is going on?",
}
# which answer checks which prediction
CONFIRMS = {"frustration": "stressed", "mental_demand": "mind", "fatigue": "tired"}

CSV_FIELDS = [
    "question_id", "worker", "kind", "source", "predicted_level", "predicted_cause",
    "moment_time", "asked_at", "answered_at", "status",
    "felt_stressed", "mind_working_hard", "felt_tired", "what_was_going_on", "agreed",
]


def _iso(epoch):
    return None if epoch is None else datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_time(value):
    """ISO string (e.g. '2026-11-18T18:47:00Z') or epoch seconds -> epoch seconds, or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _norm_level(level):
    if level is None:
        return None
    if isinstance(level, int):  # polar fatigue: 1 Low, 2 Medium, 3 High
        return {1: "low", 2: "medium", 3: "high"}.get(level)
    return str(level).strip().lower().replace(" ", "_")


def _is_yes(answer):
    return answer == "yes" or (LITTLE_COUNTS_AS_YES and answer == "a_little")


class CheckinManager:
    def __init__(self, output_root=OUTPUT_ROOT, clock=time.time):
        self.output_root = Path(output_root)
        self.clock = clock
        self.lock = threading.Lock()
        self.open = None              # the one open question (dict) or None
        self.last_asked_at = None
        self.counts = {}              # source -> {level: n}  ("Predictions by level")
        self.recent = deque(maxlen=50)

    # ---------------------------------------------------------------- step 5: decide
    def observe(self, worker, source, level, moment_time, cause=None, features=None):
        """Call once per NEW prediction. Returns the question if one was opened."""
        level = _norm_level(level)
        if level is None:
            return None
        with self.lock:
            src = self.counts.setdefault(source, {})
            src[level] = src.get(level, 0) + 1
            self._expire_locked()
            ask_set = {"frustration": ASK_STRESS, "mental_demand": ASK_LOAD, "fatigue": ASK_FATIGUE}.get(source, set())
            if level not in ask_set or self.open is not None:
                return None
            now = self.clock()
            if self.last_asked_at is not None and now - self.last_asked_at < MIN_GAP_MIN * 60:
                return None
            if moment_time is None or now - moment_time > MAX_AGE_MIN * 60:
                return None
            self.open = {
                "id": uuid.uuid4().hex[:12],
                "worker": worker or "LIVE",
                "kind": "prompt",
                "source": source,
                "predicted_level": level,
                "predicted_cause": cause if cause and cause != "No cause matched" else "",
                "moment_time": moment_time,
                "asked_at": now,
                "features": features or {},
            }
            self.last_asked_at = now
            return dict(self.open)

    def observe_live(self, payload):
        """One minute from the Empatica poller (same shape as /latest or /history items)."""
        preds = payload.get("predictions") or {}
        worker = payload.get("participant_id")
        moment = parse_time(payload.get("eda_time") or payload.get("updated_at"))
        fr = preds.get("frustration") or {}
        md = preds.get("mental_demand") or {}
        features = {
            "eda": payload.get("eda"), "temp": payload.get("temp"), "pulse_rate": payload.get("pulse_rate"),
            "frustration_signals": fr.get("signals"), "frustration_context": fr.get("context"),
            "mental_demand_confidence": md.get("confidence"),
        }
        if fr.get("ready"):
            self.observe(worker, "frustration", fr.get("label"), moment, fr.get("cause_label"), features)
        if md.get("ready"):
            self.observe(worker, "mental_demand", md.get("label"), moment, None, features)

    def observe_fatigue(self, polar_status, worker="POLAR"):
        """One fatigue prediction from polar_status.json (call at most once per prediction)."""
        f = (polar_status or {}).get("fatigue") or {}
        if f.get("status") != "ok":
            return None
        features = {k: f.get(k) for k in ("hr", "rmssd", "sdnn", "hr_pct", "rmssd_pct", "sdnn_pct", "score")}
        cause = (f.get("cause") or "").replace("_", " ")
        return self.observe(worker, "fatigue", f.get("level"), polar_status.get("updated_at"), cause, features)

    # ---------------------------------------------------------------- step 6/7: answer + store
    def answer(self, question_id=None, stressed=None, mind=None, tired=None, what="", worker=None):
        """Save an answer. question_id=None means a self-report ("How do you feel? Tell CHAP")."""
        for name, val in (("stressed", stressed), ("mind", mind), ("tired", tired)):
            if val is not None and val not in ANSWERS:
                raise ValueError(f"{name} must be one of {ANSWERS}")
        if stressed is None and mind is None and tired is None:
            raise ValueError("answer at least one question")
        with self.lock:
            self._expire_locked()
            now = self.clock()
            if question_id:
                if not self.open or self.open["id"] != question_id:
                    raise LookupError("that question is no longer open")
                q, self.open = self.open, None
            else:
                q = {"id": uuid.uuid4().hex[:12], "worker": worker or "LIVE", "kind": "self_report",
                     "source": "self_report", "predicted_level": "", "predicted_cause": "",
                     "moment_time": now, "asked_at": now, "features": {}}
            row = self._row(q, "answered", now, stressed, mind, tired, (what or "").strip())
            self._save(row, q.get("features"))
            return row

    def _expire_locked(self):
        if self.open and self.clock() - self.open["asked_at"] >= EXPIRE_MIN * 60:
            q, self.open = self.open, None
            self._save(self._row(q, "no answer", None, None, None, None, ""), q.get("features"))

    def _row(self, q, status, answered_at, stressed, mind, tired, what):
        agreed = ""
        key = CONFIRMS.get(q["source"])
        answer = {"stressed": stressed, "mind": mind, "tired": tired}.get(key) if key else None
        if status == "answered" and answer is not None:
            agreed = "yes" if _is_yes(answer) else "no"  # a High prediction is confirmed by Yes
        return {
            "question_id": q["id"], "worker": q["worker"], "kind": q["kind"], "source": q["source"],
            "predicted_level": q["predicted_level"], "predicted_cause": q["predicted_cause"],
            "moment_time": _iso(q["moment_time"]), "asked_at": _iso(q["asked_at"]),
            "answered_at": _iso(answered_at), "status": status,
            "felt_stressed": ANSWER_LABELS.get(stressed, ""), "mind_working_hard": ANSWER_LABELS.get(mind, ""),
            "felt_tired": ANSWER_LABELS.get(tired, ""), "what_was_going_on": what or "", "agreed": agreed,
        }

    def _save(self, row, features):
        folder = self.output_root / str(row["worker"]).replace("/", "_")
        folder.mkdir(parents=True, exist_ok=True)
        csv_path = folder / "checkins.csv"
        new = not csv_path.exists()
        with csv_path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            if new:
                w.writeheader()
            w.writerow(row)
        json_path = folder / "checkins.json"
        items = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else []
        items.append({**row, "features": features or {}})
        tmp = json_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, indent=2), encoding="utf-8")
        tmp.replace(json_path)
        self.recent.appendleft(row)

    # ---------------------------------------------------------------- step 8: measure
    def state(self):
        """What GET /api/checkin returns."""
        with self.lock:
            self._expire_locked()
            q = self.open
            open_view = None
            if q:
                ask = ["stressed", "mind"] + (["tired"] if q["source"] == "fatigue" else [])
                open_view = {
                    "id": q["id"], "worker": q["worker"], "source": q["source"],
                    "source_label": SOURCE_LABELS.get(q["source"], q["source"]),
                    "predicted_level": q["predicted_level"], "predicted_cause": q["predicted_cause"],
                    "moment_time": _iso(q["moment_time"]), "asked_at": _iso(q["asked_at"]),
                    "expires_in_s": max(0, int(q["asked_at"] + EXPIRE_MIN * 60 - self.clock())),
                    "questions": {k: QUESTIONS[k] for k in ask + ["what"]},
                }
            agreement = {}
            for r in self.recent:
                if r["kind"] != "prompt":
                    continue
                a = agreement.setdefault(r["source"], {"asked": 0, "answered": 0, "no_answer": 0, "confirmed": 0})
                a["asked"] += 1
                if r["status"] == "answered":
                    a["answered"] += 1
                    a["confirmed"] += r["agreed"] == "yes"
                else:
                    a["no_answer"] += 1
            return {
                "open": open_view,
                "counts": {s: dict(v) for s, v in self.counts.items()},
                "agreement": agreement,
                "recent": list(self.recent)[:20],
                "self_report_questions": SELF_QUESTIONS,
                "source_labels": SOURCE_LABELS,
                "settings": {"min_gap_min": MIN_GAP_MIN, "max_age_min": MAX_AGE_MIN, "expire_min": EXPIRE_MIN,
                             "little_counts_as_yes": LITTLE_COUNTS_AS_YES},
                "output_folder": str(self.output_root),
            }
