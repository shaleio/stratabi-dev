# Example module: Cost Forecast, financial projections with the models in Lambda

A StrataBI module with **synthetic data only**: a fictional manufacturer's monthly cost ledger (January
2019 to November 2026, four cost centers, six categories) and four drivers that explain it (headcount,
production volume, CPI, energy price). Module id `cost_forecast`, type `html_app`.

Every model is fitted live in the module's two Lambda functions, in plain numpy:

- a **SARIMA** forecast of log cost with prediction intervals, the order chosen by AICc (or fixed by you);
- a **seasonal decomposition** into trend, seasonal and residual;
- a **multivariate log-log regression** of cost on the four drivers: the coefficients are elasticities,
  with Newey-West (HAC) intervals;
- a **scenario projection** that moves drivers against their base paths and passes the change through
  the elasticities;
- a **holdout backtest**: refit without the last 12 months, forecast them blind, score MAPE against
  seasonal naive.

Native controls (cost center, category, horizon, interval, seasonality, ARIMA order) sit in a compact
group on the left; each tile lists in `triggered_by` exactly the controls it depends on, so changing the
horizon re-runs four tiles and changing the cost center re-runs eight. The **scenario designer** is an
`html_app`: four lanes, one per driver, each with its last two years, its base path and a scenario path
you drag by four knots. Why an app: drawing a driver's path over the horizon is an interaction no native
block offers (a slider sets one number; this sets a shape), and the reader gains from it, because cost
plans are made as paths ("energy up 30% by spring, back by autumn"). The app does no maths. It asks the
`drivers` Lambda for the elasticities and the cost effect (`StrataApp.call("scenario")`), and Apply scenario
sets the page input `scenario` (`StrataApp.setParam`), which the forecast chart, the scenario card and the
projection table follow.

```
src/costfc/sarima.py       SARIMA: exact likelihood, stepwise AICc order search, forecasts, backtest (generic)
src/costfc/decompose.py    classical multiplicative decomposition
src/costfc/regression.py   log-log OLS, HAC covariance, scenario factors, driver paths
src/costfc/ledger.py       the seeded synthetic ledger and drivers
src/costfc/handler.py      two Lambda entry points: forecast (5 tiles, direct calls), drivers (3 tiles, the app op)
blocks/scenario_app/       the app: index.html, app.js (no libraries), app.css, block.json
build.py                   writes module.json and local-pages/cost_forecast.json from one page definition
run_local.py               runs every tile on an in-memory S3 (moto); --check, --app or a plain serve
tests/                     the maths against statsmodels, the tile contract, the packaging
tofu/, stratabi-module.json, install.schema.json, scripts/build.sh   packaging for an AWS install
llm_context.txt            how a dashboard or agent uses the module
```

## Run it locally (no AWS)

```bash
pip install "moto[server]>=5"                 # from the repository root, with the venv active
cd samples/modules/cost-forecast
python run_local.py --check                   # runs each tile's Lambda and the app op, renders every tile
python run_local.py --app                     # the real page: http://127.0.0.1:8067/dashboard/cost_forecast_app
python run_local.py                           # only the tiles, over the default inputs
pip install statsmodels pytest && python -m pytest tests -q    # 56 tests, about 25 s
```

`--app` does what engine-health's does (`install_app_locally()`): the module row and `module.json` in the
mock, the app package hash-checked in the external block registry, and the two handlers called in process
in place of AWS Lambda. Controls, the app, Apply scenario and every tile then work as in a deployment.
What the local run does not show: Lambda cold starts and run times on AWS (locally a cold tile that
selects a SARIMA order takes about 0.5 to 1.3 s and a warm one about 25 ms; not measured on Lambda), and
concurrency: a change of cost center runs eight sync tiles at once, so mind your account's Lambda
concurrency quota. The handler, `run_local.py`, the tests and the Lambda environment set
`OPENBLAS_NUM_THREADS=1`: a multi-threaded BLAS makes the many small solves slower, not faster (on a 16-core
machine a 174 x 174 solve took 6.5 ms threaded against 0.16 ms on one thread).

## How the models are checked

`tests/test_math.py` runs the numpy code against statsmodels, which is a test-only dependency (the Lambda
package has neither statsmodels nor scipy; it is five files, about 21 KB zipped, on the deployment's
numpy/pandas layer):

- the exact log-likelihood equals `SARIMAX(simple_differencing=True)` at the same parameters (to 1e-6);
- the maximum likelihood fit matches statsmodels' (or beats it where an MA root sits on the unit circle
  and its optimiser stops short);
- forecasts and 95% intervals match statsmodels' state-space forecasts at the same parameters;
- the decomposition equals `seasonal_decompose(model="multiplicative")` value for value;
- coefficients, HAC covariance and intervals equal `OLS(...).fit(cov_type="HAC")`;
- the regression recovers the elasticities the generator used (their 95% intervals hold the truth on
  at least 85% of ledger lines), and the backtest beats seasonal naive on the totals.

## Reuse the forecaster

`sarima.py` knows nothing about costs: numpy and the standard library only, any regular series in,
forecast out. Copy the file, or invoke the `forecast` function directly (not as a tile):

```json
{"series": [812.4, 790.1, "..."], "start": "2019-01", "period": 12, "horizon": 12,
 "level": 0.95, "seasonal": true, "order": "auto", "log": true, "holdout": 12}
```

It returns the chosen model, the forecast with its interval (and month labels when `start` is given) and,
with `holdout`, the backtest. `period` is the season length: 12 for monthly data, 7 for a daily series with
a weekly cycle (an emergency department census, say). It is sized for series of a few hundred values.

## Talk track (website, about 90 seconds)

1. "This is a cost forecast for a fictional manufacturer: eight years of monthly costs across four cost
   centers. The data is synthetic; the models are real and run in the customer's own AWS account."
2. "Next 12 months: $317 M, with a 95% range of $279 M to $360 M. That forecast is a seasonal ARIMA
   fitted when the page opened, in a Lambda function. It picked its own order by AICc."
3. "Can we trust it? We hid the last twelve months, refitted, and forecast them blind: 2.3% error, against
   5.0% for 'same month last year'. All twelve months landed inside the band."
4. Pick Corporate and turn seasonality off: "Without seasonality the error goes from about 1% to 3.6%.
   The decomposition below shows why: a March bonus and a December year-end."
5. "Where do costs come from? A regression on headcount, volume, CPI and energy price gives elasticities
   with intervals. Pick Manufacturing, Energy: 0.86 for the energy price. The generator used 0.85."
6. In the scenario designer, press Energy shock, then Apply scenario: "Energy up 30% by spring, back
   to +15% by next November: costs are 3.5% higher by then, plus or minus a few tenths. The forecast,
   the card and the monthly table all follow."
7. Drag the headcount path up: "Hiring 15% more by next year adds about 6% in the final month. You
   draw the plan; the model prices it."
8. "None of this is a BI feature we built for finance. It is a module: numpy in two Lambdas, a small
   embedded app, and native tiles, the same pattern as our engineering demos."

The numbers are from `run_local.py --app` on this data (seed 1); a deployment gives the same results.

## Deploy with OpenTofu (your own AWS account)

As in `../engine-health/README.md`: `bash scripts/build.sh` (assembles `tofu/pkg/costfc`), then `tofu
init`, `plan` and `apply` in `tofu/` against a Developer Edition data plane, then publish the app package
(`blocks/scenario_app`) to the external block registry. `tofu/variables.tf` documents each input (name prefix,
region, system bucket and tables, a `pandas_layer_arn` for your own numpy/pandas/pyarrow layer, memory, a
permissions boundary). Each function's role may write its own logs and tile results under `runtime/results/`
and nothing else. Offline checks: `tofu init -backend=false && tofu validate && tofu test` (mocked
providers, no AWS). Confirm the AWS account first; this creates billable resources.

## Third-party code

None. The app is plain JavaScript and SVG; the Lambda code is numpy and the Python standard library.
