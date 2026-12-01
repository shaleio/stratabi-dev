# uPlot Blocks — a sample external-block module

A complete StrataBI module that ships one reusable visualization, `timeseries`, built on
[uPlot](https://github.com/leeoniya/uPlot). It has no Lambdas: an OpenTofu that registers the
module, and one block that `stratactl` installs to your own S3 bucket. Use it as the template for
your own block modules. The guide is [`docs/external-blocks.md`](docs/external-blocks.md).

Repository `stratabi-uplot-blocks`; module id `uplot_blocks` (the id the installer, the registry
rows and dashboards use — change it in `module.json` and `stratahq-bundle/stratabi-module.json`
together if you rename the module). All data here is synthetic.

```
module.json                     manifest; its Demo page shows the block twice (no query / rows from an exec)
llm_context.txt                 how to use the block, for AI assistants
blocks/timeseries/
  block.json                    the block's manifest (contract 1, version 1.0.0)
  renderer.html                 the block — also opens straight from disk
  options.schema.json           what a dashboard may pass in `options`
  assets/uPlot.iife.min.js      uPlot 1.6.32, unmodified
  assets/uPlot.min.css
  licenses/uPlot-LICENSE.txt    MIT
sample/wells.csv                synthetic rows for the Demo page's second chart
dashboards/well-performance.json   an ordinary dashboard that uses the block
tofu/                           registers the module; outputs where the blocks go
stratahq-bundle/stratabi-module.json
THIRD_PARTY.md                  dependency and license inventory
```

## Try it

```bash
stratactl blocks validate .                              # offline check
strataforge preview blocks/timeseries                    # in a StrataForge workspace: see it, uninstalled
```

StrataForge is StrataBI Enterprise's development environment. In the Developer Edition, open
`blocks/timeseries/renderer.html` from disk instead (`docs/claude/modules.md` at the repository root).

Install it the normal way once it is published to your StrataHQ catalog:

```bash
stratactl install uplot_blocks
```

Or from your own bucket, with no StrataHQ involved — stage the bundle, upload it to your StrataCI
bucket, install it from there:

```bash
python scripts/stage_bundle.py . ../stratabi-uplot-blocks-build
aws s3 cp ../stratabi-uplot-blocks-build/module.zip s3://<strataci bucket>/artifacts/uplot_blocks/1.0.0/module.zip
stratactl install customer_s3/uplot_blocks --to 1.0.0
```

Both need a StrataBI that has the external block registry (dashboard schema 1.9.0 or later) and a
`stratactl` that has the `blocks` commands; the installer publishes the block after the module's
OpenTofu has applied. With an older installer, publish it yourself:
`stratactl blocks publish ../stratabi-uplot-blocks-build/bundle --bucket <system bucket> --table <name_prefix>_external_blocks`.

What that leaves in the account:

```
s3://<system bucket>/analyst/modules/uplot_blocks/module.json
s3://<system bucket>/analyst/modules/uplot_blocks/llm_context.txt
s3://<system bucket>/analyst/modules/uplot_blocks/sample/wells.csv
s3://<system bucket>/external-blocks/uplot_blocks/timeseries/1.0.0/block.json
                                                               /renderer.html
                                                               /options.schema.json
                                                               /assets/uPlot.iife.min.js
                                                               /assets/uPlot.min.css
                                                               /licenses/uPlot-LICENSE.txt
<name_prefix>_module_registry     { module_id: "uplot_blocks", … }
<name_prefix>_external_blocks     { module_id: "uplot_blocks", block_version: "timeseries#1.0.0", status: "active", … }
```

Then open **Apps → uPlot Blocks**, or use the block in any dashboard:

```json
"block": {"type": "raw_html", "config": {
  "extension": {"module_id": "uplot_blocks", "block": "timeseries", "version": "1.0.0"},
  "options": {"x": "date", "series": ["oil_rate", "water_rate"]}}}
```

## Changing the block

Edit `renderer.html`, raise `version` in `block.json` **and** in the two manifests
(`module.json`, `stratahq-bundle/stratabi-module.json`), publish, `stratactl update uplot_blocks`.
An installed version is never overwritten; `1.0.0` stays for dashboards pinned to it.
