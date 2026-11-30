"""Local mode (`stratabi preview`, `stratabi demo quick`) reads dashboard JSON as UTF-8 whatever the
platform's default encoding: on Windows the ANSI code page turned "°C" into "Â°C"."""
import json
import os
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
TEXT = "Temperature °C — press ▷"

_PROBE = (
    "import json, sys\n"
    "from stratabi.core.loader import load_dashboards_local\n"
    "sys.stdout.buffer.write(json.dumps(load_dashboards_local()['t']['name']).encode('ascii'))\n"
)


def test_local_dashboards_are_read_as_utf8_under_a_non_utf8_locale(tmp_path):
    (tmp_path / "t.json").write_text(json.dumps({"name": TEXT, "layout": []}, ensure_ascii=False),
                                     encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LC_", "PYTHON"))}
    env.update({
        "STRATABI_LOCAL_DASHBOARD_DIR": str(tmp_path),
        "PYTHONPATH": str(REPO),
        # A non-UTF-8 default encoding on every OS: Windows keeps its ANSI code page; on Linux and
        # macOS the C locale is ASCII once UTF-8 mode and locale coercion are off.
        "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "LC_ALL": "C",
    })
    r = subprocess.run([sys.executable, "-c", _PROBE], capture_output=True, env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert json.loads(r.stdout) == TEXT
