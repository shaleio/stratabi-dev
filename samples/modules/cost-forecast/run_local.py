"""Run the module without AWS: in-memory mock S3 (moto), each tile's Lambda called with a contract-shaped
sync event, then the local page checked (--check) or served.

  python run_local.py --check [--center Logistics] [--category Freight]   run every tile, render it headless
  python run_local.py --app                                               serve the real page: controls, Apply,
                                                                          the scenario designer app and its tiles at
                                                                          http://127.0.0.1:8067/dashboard/cost_forecast_app
  python run_local.py                                                     only the tiles, over the default inputs
"""
import os

for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):   # before numpy (see handler.py)
    os.environ.setdefault(_var, "1")

import json  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

HERE = Path(__file__).resolve().parent
MODULE_ID, BUCKET, S3_PORT, APP_PORT = "cost_forecast", "stratabi-mock", 5067, "8067"
for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
    os.environ.pop(var, None)
os.environ.update({"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_REGION": "us-east-1",
                   "AWS_DEFAULT_REGION": "us-east-1", "AWS_ENDPOINT_URL": f"http://127.0.0.1:{S3_PORT}",
                   "STRATABI_SYSTEM_BUCKET": BUCKET,
                   "STRATABI_MODULE_REGISTRY_TABLE": "local_module_registry",
                   "STRATABI_EXTERNAL_BLOCKS_TABLE": "local_external_blocks"})

import boto3  # noqa: E402
from moto.server import ThreadedMotoServer  # noqa: E402

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "src" / "costfc"))
import build  # noqa: E402
import handler  # noqa: E402

arg = lambda k: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else ""  # noqa: E731
inputs = {"center": "ALL", "category": "ALL", "horizon": "12", "level": "95", "seasonal": "on", "order": "auto"}
inputs.update({k: arg("--" + k) for k in ("center", "category", "horizon", "level", "seasonal", "order") if arg("--" + k)})
module = build.build()
server = ThreadedMotoServer(ip_address="127.0.0.1", port=S3_PORT, verbose=False)
server.start()
boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)


def install_app_locally():
    """What `stratactl install` plus the module's tofu do in a data plane, against the mock: the module's
    registry row and module.json, the app package in the external-block registry (files hash-checked by
    StrataBI when it renders), and the Lambdas called in-process instead of through AWS Lambda."""
    import hashlib
    ddb = boto3.client("dynamodb", region_name="us-east-1")
    s3 = boto3.client("s3", region_name="us-east-1")
    ddb.create_table(TableName="local_module_registry", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "module_id", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "module_id", "KeyType": "HASH"}])
    ddb.create_table(TableName="local_external_blocks", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "module_id", "AttributeType": "S"},
                                           {"AttributeName": "block_version", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "module_id", "KeyType": "HASH"},
                                {"AttributeName": "block_version", "KeyType": "RANGE"}])
    fids = [f["function_id"] for f in module["lambdas"]]
    s3.put_object(Bucket=BUCKET, Key=f"analyst/modules/{MODULE_ID}/module.json", Body=json.dumps(module).encode())
    ddb.put_item(TableName="local_module_registry", Item={
        "module_id": {"S": MODULE_ID}, "status": {"S": "active"}, "version": {"S": module["version"]},
        "module_type": {"S": module["module_type"]},
        "lambda_function_names": {"L": [{"S": f"local-{f}"} for f in fids]},
        "lambda_arns": {"L": [{"S": f"arn:aws:lambda:us-east-1:local:function:local-{f}"} for f in fids]}})
    src = HERE / "blocks" / build.APP_BLOCK
    manifest = json.loads((src / "block.json").read_text(encoding="utf-8"))
    block, version = manifest["block"], manifest["version"]
    prefix = f"external-blocks/{MODULE_ID}/{block}/{version}/"
    files = []
    for name in ["block.json", manifest["entry"], *manifest["assets"]]:
        body = (src / name).read_bytes()
        s3.put_object(Bucket=BUCKET, Key=prefix + name, Body=body)
        files.append({"M": {"path": {"S": name}, "sha256": {"S": hashlib.sha256(body).hexdigest()}}})
    ddb.put_item(TableName="local_external_blocks", Item={
        "module_id": {"S": MODULE_ID}, "block_version": {"S": f"{block}#{version}"}, "block_id": {"S": block},
        "version": {"S": version}, "status": {"S": "active"}, "contract": {"N": "1"},
        "s3_bucket": {"S": BUCKET}, "s3_prefix": {"S": prefix}, "files": {"L": files}})
    # AWS Lambda is not available here: call each function's handler in this process, with the same event.
    from stratabi.core import lambda_runner, runner
    by_name = {f"local-{f['function_id']}": getattr(handler, f["handler"].split(".", 1)[1]) for f in module["lambdas"]}

    def invoke_in_process(arn, payload, timeout_seconds=None):
        return {"payload": by_name[arn.rsplit(":", 1)[1]](json.loads(json.dumps(payload, default=str))), "function_error": None}
    runner.invoke_lambda_sync = lambda_runner.invoke_lambda_sync = invoke_in_process
    # the module's own page: its app tile (named by module id) beside the real lambda tiles
    page = {"name": f"{MODULE_ID}_app", "description": module["description"],
            "layout": json.loads(json.dumps(module["app"]["layout"]))}
    for t in page["layout"]:
        if t["block"]["type"] == "html_app":
            t["block"]["config"]["module_id"] = MODULE_ID
    out = HERE / "tests" / "app-pages"
    out.mkdir(exist_ok=True)
    (out / f"{MODULE_ID}_app.json").write_text(json.dumps(page, indent=2), encoding="utf-8")
    return out


try:
    if "--app" in sys.argv:
        os.environ["STRATABI_MODE"] = "local"
        pages = install_app_locally()
        from stratabi.cli import main as stratabi_main
        sys.exit(stratabi_main(["preview", str(pages), "--host", "127.0.0.1", "--port", APP_PORT]))
    for t in module["app"]["layout"]:
        ex = t.get("exec")
        if not ex:
            continue
        entry = getattr(handler, module["lambdas"][ex["lambda_index"]]["handler"].split(".", 1)[1])
        key = f"modules/{MODULE_ID}/{t['id']}.parquet"
        out = entry({"inputs": {"inputs": inputs}, "tile": {"id": t["id"]}, "tile_id": t["id"], "run_id": "local",
                     "invocation": "sync", "status_context": {"system_bucket": BUCKET, "result_s3_key": key,
                     "result_kind": "dataframe", "result_format": "parquet", "run_id": "local"}})
        print(f"{t['id']}: {out['status']} ({out['message']})")
        if out["status"] != "SUCCEEDED":
            sys.exit(1)
    # the app operation, as the bridge would run it
    key = f"modules/{MODULE_ID}/_op.json"
    out = handler.drivers_handler({"app": {"op": "scenario", "args": {"center": inputs["center"], "category": inputs["category"],
                                                                      "horizon": inputs["horizon"], "path": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 10, 10, 10]}},
                                   "tile_id": "", "invocation": "sync",
                                   "status_context": {"system_bucket": BUCKET, "result_s3_key": key}})
    body = json.loads(boto3.client("s3").get_object(Bucket=BUCKET, Key=key)["Body"].read())
    print(f"app op scenario: {out['status']}, {len(body['drivers'])} drivers, energy +10% moves cost "
          f"{body['impact_pct']:+.2f}% in month {body['horizon']}")
    if "--check" in sys.argv:
        os.environ["STRATABI_MODE"] = "local"
        from stratabi.core.renderer import render_block
        from stratabi.core.runner import execute_tile
        page = json.loads((HERE / "local-pages" / f"{MODULE_ID}.json").read_text(encoding="utf-8"))
        bad = 0
        for t in page["layout"]:
            try:
                result = execute_tile(t, dashboard_key=MODULE_ID) if t.get("exec") else None
                render_block(t["block"], result, tile_id=t["id"])
                print(f"  ok   {t['id']}: " + (f"{len(result)} row(s)" if result is not None and hasattr(result, "shape") else "static"))
            except Exception as exc:  # noqa: BLE001
                bad += 1
                print(f"  FAIL {t['id']}: {type(exc).__name__}: {exc}")
        sys.exit(1 if bad else 0)
    from stratabi.cli import main as stratabi_main
    sys.exit(stratabi_main(["preview", str(HERE / "local-pages"), "--host", "127.0.0.1", "--port", APP_PORT]))
finally:
    server.stop()
