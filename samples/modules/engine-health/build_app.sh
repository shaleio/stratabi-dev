#!/usr/bin/env bash
# Bundle app-src/main.js (with the vendored Three.js in app-src/vendor) into blocks/engine_app/engine.js.
# Needs esbuild (npm i esbuild); ESBUILD overrides the binary.
set -euo pipefail
cd "$(dirname "$0")"
${ESBUILD:-esbuild} app-src/main.js --bundle --minify --format=iife --target=es2020 \
  --alias:three=./app-src/vendor/three.module.min.js --legal-comments=eof --outfile=blocks/engine_app/engine.js
ls -l blocks/engine_app/engine.js
