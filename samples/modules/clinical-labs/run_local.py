"""Run the module without AWS: in-memory mock S3 (moto), each tile's Lambda called with a contract-shaped
sync event, then the pages checked (--check) or served.

  python run_local.py --check            run every tile of every page, render it headless
  python run_local.py                    serve the three pages, live: changing a control re-runs the functions
                                         in this process (http://127.0.0.1:8056/dashboard/clinical_labs_trend)
  python run_local.py --static           serve the cache stand-ins in local-pages/ (default inputs only)

All data is synthetic. Serves on 8056 and the mock S3 listens on 5068 (add --port N and --s3-port N when
either is taken).
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
def _opt(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


MODULE_ID, BUCKET = "clinical_labs", "stratabi-mock"
S3_PORT, APP_PORT = int(_opt("--s3-port", 5068)), _opt("--port", "8056")
for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
    os.environ.pop(var, None)
os.environ.update({"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_REGION": "us-east-1",
                   "AWS_DEFAULT_REGION": "us-east-1", "AWS_ENDPOINT_URL": f"http://127.0.0.1:{S3_PORT}",
                   "STRATABI_SYSTEM_BUCKET": BUCKET, "STRATABI_MODULE_REGISTRY_TABLE": "local_module_registry"})

import boto3  # noqa: E402
from moto.server import ThreadedMotoServer  # noqa: E402

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "src" / "labs"))
import build  # noqa: E402
import handler  # noqa: E402

module = build.build()
if not handler.FEED.exists():   # what scripts/build.sh does for the package; a warm function loads this file
    import importlib.util
    spec = importlib.util.spec_from_file_location("make_feed", HERE / "scripts" / "make_feed.py")
    mf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mf)
    mf.main(handler.FEED)

server = ThreadedMotoServer(ip_address="127.0.0.1", port=S3_PORT, verbose=False)
server.start()
boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
FNS = {f["function_id"]: getattr(handler, f["handler"].split(".", 1)[1]) for f in module["lambdas"]}
DEFAULTS = {}   # input_id -> its default, read from the page's controls


def defaults(page_layout):
    out = {}
    for t in page_layout:
        cfg = (t.get("block") or {}).get("config") or {}
        if (t.get("block") or {}).get("type") in ("input_select", "input_text", "input_range") and "input_id" in cfg:
            out[cfg["input_id"]] = cfg.get("value")
    return out


def call(page_id, tile, inputs, idx_to_fn):
    ex = tile["exec"]
    fn = idx_to_fn[ex["lambda_index"]]
    key = f"modules/{MODULE_ID}/{page_id}_{tile['id']}.parquet"  # where the stand-in page reads it
    return fn({"inputs": {"inputs": inputs}, "tile": {"id": tile["id"]}, "tile_id": tile["id"], "run_id": "local",
               "invocation": "sync", "status_context": {"system_bucket": BUCKET, "result_s3_key": key,
               "result_kind": "dataframe", "result_format": "parquet", "run_id": "local"}})


def install_live():
    """What the module's install does in a data plane, against the mock: the module's registry row, and the
    Lambdas called in this process instead of through AWS Lambda. Returns the folder of live pages."""
    ddb = boto3.client("dynamodb", region_name="us-east-1")
    ddb.create_table(TableName="local_module_registry", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "module_id", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "module_id", "KeyType": "HASH"}])
    fids = [f["function_id"] for f in module["lambdas"]]
    boto3.client("s3", region_name="us-east-1").put_object(Bucket=BUCKET, Key=f"analyst/modules/{MODULE_ID}/module.json",
                                                           Body=json.dumps(module).encode())
    ddb.put_item(TableName="local_module_registry", Item={
        "module_id": {"S": MODULE_ID}, "status": {"S": "active"}, "version": {"S": module["version"]},
        "module_type": {"S": module["module_type"]},
        "lambda_function_names": {"L": [{"S": f"local-{f}"} for f in fids]},
        "lambda_arns": {"L": [{"S": f"arn:aws:lambda:us-east-1:local:function:local-{f}"} for f in fids]}})
    from stratabi.core import lambda_runner, runner
    by_name = {f"local-{f}": FNS[f] for f in fids}

    def invoke_in_process(arn, payload, timeout_seconds=None):
        return {"payload": by_name[arn.rsplit(":", 1)[1]](json.loads(json.dumps(payload, default=str))), "function_error": None}
    runner.invoke_lambda_sync = lambda_runner.invoke_lambda_sync = invoke_in_process
    out = HERE / "tests" / "live-pages"
    out.mkdir(parents=True, exist_ok=True)
    nav = "  ".join(f"[{label}](/dashboard/{MODULE_ID}_{pid})" for pid, label, _ in build.PAGES)
    for p in module["pages"]:
        layout = json.loads(json.dumps(p["layout"]))
        for t in layout:
            if t["id"] == "intro":
                t["block"]["config"]["content"] += f"\n\nPages: {nav}"
        (out / f"{MODULE_ID}_{p['page_id']}.json").write_text(
            json.dumps({"name": f"{MODULE_ID}_{p['page_id']}", "description": p["label"], "layout": layout}, indent=2, ensure_ascii=False),
            encoding="utf-8")
    return out


try:
    idx_to_fn = {i: FNS[f["function_id"]] for i, f in enumerate(module["lambdas"])}
    bad = 0
    for page in module["pages"]:
        inputs = defaults(page["layout"])
        for t in page["layout"]:
            if not t.get("exec"):
                continue
            out = call(page["page_id"], t, inputs, idx_to_fn)
            print(f"{page['page_id']}/{t['id']}: {out['status']} ({out['message']})")
            bad += out["status"] != "SUCCEEDED"
    if bad:
        sys.exit(1)
    if "--check" in sys.argv:
        os.environ["STRATABI_MODE"] = "local"
        from stratabi.core.renderer import render_block
        from stratabi.core.runner import execute_tile
        for path in sorted((HERE / "local-pages").glob("*.json")):
            page = json.loads(path.read_text(encoding="utf-8"))
            for t in page["layout"]:
                try:
                    result = execute_tile(t, dashboard_key=page["name"]) if t.get("exec") else None
                    render_block(t["block"], result, tile_id=t["id"])
                    n = len(result) if result is not None and hasattr(result, "shape") else None
                    if t.get("exec") and not n:
                        raise ValueError("the tile returned no rows")
                    print(f"  ok   {page['name']}/{t['id']}: " + (f"{n} row(s)" if n is not None else "static"))
                except Exception as exc:  # noqa: BLE001
                    bad += 1
                    print(f"  FAIL {page['name']}/{t['id']}: {type(exc).__name__}: {exc}")
        sys.exit(1 if bad else 0)
    from stratabi.cli import main as stratabi_main
    if "--static" in sys.argv:
        pages = HERE / "local-pages"
    else:
        os.environ["STRATABI_MODE"] = "local"
        pages = install_live()
    sys.exit(stratabi_main(["preview", str(pages), "--host", "127.0.0.1", "--port", APP_PORT]))
finally:
    server.stop()
