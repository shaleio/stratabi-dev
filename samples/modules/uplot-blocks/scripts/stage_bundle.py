#!/usr/bin/env python3
"""Stage a module directory as a StrataBI bundle and zip it — for installing a module from your
own bucket (`stratactl install customer_s3/<module_id>`) without publishing it to StrataHQ.

    python scripts/stage_bundle.py <module dir> <output dir>      e.g.  python scripts/stage_bundle.py . ../stratabi-uplot-blocks-build

Produces what StrataHQ's publish step produces, minus the signature:

    <output dir>/bundle/      stratabi-module.json, module.json, llm_context.txt, tofu/,
                              and blocks/ and sample/ when the module has them
    <output dir>/module.zip   upload to s3://<strataci bucket>/artifacts/<module_id>/<version>/module.zip

The module directory is expected to look like this repository: `stratahq-bundle/` (the
installer manifest), `tofu/`, `module.json`, `llm_context.txt`.
"""
from __future__ import annotations

import json
import shutil
import sys
import zipfile
from pathlib import Path

EXCLUDE_DIRS = {".terraform", "build", "__pycache__", ".git", ".github"}
COPY_IF_PRESENT = ("blocks", "sample")


def excluded(name: str) -> bool:
    return (name == "terraform.tfvars" or ".tfstate" in name or name.endswith(".pyc")
            or name == ".terraform.lock.hcl")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[3].strip(), file=sys.stderr)
        return 2
    module, out = Path(argv[1]).resolve(), Path(argv[2]).resolve()
    manifest_path = module / "stratahq-bundle" / "stratabi-module.json"
    if not manifest_path.is_file() or not (module / "tofu").is_dir():
        print(f"error: {module} is not a module directory (needs stratahq-bundle/stratabi-module.json and tofu/)",
              file=sys.stderr)
        return 2
    if out == module or module in out.parents:
        print("error: the output directory must be outside the module directory", file=sys.stderr)
        return 2
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    stage = out / "bundle"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    ignore = shutil.ignore_patterns(*EXCLUDE_DIRS, "*.pyc", "terraform.tfvars", "*.tfstate*", ".terraform.lock.hcl")
    shutil.copytree(module / "stratahq-bundle", stage, dirs_exist_ok=True, ignore=ignore)
    for name in ("module.json", "llm_context.txt"):
        if (module / name).is_file():
            shutil.copyfile(module / name, stage / name)
    for name in COPY_IF_PRESENT:
        if (module / name).is_dir():
            shutil.copytree(module / name, stage / name, ignore=ignore)
    shutil.copytree(module / "tofu", stage / "tofu", ignore=ignore)

    zip_path = out / "module.zip"
    count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(stage.rglob("*")):
            if path.is_file() and not excluded(path.name) and not (set(path.relative_to(stage).parts) & EXCLUDE_DIRS):
                z.write(path, path.relative_to(stage).as_posix())
                count += 1
    print(f"staged {manifest['module_id']} {manifest['version']}: {count} files")
    print(f"  bundle: {stage}")
    print(f"  zip:    {zip_path}")
    print(f"  upload: s3://<strataci bucket>/artifacts/{manifest['module_id']}/{manifest['version']}/module.zip")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
