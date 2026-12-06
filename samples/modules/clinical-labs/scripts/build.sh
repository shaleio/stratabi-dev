#!/usr/bin/env bash
# Assemble tofu/pkg/labs: the three functions' shared package. The functions need pandas and pyarrow (the
# deployment's awswrangler layer provides them); the parser and generator are pure Python. The raw feed is
# generated here (seeded, same bytes every run) so a warm function loads a file instead of generating it.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
rm -rf tofu/pkg
mkdir -p tofu/pkg/labs
"$PY" scripts/make_feed.py tofu/pkg/labs/feed.csv.gz
cp src/labs/handler.py src/labs/cohort.py src/labs/harmonise.py src/labs/labdefs.py src/labs/synth.py tofu/pkg/labs/
find tofu/pkg -name __pycache__ -type d -prune -exec rm -rf {} +
echo "tofu/pkg/labs assembled"
