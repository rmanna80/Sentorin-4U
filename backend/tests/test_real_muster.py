"""The end-to-end check against a real Muster, when one is running (skipped otherwise).

    DETAIL_TEST_MUSTER_URL=http://127.0.0.1:8000 python -m pytest tests/test_real_muster.py

Muster needs its demo data (python -m app.seed --reset); see tools/real_muster_check.py.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

URL = os.environ.get("DETAIL_TEST_MUSTER_URL")


@pytest.mark.skipif(not URL, reason="set DETAIL_TEST_MUSTER_URL to a running Muster with demo data")
def test_plan_to_muster_and_back():
    tool = Path(__file__).resolve().parents[2] / "tools" / "real_muster_check.py"
    run = subprocess.run([sys.executable, str(tool), "--muster-url", URL], capture_output=True, text=True, timeout=600)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-2000:]
    assert "All checks passed." in run.stdout
