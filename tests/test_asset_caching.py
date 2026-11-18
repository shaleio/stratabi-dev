"""Unfingerprinted Dash chunks (async-*.js) must revalidate; fingerprinted bundles may cache."""
import pathlib
import re

SRC = (pathlib.Path(__file__).resolve().parents[1] / "stratabi" / "app.py").read_text(encoding="utf-8")


def test_fingerprint_regex():
    pat = re.search(r'_FINGERPRINTED = _re\.compile\(r"(.+?)"\)', SRC).group(1)
    R = re.compile(pat)
    fp = ["/_dash-component-suites/dash/dcc/dash_core_components.v4_5_3m1794806128.js",
          "/_dash-component-suites/dash_bootstrap_components/_components/dash_bootstrap_components.v2_0_4m1794806128.min.js",
          "/_dash-component-suites/dash/deps/react-dom@18.v4_5_0m1794806128.3.1.min.js"]
    plain = ["/_dash-component-suites/dash/dcc/async-dropdown.js",
             "/_dash-component-suites/dash_ag_grid/async-community.js"]
    assert all(R.search(p) for p in fp)
    assert not any(R.search(p) for p in plain)
    assert 'resp.headers["Cache-Control"] = "no-cache"' in SRC


if __name__ == "__main__":
    test_fingerprint_regex()
    print("ok")
