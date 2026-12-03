#!/usr/bin/env bash
# Assemble tofu/pkg/vib: the function's package (handler.py, model.py). It needs numpy, pandas and pyarrow,
# which the deployment's awswrangler layer provides; nothing else is vendored.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf tofu/pkg
mkdir -p tofu/pkg/vib
cp src/vib/handler.py src/vib/model.py tofu/pkg/vib/
find tofu/pkg -name __pycache__ -type d -prune -exec rm -rf {} +
echo "tofu/pkg/vib assembled"
