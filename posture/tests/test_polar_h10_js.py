"""Runs the JavaScript tests for the Polar H10 connection (assets/polar_h10.js)
with Node.js, so `pytest` checks everything in one go. Skipped if Node is missing."""
import shutil
import subprocess
from pathlib import Path

import pytest

JS_TESTS = Path(__file__).with_name("polar_h10.test.js")


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_polar_h10_javascript():
    run = subprocess.run(["node", "--test", str(JS_TESTS)], capture_output=True, text=True, timeout=120)
    summary = [line for line in run.stdout.splitlines() if line.startswith(("# pass", "# fail", "not ok"))]
    assert run.returncode == 0, "\n".join(summary) + "\n" + run.stdout[-3000:] + run.stderr[-2000:]
