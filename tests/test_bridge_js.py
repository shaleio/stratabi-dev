"""The host bridge's JavaScript (assets/strata_app_bridge.js, data/bridge/frame_client.js), tested with
Node's built-in test runner (tests/js/*.test.mjs). Skipped where Node 18+ is not installed."""
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_bridge_javascript():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip().lstrip("v")
    if int((version.split(".") or ["0"])[0] or 0) < 18:
        pytest.skip(f"node {version} has no built-in test runner")
    files = sorted(os.path.join("tests", "js", f) for f in os.listdir(os.path.join(ROOT, "tests", "js"))
                   if f.endswith(".test.mjs"))
    run = subprocess.run([node, "--test", "--test-timeout=10000", *files], cwd=ROOT, capture_output=True,
                         text=True, timeout=180)
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-2000:]
