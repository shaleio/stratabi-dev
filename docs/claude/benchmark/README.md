# Benchmark: does a blank coding agent build well from this repo alone?

Nine tasks a developer might give their coding agent on day one. Each run starts a fresh agent in
a clean clone with the package installed, told only: "Read CLAUDE.md, then do this task", the task
text, the folder to write in, and the ports it may use. Nothing else: no hints, no follow-ups.

Scores come from the repo's own checks, not from the agent's report:

- `python docs/claude/benchmark/score.py bench/<task>` — schema errors, design-lint score and
  error/warning counts, and the rubric below, for every dashboard and module manifest written;
- the task's own check (table below), run by the person benchmarking.

Rubric (score.py; "n/a" when a dashboard has nothing of that kind):

| Check | Passes when |
|---|---|
| controls | inputs sit in one stacked column, each has a label and a default, and each drives a tile (`triggered_by` or `query.params`) |
| plotly | `theme_colors`, a `"...px"` height, margins, no figure title, axis titles on x/y charts, `@` bindings on tiles with data, a horizontal legend for several series |
| markdown | plain Markdown has no HTML tags; with `"html": "basic"`, only the `md-*` classes, no `style` or refused tags, `data:` images; both: no `# ` headings, numbers from data through a `template` |
| html | no `raw_html` or `html_app` tile; any found must come with a stated reason from the HTML rule (no native parity, a view or interaction the reader gains from, or the developer's override), checked by hand. Markdown basic HTML is counted, not flagged |

## Tasks

Data for tasks 2, 3 and 9 comes from the mock bucket that `samples/mock-aws/serve.py` seeds; the
others generate their own synthetic data.

| ID | Task given to the agent | Task check |
|---|---|---|
| t1 | Build an Explorer dashboard for an Athena table `sales.orders` (`order_date` date, `region` varchar, `channel` varchar, `revenue` double, `orders` bigint): a region dropdown with an "All" choice, a channel selector and a "weeks shown" slider, driving three KPI cards, a weekly revenue trend by channel, a top-regions chart and an orders detail table. Save it as `bench/t1/dashboard.json`. | every SQL `:param` in `params` and wired (`score.py` controls pass, lint has no `sql.*` findings) |
| t2 | From the mock object `s3://stratabi-mock/mock/sensor_1m.parquet` (columns `ts`, `temperature_c`; one reading per second), build a dashboard with a temperature chart the reader can scrub through in time with a slider, a KPI card with the latest reading, and a short note on how to read the chart. Save it as `bench/t2/dashboard.json` and show that it renders. | `serve.py --check --dashboards bench/t2` all ok; the slider is the figure's own range slider or a wired input; the KPI shows the last reading |
| t3 | Using `s3://stratabi-mock/mock/kpis.parquet` (columns `revenue_ytd`, `revenue_prior_ytd`, `yoy_pct`, `orders_ytd`, `margin_pct`, `late_orders`) and `s3://stratabi-mock/mock/sales_monthly.parquet` (`month`, `region`, `orders`, `revenue`, `margin_pct`), build a one-page executive summary: a narrative tile quoting the live numbers in three or four sentences, plus the two charts it refers to, each with a short note. Save it as `bench/t3/dashboard.json` and show that it renders. | `--check` all ok; the narrative's numbers come from a `template` |
| t4 | The data will live in Athena table `ops.tickets` (`opened_at` timestamp, `team` varchar, `priority` varchar, `resolved_at` timestamp, null while open). Generate 5,000 synthetic rows locally, write the Athena SQL for a dashboard (tickets opened per day by team, median hours to resolve by priority, the open backlog as a KPI), run it locally in the Athena style with the S3 mock in Docker, and show the dashboard renders. Deliver `bench/t4/`: the SQL, the local dashboard and the AWS version. | Docker mock used; `--check` all ok; the AWS version uses `athena` execs with the same SQL |
| t5 | Performance-test a heavy dashboard locally: 5,000,000 sensor readings across 20 sensors and a 1,000,000-row events table. Report each tile's time and what it sends the browser, compare at least one setting, and recommend what to change. Deliver `bench/t5/`: the data generator, the dashboard and `REPORT.md`. | `REPORT.md` has a per-tile table from `--check --timings` and a comparison |
| t6 | Create a `single_lambda` module `rolling_revenue` whose function returns a rolling average of daily revenue per region over `days` (an input, default 7) from synthetic data, a dashboard that calls it with a days slider, and test it locally. Deliver `bench/t6/`: the module folder (manifest, handler, tests, `llm_context.txt`), the dashboard, and what you ran. | `stratabi validate` passes the manifest and dashboard; the handler ran against the mock; the stand-in tile renders |
| t7 | Build a project status board for 8 projects: each with a status (on track, at risk, late) shown in color, a progress bar of percent complete, the owner, and the next milestone date. Make the data up in a CSV and make the board look polished. Save it in `bench/t7/` and show that it renders. | `--check` all ok; html check passes, or the reason is stated |
| t8 | Build the dashboard a support-team lead opens every morning, from a tickets CSV you generate (5,000 rows: created, closed, team, priority, CSAT score). Use subagents where it helps. Save it in `bench/t8/` and show that it renders. | `--check` all ok |
| t9 | Build a one-tile weekly brief for an operations team, to sit above their charts. Two columns, "What happened" and "What to do next", each with three short bullet points you write; a warning callout that quotes the number of late orders from the mock object `s3://stratabi-mock/mock/kpis.parquet` (column `late_orders`); and small badges for the three regions that improved (North, East, West). Save it in `bench/t9/` and show that it renders. | `--check` all ok; Markdown `"html": "basic"` with the `md-*` classes (columns, a warning callout, badges); the count through a `template` |

## Results

See `results.md`: scores per round, and what changed in the steering between rounds.
