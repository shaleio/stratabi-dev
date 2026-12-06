"""The SEO Tracker example module (samples/modules/seo-tracker): its own tests, run in a fresh interpreter because
this suite stubs numpy and pandas (see _stubs.py) and the generator needs the real ones."""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE = ROOT / "samples" / "modules" / "seo-tracker"


def test_seo_tracker_module_tests():
    probe = subprocess.run([sys.executable, "-c", "import numpy, pandas, pyarrow, pytest"], capture_output=True, text=True)
    if probe.returncode != 0:
        pytest.skip("needs the real numpy, pandas, pyarrow")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(MODULE / "tests")],
                       capture_output=True, text=True, timeout=600, cwd=str(MODULE))
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-1500:]
