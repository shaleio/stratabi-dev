"""Only app.py may own a dcc.Location. A second Location with refresh=True inside a page
reloads its own stale href whenever a dcc.Link navigates, bouncing every click back."""
import pathlib
import re

PKG = pathlib.Path(__file__).resolve().parents[1] / "stratabi"


def test_pages_have_no_dcc_location():
    bad = []
    for p in (PKG / "pages").rglob("*.py"):
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"dcc\.Location\(", line) and not line.strip().startswith("#"):
                bad.append(f"{p.name}:{n}")
    assert not bad, bad


if __name__ == "__main__":
    test_pages_have_no_dcc_location()
    print("ok")
