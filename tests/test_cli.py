"""stratabi-dev CLI: --version/--help/--check must work without AWS or Dash present."""

import os
import subprocess
import sys


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(*args, **kwargs):
    # The CLI prints UTF-8 when piped (see test_sign_off_prints_through_a_pipe).
    return subprocess.run([sys.executable, "-m", "stratabi.cli", *args],
                          capture_output=True, encoding="utf-8", errors="replace", **kwargs)


def test_version():
    r = _run("--version")
    assert r.returncode == 0
    assert "stratabi" in (r.stdout + r.stderr)


def test_help_lists_flags():
    r = _run("--help")
    assert r.returncode == 0
    for flag in ("--host", "--port", "--debug", "--check"):
        assert flag in r.stdout


def test_sign_off_prints_through_a_pipe():
    # A coding agent reads stdout through a pipe; on Windows a pipe defaults to the ANSI code page,
    # which cannot encode the "done 🐒🔨" sign-off (it raised after the command had done its work).
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    r = subprocess.run([sys.executable, "-m", "stratabi.cli", "demo", "status"], capture_output=True,
                       encoding="utf-8", errors="replace", env=env)
    assert r.returncode == 0, r.stderr
    assert "done 🐒🔨" in r.stdout


def test_check_reports_and_exits_nonzero_without_env():
    # With no AWS/STRATABI_* config, --check should FAIL gracefully (exit 1),
    # not crash, and must print actionable guidance. "No config" has to be arranged: the CLI loads
    # a .env from the working folder or any parent (a developer's home folder may hold a real one),
    # so run from the filesystem root without STRATABI_* in the environment.
    env = {k: v for k, v in os.environ.items() if not k.startswith("STRATABI_")}
    env["PYTHONPATH"] = os.pathsep.join(p for p in (REPO, env.get("PYTHONPATH")) if p)
    r = _run("--check", cwd=os.path.abspath(os.sep), env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "Traceback" not in r.stderr
    assert "missing STRATABI_* settings" in r.stdout


# ---- validate / preview: the no-AWS authoring loop ---------------------------------------------

import json  # noqa: E402
import pathlib  # noqa: E402

SAMPLES = pathlib.Path(__file__).resolve().parents[1] / "samples" / "dashboards"
_OK_TILE = {"id": "a", "position": {"row": 0, "order": 0, "width": 12},
            "block": {"type": "markdown", "config": {"content": "# Hi"}}}


def _write(path, doc):
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    return path


def test_design_prints_every_packaged_guide():
    for what, first in (("guide", "DESIGN GUIDE"), ("digest", "DASHBOARD CONTRACT"), ("table", "TABLE GUIDE"),
                        ("module", "MODULE GUIDE")):
        r = _run("design", what)
        assert r.returncode == 0, (what, r.stderr)
        assert r.stdout.startswith(first), (what, r.stdout[:80])


def test_validate_passes_the_bundled_samples():
    r = _run("validate", str(SAMPLES))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "0 invalid" in r.stdout


def test_validate_names_each_error_and_exits_1(tmp_path):
    bad = {"name": "x", "layout": [{"id": "a", "position": {"row": 0, "order": 0, "width": 14},
                                    "block": {"type": "markdwn", "config": {}}}]}
    r = _run("validate", str(_write(tmp_path / "bad.json", bad)))
    assert r.returncode == 1
    # A misspelt block type says which types exist, not "not valid under any of the given schemas".
    assert "layout/0/block/type: 'markdwn' is not one of: plotly" in r.stdout
    assert "layout/0/position/width: 14 is greater than the maximum of 12" in r.stdout


def test_validate_reports_the_field_inside_the_matching_block_type(tmp_path):
    bad = {"name": "x", "layout": [dict(_OK_TILE, block={"type": "markdown", "config": {"contnt": "hi"}})]}
    r = _run("validate", str(_write(tmp_path / "typo.json", bad)))
    assert r.returncode == 1
    assert "layout/0/block/config: Additional properties are not allowed ('contnt' was unexpected)" in r.stdout


def test_validate_skips_non_dashboard_json_in_a_folder_but_not_a_named_file(tmp_path):
    _write(tmp_path / "dash.json", {"name": "ok", "layout": [_OK_TILE]})
    other = _write(tmp_path / "package.json", {"name": "not-a-dashboard"})
    r = _run("validate", str(tmp_path))
    assert r.returncode == 0, r.stdout
    assert "skip" in r.stdout and "1 valid, 0 invalid" in r.stdout
    assert _run("validate", str(other)).returncode == 1


_MODULE = {"schema_version": "1.0", "module_id": "sales_demo", "module_type": "single_lambda",
           "label": "Sales Demo", "version": "0.1.0",
           "service_dependencies": [{"service_type": "lambda", "name": "sales_demo.summary", "required": True}],
           "lambdas": [{"function_id": "summary", "handler": "handler.handler", "runtime": "python3.12",
                        "memory_mb": 256, "timeout_seconds": 30, "trigger": "dashboard_event"}]}


def test_validate_checks_a_module_manifest_against_the_module_schema(tmp_path):
    mod = tmp_path / "sales_demo"
    mod.mkdir()
    _write(mod / "module.json", _MODULE)
    _write(mod / "notes.json", {"anything": 1})
    r = _run("validate", str(mod))
    assert r.returncode == 0, r.stdout
    assert "(module manifest)" in r.stdout and "module schema" in r.stdout
    # An installer bundle manifest has a module_id but is not a module manifest: skipped, not failed.
    (mod / "bundle").mkdir()
    _write(mod / "bundle" / "stratabi-module.json", {"module_id": "sales_demo", "version": "0.1.0",
                                                    "entrypoint": "tofu"})
    r = _run("validate", str(mod))
    assert r.returncode == 0, r.stdout
    assert "skip" in r.stdout and "stratabi-module.json" in r.stdout
    bad = dict(_MODULE)
    del bad["service_dependencies"]
    r = _run("validate", str(_write(mod / "module.json", bad)))
    assert r.returncode == 1
    assert "'service_dependencies' is a required property" in r.stdout


def test_validate_flags_unparseable_json(tmp_path):
    r = _run("validate", str(_write(tmp_path / "broken.json", "{not json")))
    assert r.returncode == 1
    assert "not valid JSON" in r.stdout


def test_preview_no_launch_lists_dashboard_urls():
    r = _run("preview", str(SAMPLES), "--port", "8099", "--no-launch")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "http://127.0.0.1:8099/dashboard/getting-started" in r.stdout


def test_preview_of_a_file_serves_its_folder_and_flags_invalid_ones(tmp_path):
    one = _write(tmp_path / "one.json", {"name": "ok", "layout": [_OK_TILE]})
    _write(tmp_path / "two.json", {"name": "no layout"})
    r = _run("preview", str(one), "--no-launch")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ok       http://127.0.0.1:8050/dashboard/one" in r.stdout
    assert "invalid  http://127.0.0.1:8050/dashboard/two" in r.stdout


def test_preview_refuses_a_folder_with_unparseable_json(tmp_path):
    _write(tmp_path / "ok.json", {"name": "ok", "layout": [_OK_TILE]})
    _write(tmp_path / "broken.json", "{not json")
    r = _run("preview", str(tmp_path), "--no-launch")
    assert r.returncode == 1
    assert "broken.json: not valid JSON" in r.stdout
