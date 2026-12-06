# Example module: ED Forecast, emergency arrivals and the bed census

A StrataBI module with **synthetic data only**: a fictional regional hospital's emergency department and
inpatient beds, January 2024 to November 2026. Hourly arrivals have a weekly and a time-of-day pattern, a flu
season every winter (its peak and size differ by year), a small summer bump and dips on public holidays with a
rebound the day after. Some arrivals are admitted (more in flu season and at night), electives come on weekday
mornings, and every stay has a length drawn from a lognormal distribution. The midnight census is what a bed
manager plans against. Module id `ed_forecast`, type `app`, native blocks only.

The forecaster is the same file as the cost-forecast example (`src/edfc/sarima.py`, copied unchanged, see its
first line): a SARIMA fitted by exact maximum likelihood, its order chosen by AICc. There it reads twelve months
a year; here it reads seven days a week. Around it, all in numpy in two Lambda functions:

- arrivals are adjusted for the flu season (an annual index) and holidays, forecast with SARIMA (weekly season),
  and drawn as 1,000 seeded paths from the forecast's joint distribution;
- each path becomes admissions (the last 56 days' admission rate, itself drawn with its historical error) and a
  midnight census through the length-of-stay distribution; patients already in beds leave with their
  conditional probability given the time they have spent;
- the share of paths above the alert level is the chance a day is over; their sum is the expected days over;
- a backtest runs the whole projection blind twelve times over the past year.

Six native controls drive it: horizon, interval, alert level, an arrivals surge, staffed beds and a change in
length of stay. Each tile lists in `triggered_by` exactly the controls it depends on (the arrivals chart follows
three of them; the census tiles all six), and the three history tiles load once, so a change runs at most five
sync tiles. There is no HTML extension: sliders and dropdowns reach parity for these inputs.

```
src/edfc/hospital.py   the seeded synthetic hospital: hourly arrivals, admissions, stays, the midnight census
src/edfc/census.py     calendar adjustment, the arrivals model, length of stay, census paths, the backtest
src/edfc/sarima.py     the forecaster, copied from samples/modules/cost-forecast
src/edfc/handler.py    two Lambda entry points: forecast (5 tiles, scenario-driven), history (3 tiles, load once)
build.py               writes module.json and local-pages/ed_forecast.json from one page definition
run_local.py           runs every tile on an in-memory S3 (moto); --check, --live or a plain serve
tests/                 the forecaster against statsmodels, the census model against the generator, the contract
tofu/, stratabi-module.json, install.schema.json, scripts/build.sh   packaging for an AWS install
llm_context.txt        how a dashboard or agent uses the module
```

## Run it locally (no AWS)

```bash
pip install "moto[server]>=5"                 # from the repository root, with the venv active
cd samples/modules/ed-forecast
python run_local.py --check [--surge 15]      # runs each tile's Lambda, renders every tile
python run_local.py --live                    # the real page, live: http://127.0.0.1:8068/dashboard/ed_forecast_live
python run_local.py                           # only the tiles, over the default inputs (no re-runs)
pip install statsmodels pytest && python -m pytest tests -q    # 41 tests, about 15 s
```

`--live` registers the module against the mock (its `module.json` and a module-registry row) and calls the two
handlers in this process in place of AWS Lambda, so every slider and dropdown re-runs its tiles as in a
deployment. What the local run does not show: Lambda cold starts and run times on AWS (locally a cold forecast
tile takes about 1.5 to 2 s, the backtest tile about 1 s, a warm one about 30 ms; not measured on Lambda) and
concurrency: the first page load runs eight sync tiles at once.

**One BLAS thread.** The models solve many systems of about 180 x 180. On a many-core machine a multi-threaded
BLAS spends far longer starting threads than solving them (6.5 ms against 0.16 ms per solve here), so the handler,
`run_local.py`, the tests and the Lambda environment set `OPENBLAS_NUM_THREADS=1` before numpy loads.

## How the models are checked

`tests/test_math.py`:

- the weekly SARIMA's exact log-likelihood equals statsmodels' `SARIMAX(simple_differencing=True)` at the same
  parameters (to 1e-6), and its forecasts and intervals match statsmodels' state-space forecasts;
- the census kernel matches a simulation of 200,000 stays, and the length-of-stay fit recovers the generator's;
- given who was in bed and who was admitted, the expected census matches the generator's on average over 20
  origins (what is left is the luck of individual stays);
- the backtest beats planning without a model (census kept where it is; arrivals as on the same weekday last
  week), and the 90% band holds 80% to 97% of days;
- the scenarios move the right way (a surge raises the days over; beds and a shorter stay lower them).

## Talk track (website, about 90 seconds)

1. "Same engine, different domain. This is a fictional hospital's emergency department: three years of hourly
   arrivals, admissions and beds, all synthetic. The forecaster is the one from the cost demo, reading weeks
   instead of years."
2. "Over the next two weeks the census peaks at 94% of 330 staffed beds on Tuesday the 1st; about two days are
   expected above the 95% alert. Each tile is computed live in a Lambda function in the customer's account."
3. "Can we trust it? We ran the whole projection blind twelve times over the past year: census off by 5.5% on
   average, against 7.3% for assuming tomorrow looks like tonight; arrivals 5.9% against 7.7% for same day last
   week. The 90% band held 88% of the days."
4. The heatmap and the three-year chart: "Late-morning peaks, quiet small hours, a flu wave every winter, dips
   on the holidays. The model adjusts for all of them."
5. Move the surge to 15%: "A bad flu week: 8.8 days over the alert, twelve of fourteen more likely than not,
   four and a half over capacity. The red circles are the days to plan for."
6. Open ten more beds: "6.3 days." Then shorten stays by 10%: "1.2 days. Discharging earlier buys back more
   than the extra beds."
7. "No HTML here: native sliders and charts, numpy in two Lambdas. The same platform runs engines, reservoirs,
   cost plans and hospitals."

The numbers are from `run_local.py --live` on this data (seed 7); a deployment gives the same results.

## Deploy with OpenTofu (your own AWS account)

As in `../reservoir-lab/README.md`: `bash scripts/build.sh` (assembles `tofu/pkg/edfc`), then `tofu init`,
`plan` and `apply` in `tofu/` against a Developer Edition data plane. `tofu/variables.tf` documents each input
(name prefix, region, system bucket and registry table, a `pandas_layer_arn` for your own numpy/pandas/pyarrow
layer, memory, a permissions boundary). Each function's role may write its own logs and tile results under
`runtime/results/` and nothing else. Offline checks: `tofu init -backend=false && tofu validate && tofu test`
(mocked providers, no AWS). Confirm the AWS account first; this creates billable resources.

## Third-party code

None. numpy and the Python standard library in the Lambdas; native StrataBI blocks on the page.
