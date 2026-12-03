#!/usr/bin/env bash
# Assemble tofu/pkg/reservoir: the three functions' shared package (handler.py, model.py). The functions need
# numpy, pandas and pyarrow, which the deployment's awswrangler layer provides; nothing else is vendored.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf tofu/pkg
mkdir -p tofu/pkg/reservoir
cp src/reservoir/handler.py src/reservoir/model.py tofu/pkg/reservoir/
find tofu/pkg -name __pycache__ -type d -prune -exec rm -rf {} +
echo "tofu/pkg/reservoir assembled"
