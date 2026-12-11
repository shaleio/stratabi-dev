"""The dashboard picker lists what `stratabi dashboards push` and the demo upload: one key per dashboard at the top of
the prefix, beside the Builder's timestamped copies in month folders."""
import io
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(__file__), ROOT]
import _stubs  # noqa: E402

_stubs.install()

MONTH = datetime.now(timezone.utc).strftime("%Y_%m")
STAMP = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
P = "analyst/dashboards"


class S3:
    """Keys in a bucket, with S3's rule for Delimiter: what lies deeper is not in Contents."""
    def __init__(self, names):
        self.names = names

    def get_paginator(self, _):
        return self

    def paginate(self, Bucket, Prefix, Delimiter=None):
        keys = [k for k in sorted(self.names) if k.startswith(Prefix) and not (Delimiter and Delimiter in k[len(Prefix):])]
        return [{"Contents": [{"Key": k, "LastModified": datetime.now(timezone.utc)} for k in keys]}]

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(json.dumps({"name": self.names[Key]}).encode())}


def listed(monkeypatch, names, **kw):
    from stratabi.core import s3_loader
    monkeypatch.setenv("STRATABI_SYSTEM_BUCKET", "sys")
    monkeypatch.setenv("STRATABI_DASHBOARD_PREFIX", P)
    monkeypatch.setattr(s3_loader, "s3", S3(names))
    return [o["value"] for o in s3_loader.list_dashboards_from_s3("sam", **kw)]


def test_pushed_dashboards_are_listed_once_beside_the_others(monkeypatch):
    from stratabi.core import s3_loader
    month = s3_loader.dashboard_prefix_for_month_scope(MONTH, "global")
    mine = s3_loader.dashboard_prefix_for_month_scope(MONTH, "users/sam")
    theirs = s3_loader.dashboard_prefix_for_month_scope(MONTH, "users/kim")
    names = {f"{P}/default.json": "Default", f"{P}/orders.json": "Orders", f"{P}/forgeworks_athena_demo.json": "ForgeWorks AWS Demo",
             f"{P}/notes.txt": "x", f"{month}saved__g__{STAMP}.json": "Saved", f"{mine}own__sam__{STAMP}.json": "Own",
             f"{theirs}other__kim__{STAMP}.json": "Other"}
    got = listed(monkeypatch, names)
    assert sorted(got) == sorted(k for k in names if not k.endswith(".txt") and "users/kim" not in k)
    # A date search is about the Builder's copies; a pushed dashboard carries no date, so it stays.
    assert f"{P}/orders.json" in listed(monkeypatch, names, start_date="2020-01-01", end_date="2020-01-31")


def test_the_link_of_a_pushed_dashboard_finds_it(monkeypatch):
    """/dashboard/<name> picks the option whose id is the name (pages/dashboard.py, populate_dashboard_selector)."""
    from stratabi.core import s3_loader
    got = listed(monkeypatch, {f"{P}/default.json": "Default", f"{P}/orders.json": "Orders"})
    assert [v for v in got if s3_loader.dashboard_id_from_value(v) == "orders"] == [f"{P}/orders.json"]


def test_many_pushed_dashboards_are_read_together(monkeypatch):
    import threading
    import time
    from stratabi.core import s3_loader
    busy, most = [0], [0]
    lock = threading.Lock()

    def name(bucket, key):
        with lock:
            busy[0] += 1
            most[0] = max(most[0], busy[0])
        time.sleep(0.01)
        with lock:
            busy[0] -= 1
        return {"name": key}
    monkeypatch.setattr(s3_loader, "_try_load_dashboard_name", name)
    names = {f"{P}/d{i:03}.json": "x" for i in range(60)}
    assert len(listed(monkeypatch, names)) == 61 and most[0] > 4        # and the default


def test_a_name_with_a_folder_is_refused(tmp_path, monkeypatch):
    import pytest
    from stratabi import dashboards_admin
    monkeypatch.setattr(dashboards_admin, "_bucket", lambda: "b")
    (tmp_path / "x.json").write_text("{}")
    with pytest.raises(dashboards_admin.DashboardError, match="one name without folders"):
        dashboards_admin.push([str(tmp_path / "x.json")], name="finance/orders")
