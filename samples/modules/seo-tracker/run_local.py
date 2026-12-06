"""Run the module without AWS: an in-memory mock S3 (moto), a stand-in for Lambda that calls the two handlers in
this process with the contract's event, and the two pages served with the Developer Edition's own preview. Filters
re-run the tiles exactly as they do against a deployed module.

  python run_local.py            serve http://127.0.0.1:8054/dashboard/seo_tracker_overview   (and _keywords)
  python run_local.py --check    run and render every tile of both pages, for the defaults and a few filter
                                 combinations (a tile that fails is listed; exit 1)
  (add --port N and --s3-port N when 8054 or 5066 is taken)
"""
import contextlib
import io
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _opt(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


MODULE_ID, BUCKET = "seo_tracker", "stratabi-mock"
S3_PORT, APP_PORT = int(_opt("--s3-port", 5066)), _opt("--port", "8054")
for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
    os.environ.pop(var, None)
os.environ.update({"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_REGION": "us-east-1",
                   "AWS_DEFAULT_REGION": "us-east-1", "AWS_ENDPOINT_URL": f"http://127.0.0.1:{S3_PORT}",
                   "STRATABI_SYSTEM_BUCKET": BUCKET, "STRATABI_MODULE_REGISTRY_TABLE": "local_module_registry",
                   "STRATABI_MODE": "local"})

import boto3  # noqa: E402
from moto.server import ThreadedMotoServer  # noqa: E402

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "src" / "seo"))
import build  # noqa: E402
import handler  # noqa: E402

CHECKS = [  # inputs the page's filters can hold; the first is the page's defaults
    {},
    {"period": "28", "device": "mobile", "country": "GB", "group": "desks", "brand": "nonbranded"},
    {"period": "180", "group": "guides", "brand": "branded"},
    {"group": "accessories", "brand": "branded"},          # an empty selection: tiles must still answer
]


def install_locally(module):
    """What an install does in a data plane, against the mock: the module's registry row, and the Lambdas called
    in-process instead of through AWS Lambda."""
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
    by_name = {f"local-{f['function_id']}": getattr(handler, f["handler"].split(".", 1)[1]) for f in module["lambdas"]}

    def invoke_in_process(arn, payload, timeout_seconds=None):
        return {"payload": by_name[arn.rsplit(":", 1)[1]](json.loads(json.dumps(payload, default=str))), "function_error": None}
    runner.invoke_lambda_sync = lambda_runner.invoke_lambda_sync = invoke_in_process


def check():
    from stratabi.core.renderer import render_block
    from stratabi.core.runner import execute_tile
    bad = 0
    for path in sorted((HERE / "local-pages").glob("*.json")):
        page = json.loads(path.read_text(encoding="utf-8"))
        for inputs in CHECKS:
            label = ", ".join(f"{k}={v}" for k, v in inputs.items()) or "defaults"
            print(f"{path.stem} [{label}]")
            for t in page["layout"]:
                if not t.get("exec"):
                    continue
                t0 = time.perf_counter()
                try:
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        result = execute_tile(t, inputs=inputs, dashboard_key=path.stem)
                    if isinstance(result, dict) and result.get("status") in ("FAILED", "RUNNING"):
                        raise RuntimeError(result.get("message") or result["status"])
                    with contextlib.redirect_stdout(io.StringIO()):
                        render_block(t["block"], result, tile_id=t["id"])
                    print(f"  ok   {t['id']}: {len(result)} row(s), {1000 * (time.perf_counter() - t0):.0f} ms")
                except Exception as exc:  # noqa: BLE001
                    bad += 1
                    print(f"  FAIL {t['id']}: {type(exc).__name__}: {exc}")
    print("every tile ok" if not bad else f"{bad} tile run(s) failed")
    return 1 if bad else 0


module = build.build()
server = ThreadedMotoServer(ip_address="127.0.0.1", port=S3_PORT, verbose=False)
server.start()
boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
try:
    install_locally(module)
    if "--check" in sys.argv:
        sys.exit(check())
    from stratabi.cli import main as stratabi_main
    sys.exit(stratabi_main(["preview", str(HERE / "local-pages"), "--host", "127.0.0.1", "--port", APP_PORT]))
finally:
    server.stop()
