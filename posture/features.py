"""Turn raw pitch angles into risk levels and window features.

These functions are used both when training (offline) and by the live
monitor, so a window is described exactly the same way in both places.
"""
from typing import Dict, Sequence

import numpy as np

from posture.config import CRITICAL_MIN_DEG, GOOD_MAX_DEG, HIGH, LOW, MEDIUM

FEATURE_NAMES = [
    "mean", "median", "min", "max", "filtered_max", "sd", "range", "spread_iqr",
    "slope", "movement_speed", "mode_level", "last_angle",
    "frac_over_20", "frac_over_45", "condition_with_exo",
]


def reading_level(angle_deg: float) -> int:
    """DBR on one reading: <=20 Low (good), 20-45 Medium (bad), >45 High (critical)."""
    if angle_deg > CRITICAL_MIN_DEG:
        return HIGH
    if angle_deg > GOOD_MAX_DEG:
        return MEDIUM
    return LOW


def reading_levels(angles: Sequence[float]) -> np.ndarray:
    a = np.asarray(angles, dtype=float)
    return np.where(a > CRITICAL_MIN_DEG, HIGH, np.where(a > GOOD_MAX_DEG, MEDIUM, LOW))


def spike_filter(angles: Sequence[float]) -> np.ndarray:
    """Median of each reading and its two neighbours (same as the Y_Pitch_smoothed column).

    Removes one-reading glitches: an angle must stay past a line for at least
    2 readings in a row (0.2 s) to count.
    """
    a = np.asarray(angles, dtype=float)
    if len(a) < 3:
        return a.copy()
    out = a.copy()
    out[1:-1] = np.median(np.stack([a[:-2], a[1:-1], a[2:]]), axis=0)
    out[0] = np.median(a[:2])
    out[-1] = np.median(a[-2:])
    return out


def window_level(angles: Sequence[float]) -> int:
    """Risk level of a whole window = the worst level the (spike-filtered) angle reaches.

    Put simply: High if the worker bends past 45 deg at any point in the
    window, Medium if they bend past 20 deg, otherwise Low.

    Why "worst" and not "average": workers in this data bend down and come
    back up within about 2 seconds while lifting. An average hides those
    critical bends (only 9 of 260 windows would be High - too few to learn),
    but they are exactly the moments that load the lower back.
    """
    return int(reading_levels(spike_filter(angles)).max())


def pitch_from_acceleration(ax: float, ay: float, az: float) -> float:
    """DBR Posture sheet: Pitch = atan2(Ax, sqrt(Ay^2 + Az^2)) * 180/pi."""
    return float(np.degrees(np.arctan2(ax, np.sqrt(ay * ay + az * az))))


def window_features(angles: Sequence[float], timestamps: Sequence[float], with_exo: bool) -> Dict[str, float]:
    """Summary numbers for one window (pathway step 4)."""
    a = np.asarray(angles, dtype=float)
    t = np.asarray(timestamps, dtype=float)
    if len(a) == 0:
        raise ValueError("window has no readings")

    t_rel = t - t[0]
    slope = float(np.polyfit(t_rel, a, 1)[0]) if len(a) > 1 and np.ptp(t_rel) > 0 else 0.0

    dt = np.diff(t)
    ok = dt > 0
    movement_speed = float(np.mean(np.abs(np.diff(a))[ok] / dt[ok])) if ok.any() else 0.0

    levels = reading_levels(a)
    q75, q25 = np.percentile(a, [75, 25])
    return {
        "mean": float(a.mean()),
        "median": float(np.median(a)),
        "min": float(a.min()),
        "max": float(a.max()),
        "filtered_max": float(spike_filter(a).max()),   # worst angle, glitches removed
        "sd": float(a.std(ddof=0)),
        "range": float(a.max() - a.min()),
        "spread_iqr": float(q75 - q25),
        "slope": slope,                       # deg per second (bending down = positive)
        "movement_speed": movement_speed,     # average deg per second of change
        "mode_level": float(np.bincount(levels, minlength=3).argmax()),
        "last_angle": float(a[-1]),
        "frac_over_20": float((a > GOOD_MAX_DEG).mean()),
        "frac_over_45": float((a > CRITICAL_MIN_DEG).mean()),
        "condition_with_exo": 1.0 if with_exo else 0.0,
    }
