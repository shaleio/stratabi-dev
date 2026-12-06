"""Run the module without AWS: in-memory mock S3 (moto), each tile's Lambda called with a contract-shaped
sync event, then the local page checked (--check) or served.

  python run_local.py --check [--county 06037] [--metric screening] [--year 2021]
                                                                        run every tile and the county_map op, render each tile headless
  (add --port N and --s3-port N when 8053 or 5060 is taken)
  python run_local.py                                                   serve http://127.0.0.1:8053/dashboard/county_map
  python run_local.py --app                                             serve the real app: the map, the bridge, the four tiles
                                                                        at http://127.0.0.1:8053/dashboard/county_map_app
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

def _opt(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


MODULE_ID, BUCKET = "county_map", "stratabi-mock"
S3_PORT, APP_PORT = int(_opt("--s3-port", 5060)), _opt("--port", "8053")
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
sys.path.insert(0, str(HERE / "src" / "county"))
import build  # noqa: E402
import handler  # noqa: E402

arg = lambda k: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else ""  # noqa: E731
inputs = {k: arg("--" + k) for k in ("county", "metric", "year") if arg("--" + k)}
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
    src = HERE / "blocks" / "county_app"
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
    # the module's own page: its app tile (named by module id) over the real lambda tiles
    page = {"name": "county_map_app", "description": module["description"], "layout": json.loads(json.dumps(module["app"]["layout"]))}
    for t in page["layout"]:
        if t["block"]["type"] == "html_app":
            t["block"]["config"]["module_id"] = MODULE_ID
    out = HERE / "tests" / "app-pages"
    out.mkdir(exist_ok=True)
    (out / "county_map_app.json").write_text(json.dumps(page, indent=2), encoding="utf-8")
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
    # the app operation, as the bridge would run it
    key = "modules/county_map/_op.json"
    out = handler.data_handler({"app": {"op": "county_map", "args": {"metric": inputs.get("metric", "diabetes_control"), "year": int(inputs.get("year", 2024))}}, "tile_id": "",
                                 "invocation": "sync", "status_context": {"system_bucket": BUCKET, "result_s3_key": key}})
    body = json.loads(boto3.client("s3").get_object(Bucket=BUCKET, Key=key)["Body"].read())
    print(f"app op county_map: {out['status']}, {len(body['values'])} counties with a value, {len(body['suppressed'])} suppressed ({len(json.dumps(body)):,} bytes)")
    if "--check" in sys.argv:
        os.environ["STRATABI_MODE"] = "local"
        from stratabi.core.renderer import render_block
        from stratabi.core.runner import execute_tile
        page = json.loads((HERE / "local-pages" / "county_map.json").read_text(encoding="utf-8"))
        bad = 0
        for t in page["layout"]:
            try:
                result = execute_tile(t, dashboard_key="county_map") if t.get("exec") else None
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
