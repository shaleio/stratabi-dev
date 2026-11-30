"""The bundled sample dashboards: schema-valid, lint-clean, and (for the mock-S3 samples) every column
a tile binds exists in the object samples/mock-aws/serve.py seeds for it."""
import json
import os
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]
from stratabi.core.design_lint import lint  # noqa: E402

SERVE = ROOT / "samples" / "mock-aws" / "serve.py"
SAMPLE_DIRS = [ROOT / "samples" / "dashboards", ROOT / "samples" / "mock-aws" / "dashboards"]
SAMPLES = sorted(p for d in SAMPLE_DIRS for p in d.glob("*.json"))
MOCK = sorted((ROOT / "samples" / "mock-aws" / "dashboards").glob("*.json"))


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_there_are_samples():
    assert len(SAMPLES) >= 4 and len(MOCK) >= 2


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_sample_is_schema_valid(path):
    from stratabi.cli import _schema_errors
    assert _schema_errors(_load(path)) == []


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_sample_lints_clean(path):
    result = lint(_load(path))
    assert [f for f in result["findings"] if f["severity"] in ("error", "warning")] == []


@pytest.mark.parametrize("path", MOCK, ids=lambda p: p.name)
def test_mock_sample_is_ascii(path):
    # Escaped (…), so the samples read the same whatever a platform's default file encoding is.
    path.read_bytes().decode("ascii")


# The seed builds its objects with the real numpy / pandas / pyarrow, which the unit suite stubs (see
# _stubs.py), so it runs in a fresh interpreter that reports each object's columns and a digest.
_SEED_REPORT = r"""
import hashlib, importlib.util, io, json, sys
import pandas as pd
spec = importlib.util.spec_from_file_location("mock_serve", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
objs = mod.build_objects()
digest = lambda o: hashlib.sha256(b"".join(k.encode() + v for k, v in sorted(o.items()))).hexdigest()
cols = {}
for k, v in objs.items():
    if k.endswith(".parquet"): cols[k] = list(pd.read_parquet(io.BytesIO(v)).columns)
    elif k.endswith(".csv"): cols[k] = list(pd.read_csv(io.BytesIO(v)).columns)
    else: cols[k] = None
print(json.dumps({"bucket": mod.BUCKET, "columns": cols, "digest": digest(objs),
                  "again": digest(mod.build_objects())}))
"""


@pytest.fixture(scope="module")
def seeded():
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    r = subprocess.run([sys.executable, "-c", _SEED_REPORT, str(SERVE)], capture_output=True,
                       text=True, env=env, timeout=300)
    if r.returncode != 0 and "No module named" in r.stderr:
        pytest.skip(f"seed needs numpy/pandas/pyarrow: {r.stderr.strip().splitlines()[-1]}")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_mock_seed_is_deterministic(seeded):
    assert seeded["digest"] == seeded["again"]


_REF = re.compile(r"^@([A-Za-z_][A-Za-z0-9_]*)")
_FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_ ]*)(?:[:!][^}]*)?\}")


def _refs(obj, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("split_by", "groups") and isinstance(v, str):
                out.add(v.lstrip("@"))
            _refs(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _refs(v, out)
    elif isinstance(obj, str) and _REF.match(obj):
        out.add(_REF.match(obj).group(1))
    return out


@pytest.mark.parametrize("path", MOCK, ids=lambda p: p.name)
def test_mock_tiles_bind_columns_the_seed_writes(seeded, path):
    prefix = f"s3://{seeded['bucket']}/"
    for tile in _load(path)["layout"]:
        ex = tile.get("exec")
        if not ex:
            continue
        assert ex["type"] == "cache", tile["id"]
        assert ex["cache_s3_uri"].startswith(prefix), tile["id"]
        key = ex["cache_s3_uri"][len(prefix):]
        assert key in seeded["columns"], (tile["id"], key)
        cols = seeded["columns"][key]
        if cols is None:      # an artifact (markdown, svg, html), not rows
            continue
        cfg = tile["block"]["config"]
        wanted = _refs(cfg.get("figure"), set()) | set(_FIELD.findall(cfg.get("template", "")))
        wanted |= {c["field"] for c in cfg.get("column_defs", [])}
        assert wanted, tile["id"]
        assert wanted <= set(cols), (tile["id"], sorted(wanted - set(cols)))


def test_mock_serve_isolates_from_real_aws(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("mock_serve_env", SERVE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)   # top level imports only the standard library
    monkeypatch.setenv("AWS_PROFILE", "someone-real")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "real-token")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAREAL")
    for var in ("AWS_SECRET_ACCESS_KEY", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ENDPOINT_URL",
                "STRATABI_SYSTEM_BUCKET"):
        monkeypatch.setenv(var, "x")
    mod._isolate_from_real_aws("http://127.0.0.1:5055")
    assert "AWS_PROFILE" not in os.environ and "AWS_SESSION_TOKEN" not in os.environ
    assert os.environ["AWS_ACCESS_KEY_ID"] == "testing"
    assert os.environ["AWS_ENDPOINT_URL"] == "http://127.0.0.1:5055"
    assert os.environ["STRATABI_SYSTEM_BUCKET"] == mod.BUCKET
