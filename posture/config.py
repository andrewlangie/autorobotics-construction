"""Shared settings for the posture risk system.

Every number that defines the system lives here, so training, the live
monitor, the dashboard, and the tests all agree.
"""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
POSTURE_DIR = Path(__file__).resolve().parent
DATA_FILE = PROJECT_ROOT / "posture_cleaned.xlsx"
MODEL_DIR = PROJECT_ROOT / "models"
MODEL_FILE = MODEL_DIR / "posture_risk_model.joblib"
MODEL_METADATA_FILE = MODEL_DIR / "posture_risk_model_metadata.json"
RESULTS_DIR = POSTURE_DIR / "results"

# --- Decision-based rule (DBR Posture, forward bending / pitch) -------
# <=20 deg Good, >20 deg Bad, >45 deg Critical
GOOD_MAX_DEG = 20.0
CRITICAL_MIN_DEG = 45.0

LOW, MEDIUM, HIGH = 0, 1, 2
RISK_NAMES = ["Low", "Medium", "High"]
POSTURE_NAMES = ["Good posture", "Poor posture", "Critical posture"]

# --- Windowing ---------------------------------------------------------
SAMPLE_RATE_HZ = 10              # Polar H10 export in posture_cleaned.xlsx is ~10 readings/s
WINDOW_READINGS = 20             # 2-second windows
STRIDE_READINGS = 10             # a new prediction every 1 second (windows overlap by 1 s)
MIN_WINDOW_READINGS = 15         # live: skip a window if the sensor dropped >25% of readings

# --- Feedback rule -----------------------------------------------------
HIGH_STREAK_TO_TRIGGER = 3       # three consecutive High predictions -> feedback

# Messages - With only the pitch angle available, the cause we can detect is forward bending.
FEEDBACK_MESSAGES = {
    LOW: None,       # Good posture: no feedback (avoid unnecessary interruption)
    MEDIUM: None,    # Medium: never give feedback
    HIGH: "Unsafe posture detected. Stand upright and reposition.",
}
FEEDBACK_ACTIONS = {
    HIGH: "Reduce trunk flexion immediately (critical forward bending).",
}
