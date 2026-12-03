#!/usr/bin/env bash
# Assemble tofu/pkg/engine: the three functions' shared package (handler.py, model.py). The functions need
# numpy, pandas and pyarrow, which the deployment's awswrangler layer provides; nothing else is vendored.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf tofu/pkg
mkdir -p tofu/pkg/engine
cp src/engine/handler.py src/engine/model.py tofu/pkg/engine/
find tofu/pkg -name __pycache__ -type d -prune -exec rm -rf {} +
echo "tofu/pkg/engine assembled"
