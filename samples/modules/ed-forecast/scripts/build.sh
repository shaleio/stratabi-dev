#!/usr/bin/env bash
# Assemble tofu/pkg/edfc: the two functions' shared package (handler.py, census.py, hospital.py and sarima.py,
# the forecaster copied from the cost-forecast example). They need numpy, pandas and pyarrow, which the
# deployment's awswrangler layer provides; nothing else is vendored (no scipy, no statsmodels).
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf tofu/pkg
mkdir -p tofu/pkg/edfc
cp src/edfc/handler.py src/edfc/census.py src/edfc/hospital.py src/edfc/sarima.py tofu/pkg/edfc/
find tofu/pkg -name __pycache__ -type d -prune -exec rm -rf {} +
echo "tofu/pkg/edfc assembled"
