"""The data-plane bundle `stratactl dev install` deploys (build_module_bundle.py): complete, versioned, and described by
the release manifest stratactl reads."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def builder(tmp_path):
    """The script, run on a copy of what it bundles, with a stand-in for the Lambda layer (it is not in git)."""
    spec = importlib.util.spec_from_file_location("build_module_bundle", REPO / "build_module_bundle.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    root = tmp_path / "repo"
    for src, _ in mod.INCLUDE_FILES:
        (root / src).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / src, root / src)
    for src, _ in mod.INCLUDE_TREES:
        shutil.copytree(REPO / src, root / src, ignore=shutil.ignore_patterns("*.zip", ".terraform*", "*.tfstate*", "__pycache__"))
    (root / mod.LAYER).write_bytes(b"layer")
    mod.ROOT = root
    return mod


def build(mod, tmp_path, version="9.9.9"):
    out = tmp_path / "dist"
    assert mod.build(out, version) == 0
    return out, zipfile.ZipFile(out / f"stratabi_dev-{version}-module.zip")


def test_every_file_the_infrastructure_names_is_in_the_bundle(builder, tmp_path):
    _, bundle = build(builder, tmp_path)
    names = set(bundle.namelist())
    wanted = set()
    for tf in (REPO / "infra").glob("*.tf"):
        for line in tf.read_text(encoding="utf-8").splitlines():
            if not line.lstrip().startswith(("#", "output_path")):
                wanted |= set(re.findall(r'"\$\{path\.module\}/([^"$]+)"', line))
    assert builder.LAYER.removeprefix("infra/") in wanted     # the infrastructure and the script name the same zip
    for path in wanted:
        full = str(Path("/tofu", path).resolve().relative_to(Path("/").resolve())).replace("\\", "/")
        assert full in names or any(n.startswith(full + "/") for n in names), path


def test_the_release_manifest_names_the_zip_and_its_checksum(builder, tmp_path):
    out, bundle = build(builder, tmp_path)
    manifest = json.loads((out / "stratabi_dev-release.json").read_text(encoding="utf-8"))
    zip_path = out / manifest["artifact"]
    assert (manifest["module_id"], manifest["version"]) == ("stratabi_dev", "9.9.9")
    assert manifest["sha256"] == hashlib.sha256(zip_path.read_bytes()).hexdigest()
    assert manifest["files"] == bundle.namelist()
    assert json.loads(bundle.read("stratabi-module.json"))["version"] == "9.9.9"


def test_the_same_files_give_the_same_zip(builder, tmp_path):
    first = (build(builder, tmp_path / "a")[0] / "stratabi_dev-9.9.9-module.zip").read_bytes()
    assert first == (build(builder, tmp_path / "b")[0] / "stratabi_dev-9.9.9-module.zip").read_bytes()


def test_nothing_local_gets_in(builder, tmp_path):
    local = ("terraform.tfvars", "prod.auto.tfvars", "x.auto.tfvars.json", "terraform.tfstate", "terraform.tfstate.backup", ".terraform/x",
             "build/status_writer.zip", "plan.bin", "my.tfplan", "zz_override.tf", "lambda/awswrangler-layer-old.zip")
    for name in local:
        path = builder.ROOT / "infra" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("local")
    _, bundle = build(builder, tmp_path)
    assert not [n for n in bundle.namelist() if n.removeprefix("tofu/") in local]
    assert [n for n in bundle.namelist() if n.endswith(".zip")] == ["tofu/lambda/pandas-layer-py3.13-arm64.zip"]


def test_the_release_workflow_accepts_it(builder, tmp_path):
    """The workflow refuses a bundle by its own pattern, after the build: the two must agree."""
    workflow = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    pattern = re.search(r're\.search\(r"([^"]+)", n\)', workflow).group(1)
    assert "tfvars" in pattern
    _, bundle = build(builder, tmp_path)
    assert not [n for n in bundle.namelist() if re.search(pattern, n)]


def test_a_checkout_gives_only_what_git_tracks(builder, tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=builder.ROOT, check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A", "--", ".", ":!infra/lambda/*.zip")
    git("commit", "-qm", "x")
    (builder.ROOT / "infra" / "scratch.tf").write_text("# mine")
    _, bundle = build(builder, tmp_path)
    assert "tofu/scratch.tf" not in bundle.namelist() and "tofu/main.tf" in bundle.namelist()
    assert "tofu/lambda/pandas-layer-py3.13-arm64.zip" in bundle.namelist()


def test_no_bundle_without_the_layer(builder, tmp_path):
    (builder.ROOT / builder.LAYER).unlink()
    with pytest.raises(SystemExit, match="build_layer.py"):
        builder.build(tmp_path / "dist", "9.9.9")


def test_the_policy_people_attach_keeps_its_description():
    """AWS cannot change a managed policy's description: another text replaces the policy, and the delete is refused while
    it is attached to somebody's IAM user, as infra/README.md tells them to."""
    main = (Path(__file__).resolve().parents[1] / "infra" / "main.tf").read_text(encoding="utf-8")
    policy = main[main.index('name        = "${var.name_prefix}-local-runtime"'):][:600]
    assert ('description = "Runtime permissions for a locally-run StrataBI Developer Edition instance. Attach to your IAM '
            'user, or assume the companion role."') in policy
