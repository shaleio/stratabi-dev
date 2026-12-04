# Example module: Reservoir Lab, native input tiles driving sync Lambda tiles

A StrataBI module with **synthetic data only**: a one-well oil reservoir (tank model) produced at
six target rates, Arps decline curve analysis and economics (NPV, IRR, payback). The lesson is
numerical: the rate that maximises NPV is not the highest rate. Module id `reservoir_lab`, type
`app`, native blocks only (no HTML extension).

Five native inputs (`rate`, `price`, `discount`, `opex_var`, `opex_fixed`) sit on the page. Every
data tile lists the inputs in `triggered_by` and runs as a sync Lambda call (`exec.sync: true`)
that returns a Parquet frame the tile binds with `@column`.

```
src/reservoir/model.py      tank model, deliverability, economics, Arps fits
src/reservoir/handler.py    three Lambda entry points (scenarios, selected rate, KPIs)
build.py                    writes module.json and local-pages/reservoir_lab.json
run_local.py                runs every tile on an in-memory S3 (moto) and renders it; --check or serve
tofu/, stratabi-module.json, install.schema.json, scripts/build.sh   packaging for an AWS install
llm_context.txt             how a dashboard or agent uses the module
```

## Run it locally (no AWS)

```bash
pip install "moto[server]>=5"          # from the repository root, with the venv active
cd samples/modules/reservoir-lab
python run_local.py --check [--rate 2000]   # runs each tile's Lambda, renders every tile
python run_local.py                         # serves http://127.0.0.1:8053/dashboard/reservoir_lab
```

Limit: locally the tiles read stand-in cache objects for the default inputs. Changing a slider on
the served page does not re-run the Lambdas (that is `triggered_by` plus a deployed function, which
needs AWS). Use `--rate` to see another selection.

## Deploy with OpenTofu (your own AWS account)

As in `../engine-health/README.md`: `bash scripts/build.sh`, then `tofu init`, `plan` and `apply` in
`tofu/` against a Developer Edition data plane (`name_prefix`, `pandas_layer_arn` and the other
variables are documented in `tofu/variables.tf`). Offline checks: `tofu init -backend=false && tofu validate && tofu test`.
Confirm the AWS account first; this creates billable resources.
