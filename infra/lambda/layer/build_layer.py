#!/usr/bin/env python3
"""Build StrataBI's Lambda layer (Python 3.13, arm64) from hash-pinned wheels.

The layer gives the async Athena Lambda (awswrangler) and the module Lambdas that attach it (the
example modules in samples/modules: pandas, numpy, pyarrow) their Python packages. Tofu publishes it
as ``<name_prefix>-awswrangler-py313-arm64``; modules look it up by that name, so the name stays
although the layer is no longer the AWS SDK for pandas release zip.

Why it is built here: the AWS SDK for pandas release zip holds 44 packages, most of them for
awswrangler features nothing here uses (Redshift, MySQL, PostgreSQL, OpenSearch, Neptune, Excel), and
an update to any of them waits for an AWS release. This layer holds only what its
Lambdas import, each package pinned by version and wheel hash in ``requirements.lock``, so one
advisory means one line changed.

What the build does:
  1. Reads ``requirements.lock`` (pip's format: ``name==version --hash=sha256:<hex>``, so
     ``pip download --require-hashes`` and OSV scanners read it too).
  2. Finds each wheel on PyPI by its pinned hash, downloads it (or takes it from ``--wheels``) and
     checks its sha256. Wheels only: no code from a package runs during the build.
  3. Leaves out what a Lambda never loads (``OMIT`` below: test suites, C/C++ headers and Cython
     sources, Arrow Flight, Arrow's S3 filesystem) and the duplicate copies of a shared library that
     a wheel carries instead of symlinks. Every file it keeps is byte for byte the wheel's.
  4. Checks that every shared library's NEEDED entries resolve inside the layer or to the system
     libraries a manylinux wheel may expect, and that the unzipped size stays under ``MAX_MIB``.
  5. Writes ``python/...`` into the zip in sorted order with a fixed timestamp and fixed modes:
     the same lock gives the same files, and with the same zlib the same zip bytes.

Usage (stdlib only, any OS):
  python3 infra/lambda/layer/build_layer.py                    # -> infra/lambda/pandas-layer-py3.13-arm64.zip
  python3 infra/lambda/layer/build_layer.py --wheels DIR       # keep downloaded wheels in DIR (re-checked)
  python3 infra/lambda/layer/build_layer.py --pin pandas==3.1.3 numpy==2.5.6   # print lock lines (maintainers)
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import struct
import sys
import tempfile
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LOCK = os.path.join(HERE, "requirements.lock")
DEFAULT_OUT = os.path.join(os.path.dirname(HERE), "pandas-layer-py3.13-arm64.zip")

# Lambda allows 250 MiB unzipped for a function and its layers together. The layer this replaced was
# 188.7 MiB, and module packages were sized against that, so this one must not be bigger.
MAX_MIB = 188.7

# Files a Lambda never loads. Matched against the path inside the wheel.
OMIT = [
    (re.compile(r"^(numpy|pandas|pyarrow)/(.+/)?tests/"), "test suites"),
    (re.compile(r"^pyarrow/_pyarrow_cpp_tests\."), "pyarrow's C++ test module"),
    (re.compile(r"^pyarrow/(include|includes|src)/"), "C++ headers and sources, Cython declarations"),
    (re.compile(r"^pyarrow/.+\.(pyx|pxd|pxi)$"), "Cython sources"),
    (re.compile(r"^numpy/_core/(include|lib)/"), "C headers and the static library for building extensions"),
    # Arrow Flight (RPC): nothing here imports pyarrow.flight, and libarrow_flight is the largest single
    # file (28 MiB). Only _flight and libarrow_python_flight need it (checked below by NEEDED).
    (re.compile(r"^pyarrow/(_flight\.|libarrow_flight\.so|libarrow_python_flight\.so)"), "Arrow Flight"),
    # Arrow's own S3 filesystem (with its own curl and OpenSSL). The Lambdas reach S3 through boto3, and
    # the layer this replaced was built without it, so pyarrow.fs.S3FileSystem was never available.
    # pyarrow.fs imports _s3fs only if it is there.
    (re.compile(r"^pyarrow/(_s3fs\.|libarrow_s3\.so)"), "Arrow S3 filesystem"),
]

# What a manylinux wheel may expect from the system (glibc, libstdc++, libgcc), all in the Lambda runtime.
SYSTEM_LIBS = {
    "libc.so.6", "libm.so.6", "libdl.so.2", "librt.so.1", "libpthread.so.0", "libutil.so.1",
    "libresolv.so.2", "libstdc++.so.6", "libgcc_s.so.1", "ld-linux-aarch64.so.1", "ld-linux-x86-64.so.2",
}

FIXED_TS = (1980, 1, 1, 0, 0, 0)
LOCK_LINE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)((?:\s+--hash=sha256:[0-9a-f]{64})+)\s*$")
UA = {"User-Agent": "stratabi-layer-build/1.0"}


def read_lock(path: str) -> list[tuple[str, str, set[str]]]:
    pins = []
    for n, raw in enumerate(open(path, encoding="utf-8"), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = LOCK_LINE.match(line)
        if not m:
            raise SystemExit(f"{path}:{n}: expected `name==version --hash=sha256:<hex>`: {raw.strip()}")
        pins.append((m.group(1), m.group(2), set(re.findall(r"[0-9a-f]{64}", m.group(3)))))
    if not pins:
        raise SystemExit(f"{path}: no packages")
    return pins


def fetch_json(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return json.load(r)


def fetch_bytes(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r:
        return r.read()


def wheel_for(name: str, version: str, hashes: set[str], cache: str) -> tuple[str, bytes]:
    """The wheel of name==version whose sha256 is one of the pinned hashes."""
    for f in os.listdir(cache):
        p = os.path.join(cache, f)
        if f.endswith(".whl") and os.path.isfile(p):
            data = open(p, "rb").read()
            if hashlib.sha256(data).hexdigest() in hashes:
                return f, data
    files = fetch_json(f"https://pypi.org/pypi/{name}/{version}/json")["urls"]
    match = [f for f in files if f["digests"]["sha256"] in hashes]
    if not match:
        raise SystemExit(f"{name}=={version}: PyPI has no file with a pinned hash")
    f = match[0]
    if not f["filename"].endswith(".whl"):
        raise SystemExit(f"{name}=={version}: the pinned file {f['filename']} is not a wheel")
    data = fetch_bytes(f["url"])
    if hashlib.sha256(data).hexdigest() != f["digests"]["sha256"]:
        raise SystemExit(f"{name}=={version}: downloaded {f['filename']} does not match its pinned hash")
    with open(os.path.join(cache, f["filename"]), "wb") as fh:
        fh.write(data)
    return f["filename"], data


def elf_dynamic(data: bytes) -> tuple[str | None, list[str]] | None:
    """(SONAME, NEEDED) of a 64-bit little-endian ELF file; None if not ELF."""
    if data[:4] != b"\x7fELF":
        return None
    if data[4] != 2 or data[5] != 1:
        raise ValueError("not a 64-bit little-endian ELF file")
    shoff, = struct.unpack_from("<Q", data, 0x28)
    shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
    sections = []
    for i in range(shnum):
        off = shoff + i * shentsize
        sh_type, = struct.unpack_from("<I", data, off + 4)
        sh_offset, sh_size = struct.unpack_from("<QQ", data, off + 0x18)
        sh_link, = struct.unpack_from("<I", data, off + 0x28)
        sections.append((sh_type, sh_offset, sh_size, sh_link))
    dyn = [s for s in sections if s[0] == 6]  # SHT_DYNAMIC
    if len(dyn) != 1:
        raise ValueError("no single dynamic section")
    _, d_off, d_size, link = dyn[0]
    str_off = sections[link][1]

    def cstr(i: int) -> str:
        end = data.index(b"\0", str_off + i)
        return data[str_off + i:end].decode()

    soname, needed = None, []
    for off in range(d_off, d_off + d_size, 16):
        tag, val = struct.unpack_from("<qQ", data, off)
        if tag == 0:
            break
        if tag == 1:
            needed.append(cstr(val))
        elif tag == 14:
            soname = cstr(val)
    return soname, needed


def build(lock: str, out: str, cache: str) -> dict:
    pins = read_lock(lock)
    files: dict[str, tuple[bytes, int]] = {}  # layer path -> (bytes, mode)
    omitted: dict[str, int] = {}
    packages = []
    for name, version, hashes in pins:
        fname, data = wheel_for(name, version, hashes, cache)
        packages.append({"name": name, "version": version, "wheel": fname,
                         "sha256": hashlib.sha256(data).hexdigest()})
        with zipfile.ZipFile(io.BytesIO(data)) as whl:
            for info in whl.infolist():
                p = info.filename
                if p.endswith("/"):
                    continue
                if ".data/" in p.split("/", 1)[0] + "/":
                    raise SystemExit(f"{fname}: wheel .data directories are not supported ({p})")
                why = next((w for rx, w in OMIT if rx.search(p)), None)
                if why:
                    omitted[why] = omitted.get(why, 0) + info.file_size
                    continue
                dest = "python/" + p
                if dest in files:
                    raise SystemExit(f"{p} is in two wheels")
                mode = 0o755 if (info.external_attr >> 16) & 0o111 else 0o644
                files[dest] = (whl.read(info), mode)

    elfs = {path: dyn for path, (data, _) in files.items() if (dyn := elf_dynamic(data)) is not None}
    # A wheel cannot hold symlinks, so a library can come as three identical files (libx.so, libx.so.N,
    # libx.so.N.M.P). The loader opens the SONAME (libx.so.N); the other two copies go.
    for path, (soname, _) in list(elfs.items()):
        twin = os.path.join(os.path.dirname(path), soname).replace(os.sep, "/") if soname else None
        if twin and twin != path and twin in files and files[twin][0] == files[path][0]:
            omitted["duplicate copies of a library under other names than its SONAME"] = (
                omitted.get("duplicate copies of a library under other names than its SONAME", 0) + len(files[path][0]))
            del files[path], elfs[path]

    # Every library a kept library needs is in the layer or a system library.
    present = set()
    for path, (soname, _) in elfs.items():
        present.add(os.path.basename(path))
        if soname:
            present.add(soname)
    missing = sorted({(p, n) for p, (_, needed) in elfs.items() for n in needed
                      if n not in present and n not in SYSTEM_LIBS})
    if missing:
        raise SystemExit("unresolved NEEDED entries:\n" + "\n".join(f"  {p}: {n}" for p, n in missing))

    size = sum(len(d) for d, _ in files.values())
    if size / 2**20 > MAX_MIB:
        raise SystemExit(f"layer is {size / 2**20:.1f} MiB unzipped, over {MAX_MIB} MiB")

    dirs = {p[:i + 1] for p in files for i in range(len(p)) if p[i] == "/"}
    tmp = out + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(dirs | set(files)):
            zi = zipfile.ZipInfo(path, date_time=FIXED_TS)
            zi.create_system = 3
            if path in dirs:
                zi.external_attr = (0o040755 << 16) | 0x10
                z.writestr(zi, b"")
            else:
                data, mode = files[path]
                zi.external_attr = (0o100000 | mode) << 16
                zi.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(zi, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    os.replace(tmp, out)

    content = hashlib.sha256("".join(f"{p}\t{hashlib.sha256(files[p][0]).hexdigest()}\n"
                                     for p in sorted(files)).encode()).hexdigest()
    return {"zip": out, "zip_sha256": hashlib.sha256(open(out, "rb").read()).hexdigest(),
            "content_sha256": content, "files": len(files), "unzipped_mib": round(size / 2**20, 1),
            "omitted_mib": {k: round(v / 2**20, 1) for k, v in sorted(omitted.items())},
            "shared_libraries": len(elfs), "packages": packages}


def pin(specs: list[str], python: str, arch: str) -> None:
    """Print lock lines for name==version, for the wheel this layer's platform installs."""
    cp = "cp" + python.replace(".", "")
    plat = {"arm64": "aarch64", "x86_64": "x86_64"}[arch]
    for spec in specs:
        name, version = spec.split("==")
        files = fetch_json(f"https://pypi.org/pypi/{name}/{version}/json")["urls"]
        ok = []
        for f in files:
            fn = f["filename"]
            if not fn.endswith(".whl"):
                continue
            py, abi, platform = fn[:-4].split("-")[-3:]
            if platform == "any" and abi == "none" and "py3" in py.split("."):
                ok.append(f)
            elif abi == cp and cp in py.split(".") and plat in platform and "manylinux" in platform:
                ok.append(f)
        if len(ok) != 1:
            raise SystemExit(f"{spec}: {len(ok)} matching wheels ({[f['filename'] for f in ok]})")
        print(f"{name}=={version} --hash=sha256:{ok[0]['digests']['sha256']}  # {ok[0]['filename']}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--lock", default=DEFAULT_LOCK)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--wheels", help="wheel cache directory (created if missing; every wheel is re-checked)")
    ap.add_argument("--pin", nargs="+", metavar="NAME==VERSION", help="print lock lines and exit")
    ap.add_argument("--python", default="3.13", help="for --pin (default 3.13)")
    ap.add_argument("--arch", default="arm64", choices=["arm64", "x86_64"], help="for --pin (default arm64)")
    a = ap.parse_args()
    if a.pin:
        pin(a.pin, a.python, a.arch)
        return
    if a.wheels:
        os.makedirs(a.wheels, exist_ok=True)
        report = build(a.lock, a.out, a.wheels)
    else:
        with tempfile.TemporaryDirectory() as cache:
            report = build(a.lock, a.out, cache)
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    sys.exit(main())
