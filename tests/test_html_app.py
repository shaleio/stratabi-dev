"""Embedded applications (module type html_app, module schema 1.6.0) in the Developer Edition: the host
bridge's route, POST /_strata/app/op (core/html_app.py). This edition has no sign-in, RBAC or tile seal, so
the route checks CSRF, the tile, the declared op, its args, sizes and rates, in that order; an op runs as an
ordinary tile run of the module's Lambda (the same event plus `app`). Also the app's frame and page, and
installed blocks that opt in to the page's inputs. Run with pytest."""
import io
import json
import os
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.pages.dashboard as d  # noqa: E402
from stratabi.core import external_blocks, html_app, runner, s3_loader  # noqa: E402

MODULE = {
    "schema_version": "1.0", "module_id": "mailapp", "module_type": "html_app", "label": "Mail",
    "version": "0.2.0", "service_dependencies": [],
    "lambdas": [{"function_id": "ui_handler", "handler": "h.handler", "runtime": "python3.12", "timeout_seconds": 15},
                {"function_id": "api", "handler": "a.handler", "runtime": "python3.12"}],
    "app": {"entry": "app/index.html",
            "operations": [
                {"op": "state", "function_id": "ui_handler", "mode": "sync"},
                {"op": "do", "function_id": "ui_handler", "mode": "sync",
                 "input_schema": {"type": "object", "required": ["manager"],
                                  "properties": {"manager": {"type": "string", "enum": ["reports", "lists"]}},
                                  "additionalProperties": False}},
                {"op": "run", "function_id": "api", "mode": "async"},
                {"op": "ghost", "function_id": "nowhere", "mode": "sync"}],
            "open_external_hosts": ["docs.example.com"]},
}
APP_TILE = {"id": "mail", "title": "Mail", "position": {"row": 0, "order": 0, "width": 12},
            "block": {"type": "html_app", "config": {"module_id": "mailapp", "params": ["run"]}}}
HOST = "127.0.0.1:8050"
RUN = "a" * 64
REAL_EXECUTE = runner.execute_tile


class Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == key.lower():
                return v
        return default


class Request:
    def __init__(self, body, headers=None, host=HOST, content_length="auto"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        base = {"X-Strata-App": "1", "Content-Type": "application/json", "Origin": f"http://{HOST}"}
        base.update(headers or {})
        self.headers = Headers({k: v for k, v in base.items() if v is not None})
        self.host = host
        self.stream = io.BytesIO(raw)
        self.content_length = len(raw) if content_length == "auto" else content_length


class World:
    pass


@pytest.fixture()
def dev(monkeypatch):
    w = World()
    w.modules = {"mailapp": MODULE}
    w.results = {}
    w.runs = []
    monkeypatch.setattr(s3_loader, "load_module_json", lambda mid: w.modules[mid])
    monkeypatch.delenv("STRATABI_APP_CALLS_PER_MINUTE", raising=False)
    monkeypatch.delenv("STRATABI_APP_REQUESTS_PER_MINUTE", raising=False)
    html_app.clear_cache()

    def fake_execute(tile, inputs=None, **kw):
        w.runs.append({"tile": tile, **kw})
        op = (kw.get("event_extra") or {}).get("app", {}).get("op")
        if (tile.get("exec") or {}).get("sync"):
            return w.results.get(op, {"answer": op})
        return {"status": "RUNNING", "run_id": RUN}

    monkeypatch.setattr(runner, "execute_tile", fake_execute)
    yield w
    html_app.clear_cache()


def body(**changes):
    out = {"kind": "call", "tile": dict(APP_TILE), "dashboard_key": "mailapp", "runtime_session_id": "s1",
           "op": "state", "args": {}}
    out.update(changes)
    return out


def send(payload=None, **request_kw):
    out, status = html_app.handle(Request(body() if payload is None else payload, **request_kw))
    return status, out


def test_a_declared_sync_op_runs_as_a_tile_run(dev):
    dev.results["state"] = {"reports": []}
    assert send() == (200, {"ok": True, "value": {"reports": []}})
    run = dev.runs[-1]
    assert run["tile"]["exec"] == {"type": "lambda", "module_id": "mailapp", "lambda_index": 0, "sync": True,
                                   "timeout_seconds": 15}
    assert run["event_extra"] == {"app": {"op": "state", "args": {}}} and run["trigger_kind"] == "app"


def test_the_op_reaches_the_lambda_with_the_tile_event_plus_app(dev, monkeypatch):
    monkeypatch.setattr(runner, "execute_tile", REAL_EXECUTE)
    sent = []
    monkeypatch.setattr(runner, "resolve_module_for_execution", lambda mid, idx: {
        "module_id": mid, "lambda_index": idx, "version": "0.2.0", "lambda_name": "dev-mailapp-ui_handler",
        "lambda_arn": "arn:aws:lambda:us-east-1:111122223333:function:dev-mailapp-ui_handler"})
    monkeypatch.setattr(runner, "invoke_lambda_sync", lambda arn, payload, timeout: sent.append(payload)
                        or {"payload": {"status": "SUCCEEDED"}})
    monkeypatch.setattr(runner, "_get_status_table", lambda: type("T", (), {"put_item": lambda self, **k: None})())
    monkeypatch.setattr(runner, "load_result_from_status", lambda record, columns=None, **_: {"format": record["result_format"]})
    assert send(body(op="do", args={"manager": "lists"}))[1]["value"] == {"format": "json"}
    payload = sent[0]
    assert payload["app"] == {"op": "do", "args": {"manager": "lists"}} and payload["tile"]["id"] == "mail"
    assert payload["status_context"]["actor"] == "anonymous" and payload["trigger"] == "app"


def test_async_and_watch(dev, monkeypatch):
    assert send(body(op="run"))[1]["value"] == {"op": "run", "run": RUN, "status": "RUNNING"}
    rows = {"status": "RUNNING", "result_s3_key": "k"}
    monkeypatch.setattr(runner, "tile_run", lambda tile, key, session, run: dict(rows) if run == RUN else None)
    fake_s3(monkeypatch, {"k": (b"[1, 2]", "application/json")})
    assert send(body(kind="watch", op="run", run=RUN))[1]["value"] == {"status": "RUNNING", "message": ""}
    rows["status"] = "SUCCEEDED"
    assert send(body(kind="watch", op="run", run=RUN))[1]["value"] == {"status": "SUCCEEDED", "result": [1, 2]}
    assert send(body(kind="watch", op="state", run=RUN))[1]["code"] == "bad_request"
    assert send(body(kind="watch", op="run", run="x"))[1]["code"] == "unknown_run"


@pytest.mark.parametrize("headers", [{"X-Strata-App": None}, {"Content-Type": "text/plain"},
                                     {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": None}])
def test_1_csrf(dev, headers):
    status, out = send(body(tile="not a tile"), headers=headers)
    assert out["code"] == "csrf" and status in (403, 415) and dev.runs == []


def test_sizes_and_shapes(dev):
    big = json.dumps(body(args={"x": "y" * html_app.MAX_REQUEST_BYTES})).encode()
    assert send(big)[0] == 413 and send(big, content_length=None)[0] == 413
    assert send(b"{nope")[0] == 400 and send(body(kind="exec"))[1]["code"] == "bad_request"
    assert send(body(tile={"id": "x", "block": {"type": "markdown"}}))[1]["code"] == "bad_tile"
    assert send(body(tile="x"))[1]["code"] == "bad_tile"
    assert dev.runs == []


def test_3_the_op_and_4_its_args(dev):
    for op in ("nope", "ghost", None):
        assert send(body(op=op))[1]["code"] == "unknown_op"
    for args in ({}, {"manager": "payroll"}, [1]):
        assert send(body(op="do", args=args))[1]["code"] == "bad_args"
    dev.modules["mailapp"] = {**MODULE, "module_type": "app"}
    html_app.clear_cache()
    assert send()[1]["code"] == "not_an_app"
    assert dev.runs == []


def test_5_rates_and_result_size(dev, monkeypatch):
    monkeypatch.setenv("STRATABI_APP_CALLS_PER_MINUTE", "1")
    assert [send()[0] for _ in range(2)] == [200, 429]
    html_app.clear_cache()
    dev.results["state"] = {"blob": "x" * html_app.MAX_RESPONSE_BYTES}
    assert send()[1]["code"] == "result_too_large"


def test_download_presigns_the_runs_artifact(dev, monkeypatch):
    monkeypatch.setenv("STRATABI_SYSTEM_BUCKET", "sys")
    monkeypatch.setattr(runner, "tile_run", lambda *a: {"status": "SUCCEEDED", "result_s3_key": "runtime/results/r/result.json"})
    signed = []
    monkeypatch.setattr(s3_loader.s3, "generate_presigned_url", lambda op, Params, ExpiresIn: signed.append(Params) or "https://s3/x")
    assert send(body(kind="download", op="run", run=RUN))[1]["value"] == {"url": "https://s3/x"}
    assert signed[0]["ResponseContentDisposition"] == 'attachment; filename="result.json"'


def test_the_app_frame_and_page(dev, monkeypatch):
    package = external_blocks.Package(module_id="mailapp", block="app", version="1.0.0",
                                      manifest={"contract": 1, "block": "app", "version": "1.0.0", "kind": "app",
                                                "entry": "index.html"},
                                      entry="<html><head></head><body>mail</body></html>")
    monkeypatch.setattr(external_blocks, "find_row", lambda ref: {})
    monkeypatch.setattr(external_blocks, "load_package", lambda row: package)
    out = html_app.render_tile({**APP_TILE, "_card_class": "x"}, "dash", hidden_params=["run"])
    frame = out.children[0].kw
    assert frame["sandbox"] == "allow-scripts" and "connect-src 'none'" in frame["srcDoc"]
    assert f'"nonce":"{frame["data-strata-nonce"]}"' in frame["srcDoc"]
    assert "_card_class" not in json.loads(frame["data-strata-tile"])
    hidden = out.children[1].kw
    assert hidden["id"] == {"type": "tile-input", "tile_id": "run"} and hidden["value"] is None
    started = html_app.render_tile(APP_TILE, "dash", hidden_params=["run"], hidden_values={"run": "r-1"})
    assert started.children[1].kw["value"] == "r-1"
    with pytest.raises(external_blocks.BlockError, match="is an app, not a block"):
        external_blocks.render_document({"module_id": "mailapp", "block": "app"})

    monkeypatch.setattr(d, "load_module_json", lambda mid: MODULE)
    _stubs.stub_ctx("url")
    cfg, _ = d.load_dashboard_config("/dashboard/apps/mailapp", None, None, "", None, "u", {}, {})
    (tile,) = cfg["layout"]
    assert tile["_app_page"] is True and "sbi-card-match" in tile["_card_class"]
    assert d.toggle_dashboard_controls("/dashboard/apps/mailapp", cfg)[0] is True


def test_an_app_tiles_params_are_page_inputs(dev):
    config = {"layout": [dict(APP_TILE), {"id": "results", "triggered_by": ["mail"], "exec": {"type": "athena"},
                                          "query": {"sql": "select :run", "params": {"run": "run"}},
                                          "block": {"type": "table", "config": {}}}]}
    assert d._app_hidden_params(config) == {"mail": ["run"]}
    assert d._page_params(config, "?run=r1") == {"run": "r1"}
    assert d._with_resolved_triggers(config["layout"][1], config)["triggered_by"] == ["mail", "run"]


def test_a_link_starts_the_apps_hidden_param(dev, monkeypatch):
    # A link such as ?run=<id> starts the hidden input with that value, so the bridge hands it to the app
    # and the tiles that name it (the bridge prefers the page's inputs over the URL); other query
    # parameters are not the app's to start.
    config = {"layout": [dict(APP_TILE), {"id": "results", "triggered_by": ["mail"], "exec": {"type": "athena"},
                                          "query": {"sql": "select :run", "params": {"run": "run"}},
                                          "block": {"type": "table", "config": {}}}]}
    rendered = []
    monkeypatch.setattr(html_app, "render_tile", lambda t, key, **kw: rendered.append(kw) or "frame")
    assert d._render_static_tile(config["layout"][0], "dash", "", config) == "frame"
    assert rendered == [{"hidden_params": ["run"], "hidden_values": {}, "page": False}]
    rendered.clear()
    d._render_static_tile(config["layout"][0], "dash", "?run=abc&region=east", config)
    assert rendered == [{"hidden_params": ["run"], "hidden_values": {"run": "abc"}, "page": False}]


def test_an_installed_block_may_opt_in_to_params(dev, monkeypatch):
    block = external_blocks.Package(module_id="mailapp", block="tree", version="1.0.0",
                                    manifest={"contract": 1, "block": "tree", "version": "1.0.0", "entry": "r.html",
                                              "bridge": ["params"]}, entry="<html><head></head><body></body></html>")
    monkeypatch.setattr(external_blocks, "find_row", lambda ref: {})
    monkeypatch.setattr(external_blocks, "load_package", lambda row: block)
    info = {}
    doc, _ = external_blocks.render_document({"module_id": "mailapp", "block": "tree"}, info=info)
    assert info["bridge"] == "params" and "__strataParams" in doc


# ------------------------------------------------------------------- follow-up (Track E findings) --
class _Body:
    def __init__(self, data):
        self.data = data

    def read(self, n=-1):
        return self.data if n is None or n < 0 else self.data[:n]


def fake_s3(monkeypatch, objects, bucket="sys"):
    """s3_loader.s3 with get_object / head_object answering from {key: (bytes, content type)}."""
    monkeypatch.setenv("STRATABI_SYSTEM_BUCKET", bucket)
    fake = FakeS3(objects)
    monkeypatch.setattr(s3_loader, "s3", fake)
    return fake


class FakeS3:
    """s3_loader.s3 answering from {key: (bytes, content type)}; records what it presigns."""

    def __init__(self, objects):
        self.objects, self.signed = objects, []

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise KeyError("NoSuchKey")
        data, ctype = self.objects[Key]
        return {"Body": _Body(data), "ContentLength": len(data), **({"ContentType": ctype} if ctype else {})}

    def head_object(self, Bucket, Key):
        data, ctype = self.objects[Key]
        return {"ContentLength": len(data), **({"ContentType": ctype} if ctype else {})}

    def generate_presigned_url(self, op, Params, ExpiresIn):
        self.signed.append(Params)
        return "u"


def finished(monkeypatch, data, ctype, key="runtime/results/d/s/t/r/result.json", **row):
    monkeypatch.setattr(runner, "tile_run", lambda *a: {"status": "SUCCEEDED", "result_s3_key": key,
                                                        "result_format": "json", **row})
    fake_s3(monkeypatch, {key: (data, ctype)})
    return send(body(kind="watch", op="run", run=RUN))[1]["value"]


def test_watch_passes_the_modules_progress_message(dev, monkeypatch):
    monkeypatch.setattr(runner, "tile_run", lambda *a: {"status": "RUNNING", "message": "Scanned 3.1 GB of 8 GB",
                                                        "updated_at": "2026-11-30T20:00:00+00:00"})
    assert send(body(kind="watch", op="run", run=RUN))[1]["value"] == {
        "status": "RUNNING", "message": "Scanned 3.1 GB of 8 GB", "updated_at": "2026-11-30T20:00:00+00:00"}


def test_watch_returns_a_non_json_result_as_an_artifact_not_an_error(dev, monkeypatch):
    csv = b"site,hours\r\nnorth,12\r\n"
    assert finished(monkeypatch, csv, "text/csv; charset=utf-8") == {"status": "SUCCEEDED", "artifact": {
        "format": "csv", "name": "result.csv", "bytes": len(csv), "text": csv.decode()}}
    md = "| a |\n|---|\n| 1 |\n".encode()
    assert finished(monkeypatch, md, "text/markdown; charset=utf-8")["artifact"]["text"].startswith("| a |")
    assert finished(monkeypatch, b'{"rows": [1]}', "application/json") == {"status": "SUCCEEDED", "result": {"rows": [1]}}
    assert finished(monkeypatch, b'{"rows": [1]}', None) == {"status": "SUCCEEDED", "result": {"rows": [1]}}
    assert finished(monkeypatch, b"plain words", None)["artifact"] == {
        "format": "txt", "name": "result.json", "bytes": 11, "text": "plain words"}
    assert finished(monkeypatch, b"PAR1\x00\x01", "application/vnd.apache.parquet")["artifact"] == {
        "format": "parquet", "name": "result.parquet", "bytes": 6}                     # a reference: download it
    big = b"x" * (html_app.MAX_TEXT_BYTES + 1)
    assert finished(monkeypatch, big, "text/csv")["artifact"] == {"format": "csv", "name": "result.csv",
                                                                   "bytes": len(big)}
    assert finished(monkeypatch, b"\xff\xfe\x00", "text/plain")["artifact"] == {"format": "txt", "name": "result.txt",
                                                                                 "bytes": 3}
    monkeypatch.setattr(runner, "tile_run", lambda *a: {"status": "SUCCEEDED", "result_s3_key": "gone"})
    fake_s3(monkeypatch, {})
    assert send(body(kind="watch", op="run", run=RUN))[1]["value"] == {"status": "SUCCEEDED", "result": None}


def test_download_names_the_file_by_what_was_written(dev, monkeypatch):
    key = "runtime/results/d/s/t/r/result.json"
    monkeypatch.setattr(runner, "tile_run", lambda *a: {"status": "SUCCEEDED", "result_s3_key": key})
    fake = fake_s3(monkeypatch, {key: (b"a,b\n", "text/csv")})
    send(body(kind="download", op="run", run=RUN))
    send(body(kind="download", op="run", run=RUN, filename="lake export.csv"))
    assert [p["ResponseContentDisposition"] for p in fake.signed] == [
        'attachment; filename="result.csv"', 'attachment; filename="lake export.csv"']


def test_the_bridge_keeps_the_order_of_keys(dev):
    dev.results["state"] = {"zeta": 1, "alpha": {"two": 2, "one": 1}, "mid": [{"b": 1, "a": 2}]}
    out = send()[1]
    assert list(out["value"]) == ["zeta", "alpha", "mid"]
    text = html_app.response_body(out)
    assert text == '{"ok":true,"value":{"zeta":1,"alpha":{"two":2,"one":1},"mid":[{"b":1,"a":2}]}}'


def test_the_flask_route_keeps_the_order_of_keys(dev):
    flask = pytest.importorskip("flask")
    dev.results["state"] = {"zeta": 1, "alpha": 2}
    server = flask.Flask("t")
    html_app.install(server)
    r = server.test_client().post(html_app.ROUTE, json=body(), headers={"X-Strata-App": "1", "Origin": "http://localhost"})
    assert r.get_data(as_text=True) == '{"ok":true,"value":{"zeta":1,"alpha":2}}'
    assert r.mimetype == "application/json" and r.headers["Cache-Control"] == "no-store"


LAKE = {**MODULE, "module_id": "lake", "ui": {"show_refresh": True},
        "settings": {"interval_enabled": True, "interval_ms": 5000},
        "app": {**MODULE["app"], "layout": [
            {"id": "app", "position": {"row": 0, "order": 0, "width": 12},
             "block": {"type": "html_app", "config": {"params": ["run"], "height": "70vh"}}},
            {"id": "lake_result", "title": "Results", "position": {"row": 1, "order": 0, "width": 12},
             "triggered_by": ["run"], "load": {"mode": "input"},
             "exec": {"type": "lambda", "module_id": "lake", "lambda_index": 1},
             "block": {"type": "table", "config": {}}}]}}


def test_an_html_app_page_may_place_native_tiles_beside_the_app(dev, monkeypatch):
    dev.modules["lake"] = LAKE
    cfg = html_app.page_config(LAKE, "lake")
    app_tile, table = cfg["layout"]
    assert app_tile["block"]["config"] == {"params": ["run"], "height": "70vh", "module_id": "lake"}
    assert "module_id" not in LAKE["app"]["layout"][0]["block"]["config"]          # the manifest is untouched
    assert "_html_app_page" not in cfg and cfg["settings"] == LAKE["settings"] and not app_tile.get("_app_page")
    assert d._with_resolved_triggers(table, cfg)["triggered_by"] == ["run"]
    assert d._app_hidden_params(cfg) == {"app": ["run"]}
    monkeypatch.setattr(d, "load_module_json", lambda mid: LAKE)
    _stubs.stub_ctx("url")
    page, controls = d.load_dashboard_config("/dashboard/apps/lake", None, None, "", None, "u", {}, {})
    assert [t["id"] for t in page["layout"]] == ["app", "lake_result"]
    assert page["_module_ui"]["show_refresh"] is True                               # the module's own ui
    assert d.toggle_dashboard_controls("/dashboard/apps/lake", page)[0] is False


def test_without_app_layout_the_page_is_the_app_alone(dev):
    assert html_app.page_config(MODULE, "mailapp")["_html_app_page"] is True
    no_app = {**MODULE, "app": {**MODULE["app"], "layout": [LAKE["app"]["layout"][1]]}}
    assert html_app.page_config(no_app, "mailapp")["_html_app_page"] is True       # an app page always shows the app
