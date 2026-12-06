"""Write the synthetic raw lab feed (every row as an interface delivers it) to a gzipped CSV.

  python scripts/make_feed.py [OUT]     default src/labs/feed.csv.gz

The generator is seeded: the same bytes every run. scripts/build.sh calls this for the Lambda package, so a
warm function loads a file instead of generating 78,000 rows; the file is a build product and is git-ignored.
"""
import csv
import gzip
import io
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "src" / "labs"))
import harmonise  # noqa: E402
import synth  # noqa: E402


def main(out: Path) -> int:
    rows, _truth = synth.gen_all()
    with gzip.GzipFile(out, "wb", mtime=0) as gz:
        with io.TextIOWrapper(gz, encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(harmonise.RAW_FIELDS))
            w.writeheader()
            w.writerows(rows)
    print(f"{out}: {len(rows):,} rows, {out.stat().st_size / 1e6:.2f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "src" / "labs" / "feed.csv.gz"))
