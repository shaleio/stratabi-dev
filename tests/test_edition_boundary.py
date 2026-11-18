"""The Developer Edition is a dashboard + app playground. Enterprise surfaces stay out:
no favorites/pins, no git-registered dashboards (dashboards-as-code), no RBAC, no sign-in, no
workspace home, no direct AI integration (developers bring their own agent; the contract + schema
ship for that), and a data plane without the Enterprise hosting or registry resources."""
import pathlib
import re

PKG = pathlib.Path(__file__).resolve().parents[1] / "stratabi"
ENTERPRISE_MODULES = ("core.auth", "core.auth_tokens", "core.rbac", "core.runtime_settings", "core.apps_catalog",
                      "core.workspace", "core.templates", "core.drafts", "core.demo_apps", "core.dev_preview",
                      "pages.admin")
# UI surfaces (pages, navbar, app shell) must not expose these.
UI_SYMBOLS = ("put_dashboard_favorite", "is_dashboard_favorite", "is_dashboard_pinned",
              "is_dashboard_git_registered", "dashboard-favorite-button", "dashboard-git-button", "rbac.")


def _sources():
    for p in PKG.rglob("*.py"):
        if "__pycache__" not in p.parts:
            yield p, p.read_text(encoding="utf-8")


def test_no_enterprise_modules_shipped_or_imported():
    for mod in ENTERPRISE_MODULES:
        assert not (PKG / (mod.replace(".", "/") + ".py")).exists(), mod
    for p, src in _sources():
        for mod in ENTERPRISE_MODULES:
            assert not re.search(rf"stratabi\.{re.escape(mod)}\b|from stratabi\.core import {mod.split('.')[-1]}\b", src), (p, mod)


# Enterprise-only data surfaces: nothing in the package may read or write them.
DATA_SYMBOLS = ("STRATABI_DASHBOARD_RECENTS", "STRATABI_DASHBOARD_FAVORITES", "STRATABI_DASHBOARD_PINNED",
                "record_dashboard_recent", "STRATABI_DASHBOARD_TEMPLATES",
                # sign-in verification and the public-demo lock are Enterprise deployment features
                "STRATABI_AUTH_", "STRATABI_PUBLIC_DEMO", "X-Amzn-Oidc",
                # git-registered dashboards (dashboards-as-code) are Enterprise
                "STRATABI_DASHBOARD_GIT_REGISTRY", "git_registered")


def test_no_enterprise_data_surfaces():
    for p, src in _sources():
        for sym in DATA_SYMBOLS:
            assert sym not in src, (p.relative_to(PKG), sym)


def test_no_enterprise_ui_or_ai_calls():
    for p, src in _sources():
        rel = p.relative_to(PKG)
        assert "bedrock" not in src.lower(), (rel, "no direct AI integration — bring your own agent")
        if rel.parts[0] in ("pages", "components") or rel.name == "app.py":
            for sym in UI_SYMBOLS:
                assert sym not in src, (rel, sym)


INFRA = PKG.parent / "infra"
# Resources the data plane must not create: Enterprise registries/overlays and the hosting stack
# (the app runs on the developer's machine). A `removed` block that forgets an old table is fine.
ENTERPRISE_RESOURCES = re.compile(
    r'resource\s+"(aws_ecs_[a-z_]+|aws_lb[a-z_]*|aws_alb[a-z_]*|aws_cognito_[a-z_]+|aws_ecr_repository)"'
    r'|resource\s+"aws_dynamodb_table"\s+"[a-z_]*(git_registry|favorites|pinned|recents|templates)[a-z_]*"')


def test_data_plane_has_no_enterprise_resources():
    for tf in sorted(INFRA.glob("*.tf")):
        for n, line in enumerate(tf.read_text(encoding="utf-8").splitlines(), 1):
            assert not ENTERPRISE_RESOURCES.search(line), f"{tf.name}:{n}: {line.strip()}"


if __name__ == "__main__":
    test_no_enterprise_modules_shipped_or_imported()
    test_no_enterprise_data_surfaces()
    test_no_enterprise_ui_or_ai_calls()
    test_data_plane_has_no_enterprise_resources()
    print("ok")
