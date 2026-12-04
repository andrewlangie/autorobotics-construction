"""Import paths for the posture tests in this repo's layout: the posture/ package lives at
the project root and serve_dashboard.py lives in backend/."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "backend"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
