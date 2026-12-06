#!/usr/bin/env bash
# Assemble tofu/pkg/costfc: the two functions' shared package (handler.py and the four model files). They need
# numpy, pandas and pyarrow, which the deployment's awswrangler layer provides; nothing else is vendored
# (no scipy, no statsmodels: the models are numpy, so the package stays a few tens of KB).
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf tofu/pkg
mkdir -p tofu/pkg/costfc
cp src/costfc/handler.py src/costfc/ledger.py src/costfc/sarima.py src/costfc/decompose.py \
   src/costfc/regression.py tofu/pkg/costfc/
find tofu/pkg -name __pycache__ -type d -prune -exec rm -rf {} +
echo "tofu/pkg/costfc assembled"
