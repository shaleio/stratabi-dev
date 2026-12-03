"""Run the module without AWS: in-memory mock S3 (moto), each tile's Lambda called with a contract-shaped
sync event, then the local page checked (--check) or served.

  python run_local.py --check [--component hpt] [--engine TF-884203]    run every tile, render it headless
  python run_local.py                                                   serve http://127.0.0.1:8052/dashboard/engine_health
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE_ID, BUCKET, S3_PORT, APP_PORT = "engine_health", "stratabi-mock", 5059, "8052"
for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
    os.environ.pop(var, None)
os.environ.update({"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_REGION": "us-east-1",
                   "AWS_DEFAULT_REGION": "us-east-1", "AWS_ENDPOINT_URL": f"http://127.0.0.1:{S3_PORT}",
                   "STRATABI_SYSTEM_BUCKET": BUCKET})

import boto3  # noqa: E402
from moto.server import ThreadedMotoServer  # noqa: E402

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "src" / "engine"))
import build  # noqa: E402
import handler  # noqa: E402

arg = lambda k: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else ""  # noqa: E731
inputs = {k: arg("--" + k) for k in ("component", "engine") if arg("--" + k)}
module = build.build()
server = ThreadedMotoServer(ip_address="127.0.0.1", port=S3_PORT, verbose=False)
server.start()
boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
try:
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
    key = "modules/engine_health/_op.json"
    out = handler.state_handler({"app": {"op": "engine_state", "args": {"engine": inputs.get("engine")}}, "tile_id": "",
                                 "invocation": "sync", "status_context": {"system_bucket": BUCKET, "result_s3_key": key}})
    body = json.loads(boto3.client("s3").get_object(Bucket=BUCKET, Key=key)["Body"].read())
    print(f"app op engine_state: {out['status']}, {len(body['components'])} components, {len(body['engines'])} engines")
    if "--check" in sys.argv:
        os.environ["STRATABI_MODE"] = "local"
        from stratabi.core.renderer import render_block
        from stratabi.core.runner import execute_tile
        page = json.loads((HERE / "local-pages" / "engine_health.json").read_text(encoding="utf-8"))
        bad = 0
        for t in page["layout"]:
            try:
                result = execute_tile(t, dashboard_key="engine_health") if t.get("exec") else None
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
