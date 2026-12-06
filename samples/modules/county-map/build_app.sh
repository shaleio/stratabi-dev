#!/usr/bin/env bash
# Bundle app-src/main.js (with the vendored d3-geo, d3-array, topojson-client and the us-atlas counties file in
# app-src/vendor) into blocks/county_app/county.js. Needs esbuild (npm i esbuild); ESBUILD overrides the binary.
set -euo pipefail
cd "$(dirname "$0")"
${ESBUILD:-esbuild} app-src/main.js --bundle --minify --format=iife --target=es2020 \
  --alias:d3-array=./app-src/vendor/d3-array.mjs --loader:.json=json --legal-comments=eof \
  --outfile=blocks/county_app/county.js
ls -l blocks/county_app/county.js
