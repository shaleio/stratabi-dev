#!/usr/bin/env bash
# Assemble tofu/pkg/county: the function package (handler.py, model.py). The function needs
# numpy, pandas and pyarrow, which the deployment's awswrangler layer provides; nothing else is vendored.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf tofu/pkg
mkdir -p tofu/pkg/county
cp src/county/handler.py src/county/model.py src/county/counties.json tofu/pkg/county/
find tofu/pkg -name __pycache__ -type d -prune -exec rm -rf {} +
echo "tofu/pkg/county assembled"
