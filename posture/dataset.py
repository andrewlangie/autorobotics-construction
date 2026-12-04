"""Build the training table from posture_cleaned.xlsx.

Each row = one 2-second window of a recording.
Inputs (X)  = the window's features (see features.py).
Target (y)  = the risk level of the NEXT 2 seconds (Low / Medium / High),
              i.e. we forecast what is about to happen, not what already did.
"""
from pathlib import Path
from typing import Optional

import pandas as pd

from posture.config import DATA_FILE, STRIDE_READINGS, WINDOW_READINGS
from posture.features import FEATURE_NAMES, window_features, window_level

RECORDING_KEYS = ["Participant", "Condition", "Segment"]


def load_readings(path: Optional[Path] = None) -> pd.DataFrame:
    """Load the already-cleaned readings and put them in time order."""
    path = Path(path or DATA_FILE)
    if path.suffix.lower() == ".csv":
        df = pd.read_csv(path)
    else:
        df = pd.read_excel(path)
    missing = {"Participant", "Condition", "Segment", "Timestamp", "Y_Pitch"} - set(df.columns)
    if missing:
        raise ValueError(f"{path.name} is missing columns: {sorted(missing)}")
    df = df.dropna(subset=["Y_Pitch", "Timestamp"])
    df["Condition"] = df["Condition"].astype(str).str.strip().str.lower()
    return df.sort_values(RECORDING_KEYS + ["Timestamp"]).reset_index(drop=True)


def build_windows(
    readings: pd.DataFrame,
    window: int = WINDOW_READINGS,
    stride: int = STRIDE_READINGS,
) -> pd.DataFrame:
    """Cut every recording into windows and attach the next-window target.

    A window and its target never cross from one recording into another,
    and windows at the end that have no complete "next 2 seconds" are dropped.
    """
    rows = []
    for (participant, condition, segment), rec in readings.groupby(RECORDING_KEYS, sort=True):
        angles = rec["Y_Pitch"].to_numpy()
        times = rec["Timestamp"].to_numpy()
        start = 0
        while start + 2 * window <= len(angles):
            cur = slice(start, start + window)
            nxt = slice(start + window, start + 2 * window)
            row = {
                "participant": int(participant),
                "condition": condition,
                "segment": int(segment),
                "start_time": float(times[start]),
                "current_level": window_level(angles[cur]),
                "next_level": window_level(angles[nxt]),
            }
            row.update(window_features(angles[cur], times[cur], with_exo=(condition == "with")))
            rows.append(row)
            start += stride
    cols = ["participant", "condition", "segment", "start_time", "current_level", "next_level"] + FEATURE_NAMES
    return pd.DataFrame(rows, columns=cols)


def participant_summary(readings: pd.DataFrame) -> pd.DataFrame:
    """Summary table"""
    g = readings.groupby("Participant")["Y_Pitch"]
    out = pd.DataFrame({
        "total_readings": g.size(),
        "readings_over_20": g.apply(lambda s: int((s > 20).sum())),
        "readings_over_45": g.apply(lambda s: int((s > 45).sum())),
    })
    out["pct_over_20"] = (out.readings_over_20 / out.total_readings * 100).round(0)
    out["pct_over_45"] = (out.readings_over_45 / out.total_readings * 100).round(0)
    out["overall"] = ["Bad" if p > 50 else "Good" for p in out.readings_over_20 / out.total_readings * 100]
    return out
