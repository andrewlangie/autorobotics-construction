"""Tests for closed-loop check-ins: python -m unittest tests.test_checkin -v"""
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import checkin as C  # noqa: E402

T0 = 1_800_000_000.0  # any fixed "now"


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t

    def advance(self, minutes):
        self.t += minutes * 60


class CheckinTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.clock = Clock()
        self.m = C.CheckinManager(output_root=self.dir, clock=self.clock)

    def high(self, source="frustration", age_min=2, worker="W1", cause="Schedule Pressure"):
        return self.m.observe(worker, source, "high", self.clock() - age_min * 60, cause, {"eda": 0.5})

    def rows(self, worker="W1"):
        with (self.dir / worker / "checkins.csv").open() as f:
            return list(csv.DictReader(f))

    # ---- step 5: when to ask
    def test_asks_only_after_high(self):
        self.assertIsNone(self.m.observe("W1", "frustration", "low", self.clock()))
        self.assertIsNone(self.m.observe("W1", "frustration", "medium", self.clock()))
        q = self.high()
        self.assertIsNotNone(q)
        self.assertEqual(self.m.state()["open"]["predicted_cause"], "Schedule Pressure")

    def test_mental_load_very_high_and_fatigue_level_3_ask(self):
        self.assertIsNotNone(self.m.observe("W1", "mental_demand", "very_high", self.clock()))
        m2 = C.CheckinManager(output_root=self.dir, clock=self.clock)
        q = m2.observe_fatigue({"updated_at": self.clock(), "fatigue": {"status": "ok", "level": 3, "cause": "prolonged_exertion"}})
        self.assertEqual(q["source"], "fatigue")
        self.assertIn("tired", m2.state()["open"]["questions"])

    def test_one_question_at_a_time_and_15_min_gap(self):
        q = self.high()
        self.assertIsNone(self.high())                      # one open at a time
        self.m.answer(q["id"], stressed="yes", mind="no")
        self.clock.advance(14)
        self.assertIsNone(self.high())                      # within 15 min of the last question
        self.clock.advance(1)
        self.assertIsNotNone(self.high())

    def test_only_moments_from_last_30_min(self):
        self.assertIsNone(self.high(age_min=31))
        self.assertIsNotNone(self.high(age_min=29))

    # ---- step 7: store
    def test_answer_saved_to_csv_and_json_with_features(self):
        q = self.high()
        row = self.m.answer(q["id"], stressed="a_little", mind="no", what="waiting for the crane")
        self.assertEqual(row["agreed"], "yes")              # "A little" counts as stressed
        r = self.rows()[0]
        self.assertEqual((r["status"], r["felt_stressed"], r["mind_working_hard"], r["what_was_going_on"]),
                         ("answered", "A little", "No", "waiting for the crane"))
        data = json.loads((self.dir / "W1" / "checkins.json").read_text())
        self.assertEqual(data[0]["features"], {"eda": 0.5})
        self.assertIsNone(self.m.state()["open"])

    def test_unanswered_question_saved_as_no_answer_after_10_min(self):
        self.high()
        self.clock.advance(9)
        self.assertIsNotNone(self.m.state()["open"])
        self.clock.advance(1)
        self.assertIsNone(self.m.state()["open"])
        self.assertEqual(self.rows()[0]["status"], "no answer")

    def test_answer_to_closed_question_is_rejected(self):
        q = self.high()
        self.clock.advance(10)
        with self.assertRaises(LookupError):
            self.m.answer(q["id"], stressed="yes")

    def test_self_report_any_time(self):
        row = self.m.answer(None, stressed="no", mind="yes", tired="a_little", worker="W1")
        self.assertEqual((row["kind"], row["source"], row["agreed"]), ("self_report", "self_report", ""))
        self.assertEqual(self.rows()[0]["felt_tired"], "A little")

    def test_bad_answers_rejected(self):
        with self.assertRaises(ValueError):
            self.m.answer(None, stressed="maybe")
        with self.assertRaises(ValueError):
            self.m.answer(None)

    # ---- step 8: measure
    def test_counts_and_agreement(self):
        self.m.observe("W1", "frustration", "low", self.clock())
        q = self.high()
        self.m.answer(q["id"], stressed="no", mind="no")     # false alarm
        s = self.m.state()
        self.assertEqual(s["counts"]["frustration"], {"low": 1, "high": 1})
        self.assertEqual(s["agreement"]["frustration"], {"asked": 1, "answered": 1, "no_answer": 0, "confirmed": 0})

    def test_observe_live_payload(self):
        payload = {
            "participant_id": "DEAN-1", "eda": 0.7, "eda_time": C._iso(self.clock() - 300),
            "predictions": {"frustration": {"ready": True, "label": "high", "cause_label": "Rework / Repeated Task Failure",
                                            "signals": {"eda_pct": 35}},
                            "mental_demand": {"ready": True, "label": "low", "confidence": 0.6}},
        }
        self.m.observe_live(payload)
        o = self.m.state()["open"]
        self.assertEqual((o["worker"], o["source"], o["predicted_cause"]), ("DEAN-1", "frustration", "Rework / Repeated Task Failure"))
        self.assertEqual(self.m.state()["counts"]["mental_demand"], {"low": 1})


if __name__ == "__main__":
    unittest.main()
