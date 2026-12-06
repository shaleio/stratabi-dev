#!/usr/bin/env bash
# Assemble tofu/pkg/seo: the two functions' shared package (handler.py, model.py, tiles.py). The functions need
# numpy, pandas and pyarrow, which the deployment's awswrangler layer provides; nothing else is vendored.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf tofu/pkg
mkdir -p tofu/pkg/seo
cp src/seo/handler.py src/seo/model.py src/seo/tiles.py tofu/pkg/seo/
find tofu/pkg -name __pycache__ -type d -prune -exec rm -rf {} +
echo "tofu/pkg/seo assembled"
