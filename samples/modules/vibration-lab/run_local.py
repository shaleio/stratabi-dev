"""Run the module without AWS: in-memory mock S3 (moto), each tile's Lambda called with a contract-shaped
sync event over a short run (VIB_CHUNKS=4, 4.1 M samples; 50 = the full 51.2 M), the waveform's prefix result checked, then the
local page rendered headless (--check).

  python run_local.py --check [--condition inner] [--speed 2400]
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE_ID, BUCKET, S3_PORT = "vibration_lab", "stratabi-mock", 5061
os.environ.setdefault("VIB_CHUNKS", "4")   # 4 x 1.024 M = 4.1 M samples; VIB_CHUNKS=50 is the full 51.2 M
for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
    os.environ.pop(var, None)
os.environ.update({"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_REGION": "us-east-1",
                   "AWS_DEFAULT_REGION": "us-east-1", "AWS_ENDPOINT_URL": f"http://127.0.0.1:{S3_PORT}",
                   "STRATABI_SYSTEM_BUCKET": BUCKET})

import boto3  # noqa: E402
from moto.server import ThreadedMotoServer  # noqa: E402

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "src" / "vib"))
import build  # noqa: E402
import handler  # noqa: E402

arg = lambda k: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else ""  # noqa: E731
inputs = {k: arg("--" + k) for k in ("condition", "speed") if arg("--" + k)}
module = build.build()
server = ThreadedMotoServer(ip_address="127.0.0.1", port=S3_PORT, verbose=False)
server.start()
s3 = boto3.client("s3", region_name="us-east-1")
s3.create_bucket(Bucket=BUCKET)
try:
    for t in module["layout"]:
        if not t.get("exec"):
            continue
        key = f"modules/{MODULE_ID}/{t['id']}.parquet"
        out = handler.handler({"inputs": {"inputs": inputs}, "tile": {"id": t["id"]}, "tile_id": t["id"], "run_id": "local",
                               "invocation": "sync", "status_context": {
                                   "system_bucket": BUCKET, "result_s3_key": key, "result_kind": "dataframe",
                                   "result_format": "parquet", "run_id": "local", "execution_id": "a" * 32}})
        print(f"{t['id']}: {out['status']} ({out['message']})")
        if out["status"] != "SUCCEEDED":
            sys.exit(1)
    import pyarrow.dataset as ds
    import pyarrow.fs as pafs
    man = json.loads(s3.get_object(Bucket=BUCKET, Key=f"modules/{MODULE_ID}/waveform/{'a' * 32}/_manifest.json")["Body"].read())
    print("manifest:", man["rows"], "rows,", len(man["parts"]), "parts,", man["bytes"], "bytes")
    fs = pafs.S3FileSystem(access_key="testing", secret_key="testing", endpoint_override=f"127.0.0.1:{S3_PORT}", scheme="http")
    tbl = ds.dataset([f"{BUCKET}/{p['key']}" for p in man["parts"]], filesystem=fs, format="parquet").to_table()
    assert tbl.num_rows == man["rows"], (tbl.num_rows, man["rows"])
    print("read back:", tbl.schema.names, tbl.num_rows)
    if "--check" in sys.argv:
        os.environ["STRATABI_MODE"] = "local"
        from stratabi.core.renderer import render_block
        from stratabi.core.runner import execute_tile
        page = json.loads((HERE / "local-pages" / "vibration_lab.json").read_text(encoding="utf-8"))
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
finally:
    server.stop()
