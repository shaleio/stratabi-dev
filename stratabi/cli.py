"""StrataBI SDK command-line entry point.

Installed as the ``stratabi`` console script (see pyproject.toml). Running
``stratabi`` with no arguments starts the local Dash app on a safe default
host/port. ``--version``, ``--help`` and ``--check`` are handled WITHOUT importing
the app package, so they never trigger the app's import-time AWS clients.

    stratabi                 # run on http://127.0.0.1:8050
    stratabi --check         # validate environment/config, then exit
    stratabi validate FILE   # dashboard JSON against the schema (no AWS)
    stratabi preview DIR     # serve a folder of dashboard JSON in local mode (no AWS data plane)
    stratabi --host 0.0.0.0 --port 8060 --debug
    stratabi --version
"""

from __future__ import annotations

import argparse
import os
import sys

# Version is read from the package __init__ without importing the heavy app module.
try:
    from stratabi import __version__ as _VERSION
except Exception:  # pragma: no cover - packaging edge
    _VERSION = "0.0.0"

# The STRATABI_* settings the runtime needs to reach a real data plane. These come
# from `tofu output` after `stratactl dev install` (or a manual `tofu apply`).
_REQUIRED_ENV = [
    "STRATABI_SYSTEM_BUCKET",
    "STRATABI_DASHBOARD_PREFIX",
    "STRATABI_ATHENA_OUTPUT",
    "STRATABI_CATALOG_DATABASE",
]


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="stratabi",
        description="StrataBI SDK — local BI runtime "
        "(source-available under the Shaleio Guild Community License v1.0.2).",
    )
    p.add_argument("--version", action="version", version=f"stratabi {_VERSION}")
    # Bind to loopback by default — this is a local developer tool, not a hosted
    # service. Use --host 0.0.0.0 explicitly (e.g. inside a WorkSpaces desktop).
    p.add_argument("--host", default="127.0.0.1",
                   help="Interface to bind (default: 127.0.0.1, loopback only).")
    p.add_argument("--port", type=int, default=8050, help="Port (default: 8050).")
    p.add_argument("--debug", action="store_true",
                   help="Enable Dash debug mode (off by default).")
    p.add_argument("--check", action="store_true",
                   help="Validate environment/config and dependencies, then exit.")
    p.add_argument("--online", action="store_true",
                   help="With --check: also make live AWS calls (sts:GetCallerIdentity, "
                        "s3:HeadBucket on the system bucket).")

    sub = p.add_subparsers(dest="command")  # optional; no command = run the app

    demo = sub.add_parser("demo", help="ForgeWorks synthetic demonstration.")
    dsub = demo.add_subparsers(dest="demo_action", required=True)
    dq = dsub.add_parser("quick", help="Open the ForgeWorks Quick Demo (embedded, no AWS).")
    dq.add_argument("--host", default="127.0.0.1")
    dq.add_argument("--port", type=int, default=8050)
    dq.add_argument("--debug", action="store_true")
    dq.add_argument("--no-launch", action="store_true",
                    help="Generate the demo but don't start the server.")
    dsub.add_parser("generate", help="Generate the Quick Demo assets (no launch).")
    dsub.add_parser("status", help="Show demo status.")
    drl = dsub.add_parser("remove-local", help="Remove local Quick Demo assets.")
    drl.add_argument("--yes", action="store_true")

    # AWS demo (isolated namespace in your data plane). Also available via
    # `stratactl dev demo …`. Kept as a nested group to preserve the local/AWS split.
    daws = dsub.add_parser("aws", help="AWS-backed ForgeWorks demo (Athena).")
    asub = daws.add_subparsers(dest="aws_action", required=True)
    for act in ("install", "remove", "status"):
        ap = asub.add_parser(act)
        ap.add_argument("--profile", default=None)
        ap.add_argument("--region", default=None)
        ap.add_argument("--yes", action="store_true")

    # Dashboards funnel — validate + push JSON into analyst/dashboards/ in your bucket
    # (AWS-native; the app loads dashboards from S3 in STRATABI_MODE=aws).
    dash = sub.add_parser("dashboards",
                          help="Manage dashboards in your system bucket (analyst/dashboards/).")
    dashsub = dash.add_subparsers(dest="dash_action", required=True)
    dpush = dashsub.add_parser("push", help="Validate + upload dashboard JSON to S3.")
    dpush.add_argument("paths", nargs="+",
                       help="Dashboard .json file(s), or a directory of them.")
    dpush.add_argument("--name", default=None,
                       help="Override the stored name (single file only). e.g. --name default")
    dashsub.add_parser("ls", help="List dashboards in the system bucket.")
    drm = dashsub.add_parser("rm", help="Remove a dashboard by name.")
    drm.add_argument("name", help="Dashboard name (with or without .json).")

    val = sub.add_parser("validate", help="Check dashboard JSON against the packaged JSON Schema and list "
                                          "every error (no AWS needed).")
    val.add_argument("paths", nargs="+", help="Dashboard .json file(s), or a directory of them.")

    prev = sub.add_parser("preview", help="Serve the dashboard JSON in a local folder, with no AWS data "
                                          "plane (edit a file, reload the page).")
    prev.add_argument("path", help="A folder of dashboard .json files, or one file (its folder is served).")
    prev.add_argument("--host", default="127.0.0.1")
    prev.add_argument("--port", type=int, default=8050)
    prev.add_argument("--debug", action="store_true")
    prev.add_argument("--no-launch", action="store_true",
                      help="Check the folder and print the dashboard URLs, but don't start the server.")

    lint = sub.add_parser("lint", help="Design review of dashboard JSON: a score and the fix for each "
                                       "finding. Given an html_app module folder, also checks the app, its params, "
                                       "operations, network use, licences and versions; given any module folder with "
                                       "block packages, checks that no block or app frame can send data out (no AWS "
                                       "needed).")
    lint.add_argument("paths", nargs="+", help="Dashboard .json file(s), or a directory of them; or a module "
                                               "folder (module.json with an app package) to lint the html_app.")
    lint.add_argument("--all", action="store_true", help="Also show polish (info) findings and notes.")
    lint.add_argument("--strict", action="store_true", help="Exit 1 on warnings as well as errors.")

    design = sub.add_parser("design", help="Print the design guide, the compact dashboard contract, the module "
                                           "guide, the table guide (AG Grid), or a reference dashboard (for you "
                                           "or your coding agent).")
    design.add_argument("what", choices=["guide", "digest", "contract", "module", "table", "examples"])
    design.add_argument("name", nargs="?", help="With 'examples': the example to print.")
    return p


def _demo(args) -> int:
    from stratabi import demo
    action = args.demo_action
    if action == "generate":
        meta = __import__("stratabi.demo.quick", fromlist=["x"]).generate_demo(force=True)
        print(f"generated ForgeWorks Quick Demo → {meta['dashboard_path']}")
        print(f"rows: {meta['rows']}")
        return 0
    if action == "status":
        import json
        from stratabi.demo import quick
        print(json.dumps(quick.status(), indent=2))
        return 0
    if action == "remove-local":
        from stratabi.demo import quick
        if not getattr(args, "yes", False):
            if (input(f"Remove local demo cache at {demo.cache_dir()}? [y/N] ")
                    .strip().lower() not in ("y", "yes")):
                print("aborted."); return 0
        removed = quick.remove_local()
        print(f"removed {len(removed)} files.")
        return 0
    if action == "quick":
        from stratabi.demo import quick
        meta = quick.generate_demo()
        print(f"ForgeWorks Quick Demo — {demo.SYNTHETIC_NOTICE}")
        print(f"  dashboard: {meta['dashboard_path']}")
        if getattr(args, "no_launch", False):
            return 0
        import os
        os.environ.update(quick.launch_env())
        try:
            from stratabi.app import app
        except Exception as exc:  # noqa: BLE001
            print(f"generated the demo, but the app could not start: {exc}")
            print("Run `stratabi --check` to diagnose, then `stratabi`.")
            return 1
        url = f"http://{args.host}:{args.port}"
        print(f"  serving on {url}  (Ctrl-C to stop)")
        app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
        return 0
    if action == "aws":
        return _demo_aws(args)
    return 2


def _demo_aws(args) -> int:
    import boto3
    from stratabi.demo import athena, cleanup
    session = boto3.Session(profile_name=getattr(args, "profile", None),
                            region_name=getattr(args, "region", None))
    act = args.aws_action
    try:
        if act == "install":
            athena.install(session, profile=args.profile, confirm=not args.yes)
        elif act == "remove":
            cleanup.remove_aws(session, profile=args.profile, confirm=not args.yes)
        elif act == "status":
            import json
            cfg = athena.discover(session, profile=args.profile)
            print(json.dumps(athena.plan(cfg), indent=2))
    except athena.DemoError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _load_env() -> str | None:
    """Load a local .env from the CURRENT working directory if present.

    Returns the path of the .env that was loaded, or None.

    Note: bare ``load_dotenv()`` resolves the file by walking up from the *calling
    module's* directory — which, for a pipx/pip install, is site-packages, not the
    user's project folder. We force the search to start at the cwd so the documented
    "write .env, then run stratabi here" flow actually works when installed.
    """
    path = None
    try:
        from dotenv import load_dotenv, find_dotenv
    except Exception as exc:  # python-dotenv not installed
        print(f"note: python-dotenv unavailable, not loading .env ({exc})", file=sys.stderr)
    else:
        path = find_dotenv(usecwd=True)
        if path:
            load_dotenv(path)
    _normalize_region()
    return path


def _normalize_region() -> None:
    """Mirror AWS_REGION -> AWS_DEFAULT_REGION when only the former is set. botocore
    versions differ on which they read for implicit region resolution, so a .env (or
    shell) that sets only AWS_REGION could pass `--check` yet leave boto3 clients created
    at import with no region. Runs before the app is imported. See N12."""
    if os.getenv("AWS_REGION") and not os.getenv("AWS_DEFAULT_REGION"):
        os.environ["AWS_DEFAULT_REGION"] = os.environ["AWS_REGION"]


_DOCS_URL = "https://shaleio.com/docs/stratabi-sdk"


def _tag(flag: bool) -> str:
    # Fixed-width status tags so the text after them lines up: both are 6 chars.
    return "[ok]  " if flag else "[FAIL]"


def _check(online: bool = False) -> int:
    """Lightweight preflight: dependencies, AWS credential/region presence, and the
    required STRATABI_* settings. No network calls unless --online; reports actionably."""
    env_path = _load_env()
    ok = True

    print(f"stratabi {_VERSION}")
    print(f"  {'[ok]  ' if env_path else '[--]  '} .env: "
          f"{env_path if env_path else f'none found in {os.getcwd()}'}")

    # 1) Core runtime imports (surfaces a broken/thin install clearly).
    try:
        import dash  # noqa: F401
        import plotly  # noqa: F401
        import pandas  # noqa: F401
        print(f"  {_tag(True)} runtime dependencies import (dash, plotly, pandas)")
    except Exception as exc:
        ok = False
        print(f"  {_tag(False)} runtime dependency import failed: {exc}")
        print("         fix: pipx install stratabi   (or `pip install -e .` in a checkout)")

    # 2) AWS credentials + region (via the standard provider chain). Each hint prints
    #    directly under its own line.
    region = None
    try:
        import botocore.session
        sess = botocore.session.get_session()
        region = sess.get_config_variable("region") or os.getenv("AWS_REGION") \
            or os.getenv("AWS_DEFAULT_REGION")
        # Region is not hard-required: the runtime defaults to us-east-1. Report it as a
        # note, not a failure, but say it's a fallback.
        if region:
            print(f"  {_tag(True)} AWS region: {region}")
        else:
            print("  [--]   AWS region: (unset) — the app will default to us-east-1")
            print("         set AWS_REGION (or AWS_PROFILE) to choose a region explicitly")

        creds = sess.get_credentials()
        if creds:
            print(f"  {_tag(True)} AWS credentials: found via provider chain")
        else:
            ok = False
            print(f"  {_tag(False)} AWS credentials: NOT found")
            print("         fix: configure an AWS profile or SSO, or export "
                  "AWS_ACCESS_KEY_ID/… (temporary STS creds work)")
    except Exception as exc:
        ok = False
        print(f"  {_tag(False)} could not evaluate AWS configuration: {exc}")

    # 3) Required data-plane settings.
    missing = [k for k in _REQUIRED_ENV if not os.getenv(k)]
    if missing:
        ok = False
        print(f"  {_tag(False)} missing STRATABI_* settings: {', '.join(missing)}")
        print("         fix: run `stratactl dev install` (or `tofu apply` in infra/), then")
        print(f"              append the outputs to your .env. Variable reference: {_DOCS_URL}")
    else:
        print(f"  {_tag(True)} required STRATABI_* settings present")

    # 4) Optional live AWS checks.
    if online:
        ok = _check_online(region) and ok

    print(("PASS 🐒🔨" if ok
           else f"FAIL — resolve the items above before running. Docs: {_DOCS_URL}"))
    return 0 if ok else 1


def _check_online(region: str | None) -> bool:
    """Live AWS reachability checks (only run under `--check --online`): confirm the
    credentials actually work and the system bucket is reachable."""
    try:
        import boto3
    except Exception as exc:
        print(f"  {_tag(False)} --online: boto3 unavailable: {exc}")
        return False

    ok = True
    kwargs = {"region_name": region} if region else {}

    try:
        ident = boto3.client("sts", **kwargs).get_caller_identity()
        print(f"  {_tag(True)} sts:GetCallerIdentity -> account {ident.get('Account')}")
    except Exception as exc:
        ok = False
        print(f"  {_tag(False)} sts:GetCallerIdentity failed: {exc}")

    bucket = os.getenv("STRATABI_SYSTEM_BUCKET")
    if bucket:
        try:
            boto3.client("s3", **kwargs).head_bucket(Bucket=bucket)
            print(f"  {_tag(True)} s3:HeadBucket {bucket}")
        except Exception as exc:
            ok = False
            print(f"  {_tag(False)} s3:HeadBucket {bucket} failed: {exc}")
    return ok


def _dashboards(args) -> int:
    from stratabi import dashboards_admin as da
    action = args.dash_action
    if action == "push":
        return da.push(args.paths, name=getattr(args, "name", None))
    if action == "ls":
        return da.ls()
    if action == "rm":
        return da.rm(args.name)
    return 1


def _lint(args) -> int:
    """StrataBI's design lint, the review its own tools apply to dashboards: what makes a dashboard
    look unfinished (rows that do not fill the grid, KPI numbers in tables, unformatted columns,
    controls spread across a row...) and the fix for each. Pure JSON in, no app import. A folder that
    is an html_app module gets the html_app lint (core/html_app_lint.py) as well as the design lint of
    its dashboards; a module folder's other block packages get the frame rules (frame-policy,
    frame-navigation)."""
    import json
    from pathlib import Path

    from stratabi.core import design_lint

    from stratabi.core import html_app_lint

    files: list[Path] = []
    errors = warnings = app_errors = app_warnings = 0
    modules = [Path(t) for t in args.paths if Path(t).is_dir() and html_app_lint.is_html_app_module(Path(t))]
    for module_dir in modules:
        found = html_app_lint.sort_findings(html_app_lint.lint(module_dir) or [])
        shown = [f for f in found if args.all or f["severity"] != "info"]
        print(f"html_app lint  {module_dir}")
        for f in shown:
            where = f.where() or "module"
            print(f"  {where}  {f['severity']}  {f['rule']}  {f['message']}")
        e = sum(1 for f in found if f["severity"] == "error")
        w = sum(1 for f in found if f["severity"] == "warning")
        n = len(found) - e - w
        print(f"html_app lint: {e} error(s), {w} warning(s), {n} note(s)" + ("" if args.all or not n else " (--all shows them)"))
        app_errors += e
        app_warnings += w
    # A module's block packages (custom blocks, and apps beside the html_app's own): the frame rules only.
    for target in args.paths:
        found = html_app_lint.lint_blocks(Path(target)) if Path(target).is_dir() else None
        if found is None:
            continue
        found = html_app_lint.sort_findings(found)
        print(f"block lint  {target}")
        for f in found:
            print(f"  {f.where() or 'module'}  {f['severity']}  {f['rule']}  {f['message']}")
        e = sum(1 for f in found if f["severity"] == "error")
        w = sum(1 for f in found if f["severity"] == "warning")
        print(f"block lint: {e} error(s), {w} warning(s)")
        app_errors += e
        app_warnings += w
    for target in args.paths:
        path = Path(target)
        if path in modules:      # its dashboards too, but not vendored or build folders
            files += sorted(f for f in path.rglob("*.json")
                            if not set(f.relative_to(path).parts[:-1]) & html_app_lint.SKIP_DIRS)
            continue
        files += sorted(path.rglob("*.json")) if path.is_dir() else [path]
    linted = 0
    for path in files:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"  error  {path}: {exc}")
            errors += 1
            continue
        if not (isinstance(doc, dict) and isinstance(doc.get("layout"), list)):
            continue
        linted += 1
        result = design_lint.lint(doc)
        shown = [f for f in result["findings"] if args.all or f["severity"] != "info"]
        print(f"{result['score']:>3}/100  {path}")
        for line in design_lint.summary({**result, "findings": shown}, limit=40).splitlines()[1:]:
            print("         " + line)
        errors += sum(1 for f in result["findings"] if f["severity"] == "error")
        warnings += sum(1 for f in result["findings"] if f["severity"] == "warning")
    if linted or not modules:
        print(f"design lint {design_lint.LINT_VERSION}: {errors} error(s), {warnings} warning(s)")
    errors, warnings = errors + app_errors, warnings + app_warnings
    return 1 if errors or (args.strict and warnings) else 0


def _load_schema(kind: str = "dashboard") -> dict:
    import json
    from importlib.resources import files

    return json.loads(files("stratabi.data.schemas").joinpath(f"{kind}.schema.json")
                      .read_text(encoding="utf-8"))


def _doc_kind(doc, path=None) -> str | None:
    """"dashboard" (has a layout), "module" (a module manifest: module.json, or a module_id and a
    module_type), or None for other JSON (an installer bundle manifest, a block.json, ...)."""
    if not isinstance(doc, dict):
        return None
    if "layout" in doc and "module_id" not in doc:
        return "dashboard"
    if (path is not None and path.name == "module.json") or ("module_id" in doc and "module_type" in doc):
        return "module"
    if "layout" in doc:
        return "dashboard"
    return None


def _schema_errors(doc, kind: str = "dashboard") -> list[str]:
    """Every JSON Schema error in a dashboard (or module manifest), as "path: message" lines."""
    import jsonschema

    validator = jsonschema.Draft202012Validator(_load_schema(kind))
    found = [pm for e in validator.iter_errors(doc) for pm in _explain_error(e)]
    found.sort(key=lambda pm: [str(p) for p in pm[0]])
    return [f"{'/'.join(str(p) for p in path) or '(root)'}: {msg}" for path, msg in found]


def _explain_error(e) -> list[tuple[list, str]]:
    """A oneOf/anyOf error ("... is not valid under any of the given schemas") says little. Blocks
    and execs are told apart by their "type": report the errors of the branch whose type matches, or,
    when no branch's type matches, the types that are allowed."""
    path = list(e.absolute_path)
    if e.validator not in ("oneOf", "anyOf") or not e.context:
        return [(path, e.message)]

    def type_miss(sub):
        return sub.validator in ("const", "enum") and list(sub.relative_path) == ["type"]

    branches: dict = {}
    for sub in e.context:
        branches.setdefault(sub.relative_schema_path[0], []).append(sub)
    matching = [subs for subs in branches.values() if not any(type_miss(s) for s in subs)]
    if len(matching) == 1:
        return [pm for sub in matching[0] for pm in _explain_error(sub)]
    if not matching and isinstance(e.instance, dict) and "type" in e.instance:
        allowed: list = []
        for subs in branches.values():
            for s in subs:
                if type_miss(s):
                    vals = [s.validator_value] if s.validator == "const" else list(s.validator_value)
                    allowed += [v for v in vals if v not in allowed]
        if allowed:
            return [(path + ["type"], f"{e.instance['type']!r} is not one of: "
                                      f"{', '.join(map(str, allowed))}")]
    if not matching or len(matching) == len(branches):
        from jsonschema.exceptions import best_match
        return [(path, f"{e.message} (closest: {best_match(e.context).message})")]
    return [(path, e.message)]


def _schema_version(kind: str = "dashboard") -> str:
    return str(_load_schema(kind).get("x-schema-version", "?"))


def _validate(args) -> int:
    """Validate dashboard JSON (and module manifests) against the packaged schemas, offline. Files
    named on the command line are always checked (as a dashboard unless they are a module manifest);
    in a directory, JSON that is neither is skipped."""
    import json
    from pathlib import Path

    valid = invalid = 0
    kinds: set = set()
    for target in args.paths:
        path = Path(target)
        if path.is_dir():
            files_, explicit = sorted(path.rglob("*.json")), False
        elif path.is_file():
            files_, explicit = [path], True
        else:
            print(f"error    {path}: no such file or directory")
            invalid += 1
            continue
        for f in files_:
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(f"error    {f}: not valid JSON ({exc})")
                invalid += 1
                continue
            kind = _doc_kind(doc, f)
            if kind is None:
                if not explicit:
                    print(f"skip     {f}: not a dashboard (no \"layout\") or module manifest")
                    continue
                kind = "dashboard"
            kinds.add(kind)
            note = "  (module manifest)" if kind == "module" else ""
            errors = _schema_errors(doc, kind)
            if not errors:
                print(f"ok       {f}{note}")
                valid += 1
                continue
            invalid += 1
            print(f"invalid  {f}{note}")
            for line in errors[:50]:
                print(f"         {line}")
            if len(errors) > 50:
                print(f"         ... and {len(errors) - 50} more")
    schemas = f"dashboard schema {_schema_version()}"
    if "module" in kinds:
        schemas += f", module schema {_schema_version('module')}"
    print(f"{schemas}: {valid} valid, {invalid} invalid")
    return 1 if invalid else 0


def _preview(args) -> int:
    """Serve the dashboards in one local folder in local mode — the mode `demo quick` uses: the
    Dashboard page reads the folder on each load, so an edited file shows on reload. Tiles without an
    `exec` render with no AWS at all; tiles with one run against whatever AWS credentials (or
    AWS_ENDPOINT_URL mock) the environment provides."""
    import json
    from pathlib import Path

    target = Path(args.path).expanduser().resolve()
    if target.is_file():
        folder = target.parent
    elif target.is_dir():
        folder = target
    else:
        print(f"error: no such file or directory: {args.path}", file=sys.stderr)
        return 1
    files_ = sorted(folder.glob("*.json"))
    if not files_:
        print(f"error: no .json files in {folder}", file=sys.stderr)
        return 1

    url = f"http://{args.host}:{args.port}"
    print(f"StrataBI SDK {_VERSION} — preview (local mode, no AWS data plane)")
    print(f"  folder: {folder}")
    unreadable = 0
    for f in files_:
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # The Dashboard page loads every .json in the folder; one that does not parse breaks it.
            print(f"  error    {f.name}: not valid JSON ({exc})")
            unreadable += 1
            continue
        errors = _schema_errors(doc)
        if errors:
            print(f"  invalid  {url}/dashboard/{f.stem}  ({len(errors)} schema error(s): "
                  f"stratabi validate {f.name})")
        else:
            print(f"  ok       {url}/dashboard/{f.stem}")
    if unreadable:
        print("fix or move the files above: every .json in the folder is loaded as a dashboard.",
              file=sys.stderr)
        return 1
    if args.no_launch:
        return 0

    _load_env()
    os.environ["STRATABI_MODE"] = "local"
    os.environ["STRATABI_LOCAL_DASHBOARD_DIR"] = str(folder)
    # boto3 clients are built at import; a region lets that succeed with no AWS configuration.
    os.environ.setdefault("AWS_REGION", "us-east-1")
    os.environ.setdefault("AWS_DEFAULT_REGION", os.environ["AWS_REGION"])
    try:
        from stratabi.app import app
    except Exception as exc:  # noqa: BLE001
        print(f"error: could not start StrataBI SDK ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    print(f"  serving on {url}  (Ctrl-C to stop)", flush=True)
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
    return 0


def _design(args) -> int:
    from importlib.resources import files

    docs = files("stratabi.data.docs")
    if args.what == "examples":
        gallery = docs.joinpath("gallery")
        names = sorted(p.name[:-5] for p in gallery.iterdir() if p.name.endswith(".json"))
        if not args.name:
            print("\n".join(names))
            return 0
        if args.name not in names:
            print(f"error: no example '{args.name}' (have: {', '.join(names)})", file=sys.stderr)
            return 1
        print(gallery.joinpath(args.name + ".json").read_text(encoding="utf-8"))
        return 0
    name = {"guide": "design_guide.txt", "digest": "dashboard_digest.txt", "contract": "llm_contract.txt",
            "module": "module_guide.txt", "table": "table_guide.txt"}[args.what]
    print(docs.joinpath(name).read_text(encoding="utf-8"))
    return 0


def main(argv: list[str] | None = None) -> int:
    # Output carries typographic characters (→, —) and the 🐒🔨 sign-off, which a Windows code page
    # cannot encode: printing them to a pipe (a coding agent, CI, `| more`) raised UnicodeEncodeError
    # after the command had done its work. UTF-8 when piped, replacement characters on a console.
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = _build_parser().parse_args(argv)

    if getattr(args, "command", None) == "lint":
        return _lint(args)
    if getattr(args, "command", None) == "design":
        return _design(args)
    if getattr(args, "command", None) == "validate":
        return _validate(args)
    if getattr(args, "command", None) == "preview":
        return _preview(args)

    if getattr(args, "command", None) == "dashboards":
        _load_env()
        from stratabi.dashboards_admin import DashboardError
        try:
            rc = _dashboards(args)
        except DashboardError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if rc == 0 and args.dash_action in ("push", "rm"):
            print("done 🐒🔨")
        return rc

    if getattr(args, "command", None) == "demo":
        _load_env()
        rc = _demo(args)
        # Brand sign-off on completed demo ops. Skip `quick` (it launches the server
        # and only returns on Ctrl-C, where a trailing "done" would read oddly).
        if rc == 0 and getattr(args, "demo_action", None) != "quick":
            print("done 🐒🔨")   # Shaleio / MonkeyHammer
        return rc

    if args.check:
        return _check(online=getattr(args, "online", False))

    _load_env()
    # Import the app only on the run path — this is where the app's import-time AWS
    # clients are created. Turn a missing region/credentials into an actionable
    # message instead of a raw stack trace.
    try:
        from stratabi.app import app
    except Exception as exc:  # noqa: BLE001
        name = type(exc).__name__
        print(f"error: could not start StrataBI SDK ({name}): {exc}", file=sys.stderr)
        print("hint: run `stratabi --check` to see what's missing "
              "(usually AWS_REGION / credentials / STRATABI_* settings).",
              file=sys.stderr)
        return 1

    url = f"http://{args.host}:{args.port}"
    print(f"StrataBI SDK {_VERSION}")
    print(f"  serving on {url}  (Ctrl-C to stop)")
    if args.host == "0.0.0.0":
        print("  note: bound to 0.0.0.0 — reachable from your network. This is a "
              "developer tool with no built-in auth; do not expose it publicly.")
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
