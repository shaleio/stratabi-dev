#!/usr/bin/env python3
"""Build the StrataBI SDK module bundle consumed by StrataCI.

Assembles a CLEAN, deterministic ``stratabi_dev-<version>-module.zip`` from the tracked source files and the
Lambda layer built by ``infra/lambda/layer/build_layer.py``, plus a SHA-256 checksum and a release manifest.
Nothing is committed: the release workflow attaches all three to the version's GitHub release, where
``stratactl dev install`` finds them (the manifest first, then the zip it names, checked against its SHA-256).

Bundle layout (conforms to the runner manifest schema; see bundle/stratabi-module.json):

    stratabi_dev-<version>-module.zip
    ├── stratabi-module.json      # runner manifest (module_id/version/state_key/…)
    ├── LICENSE.md                # SGCL v1.0.2
    ├── README.md
    ├── config/config.json
    ├── tofu/                     # the data-plane OpenTofu (from infra/, cleaned)
    └── stratabi/themes/          # theme assets, so tofu's ${path.module}/../stratabi/themes resolves

Determinism: files are added in sorted order with a fixed timestamp, so the same
inputs produce a byte-identical zip (stable SHA-256).

Usage:
    python infra/lambda/layer/build_layer.py
    python build_module_bundle.py [--out dist] [--version X.Y.Z]

The bundle is not signed. Its SHA-256 is in the release manifest, and StrataCI's runner checks it before anything
is unpacked. A deployment that sets STRATA_REQUIRE_SIGNATURE=1 refuses it (SECURITY.md, "Data-plane bundle").
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODULE_ID = "stratabi_dev"
MANIFEST = f"{MODULE_ID}-release.json"      # the same name in every release: stratactl asks for it by name
LAYER = "infra/lambda/pandas-layer-py3.13-arm64.zip"
FIXED_TS = (1980, 1, 1, 0, 0, 0)  # zip epoch — deterministic mtime

# Files/dirs copied into the bundle: (source relative to repo root, dest in bundle).
INCLUDE_FILES = [
    ("bundle/stratabi-module.json", "stratabi-module.json"),
    ("LICENSE.md", "LICENSE.md"),
    ("README.md", "README.md"),
    ("config.json", "config/config.json"),
]
# Directory trees copied RECURSIVELY with structure preserved: (source dir, dest prefix).
# The whole data-plane `infra/` tree ships as `tofu/` — not only the .tf files but the
# Lambda sources, the prebuilt Lambda/layer .zip artifacts, and the seed JSON that the
# tofu references via ${path.module}/lambda|build|bootstrap. Anything matching EXCLUDE
# is dropped. Themes ship too, so ${path.module}/../stratabi/themes resolves.
INCLUDE_TREES = [
    ("infra", "tofu"),
    ("stratabi/themes", "stratabi/themes"),
]
# Never bundle these (matched against the path RELATIVE to each tree root), tracked or not. The one zip
# the bundle needs, the Lambda layer, is added by name. We drop what tofu writes itself
# (build/, the two functions' archives), plans, local provider cache + lock (the runner runs its own
# `tofu init` on linux, so a host-generated lock would fail checksum verification),
# state, local tfvars, and junk.
EXCLUDE = re.compile(
    r"^build/|(^|/)\.terraform|\.tfstate|\.tfvars(\.|$)|(^|/)__pycache__(/|$)|(^|/)\.git|\.(bin|tfplan|plan|log|zip)$|_override\.tf$")


def _tracked() -> set[str] | None:
    """What git tracks here, or None outside a checkout: a used working copy holds plans, settings and old builds."""
    if not (ROOT / ".git").exists():
        return None
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    return set(out.stdout.decode("utf-8").split("\0"))


def _version() -> str:
    txt = (ROOT / "stratabi" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', txt)
    return m.group(1) if m else "0.0.0"


def _collect() -> list[tuple[Path, str]]:
    if not (ROOT / LAYER).is_file():   # not in git; without it the bundle builds, and its plan fails in the user's account
        raise SystemExit(f"error: {LAYER} is missing. Build it first: python infra/lambda/layer/build_layer.py")
    tracked = _tracked()
    items: list[tuple[Path, str]] = [(ROOT / LAYER, LAYER.replace("infra/", "tofu/", 1))]
    for src, dest in INCLUDE_FILES:
        p = ROOT / src
        if not p.is_file():
            raise SystemExit(f"error: required bundle file missing: {src}")
        items.append((p, dest))
    for src_dir, dest_prefix in INCLUDE_TREES:
        base = ROOT / src_dir
        if not base.is_dir():
            raise SystemExit(f"error: required bundle dir missing: {src_dir}")
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(base).as_posix()
            if EXCLUDE.search(rel) or (tracked is not None and f"{src_dir}/{rel}" not in tracked):
                continue
            items.append((p, f"{dest_prefix}/{rel}"))
    # De-dupe by dest, keep sorted for determinism.
    seen: dict[str, Path] = {}
    for p, dest in items:
        seen[dest] = p
    return [(p, dest) for dest, p in sorted(seen.items())]


def build(out_dir: Path, version: str) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"{MODULE_ID}-{version}-module.zip"
    items = _collect()

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for src, dest in items:
            zi = zipfile.ZipInfo(dest, date_time=FIXED_TS)
            zi.external_attr = 0o644 << 16
            body = src.read_bytes()
            if dest == "stratabi-module.json":   # the file in the repository is not bumped with each release
                body = (json.dumps({**json.loads(body), "version": version}, indent=2) + "\n").encode("utf-8")
            zf.writestr(zi, body)

    data = zip_path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    (out_dir / f"{zip_path.name}.sha256").write_text(f"{sha}  {zip_path.name}\n")

    manifest = {
        "module_id": MODULE_ID,
        "version": version,
        "artifact": zip_path.name,
        "sha256": sha,
        "bytes": len(data),
        "files": [dest for _, dest in items],
    }
    (out_dir / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print(f"built  {zip_path}")
    print(f"sha256 {sha}")
    print(f"files  {len(items)}")
    print(f"manifest {out_dir / MANIFEST}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the StrataBI SDK module bundle.")
    ap.add_argument("--out", default="dist", help="Output directory (default: dist).")
    ap.add_argument("--version", default=None, help="Override version (default: stratabi.__version__).")
    a = ap.parse_args(argv)
    return build(ROOT / a.out if not Path(a.out).is_absolute() else Path(a.out),
                 a.version or _version())


if __name__ == "__main__":
    raise SystemExit(main())
