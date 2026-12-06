# Example module: SEO Tracker, a marketing dashboard

A StrataBI module with **synthetic data only**. Fennimar Workspace (`www.fennimar.example`) is a fictional online
furniture company, and every number, keyword, ranking, link and "search update" here is generated. It shows
that the same platform that runs the engineering and science examples also runs a plain, polished marketing
dashboard. Module id `seo_tracker`, type `multi_page_app`, two pages, two Lambda functions.

| Page | What it holds |
|---|---|
| Search performance | six KPI cards (organic sessions, clicks, impressions, CTR, average position, conversions) with change against the previous period and a card badge each; the daily clicks trend with the invented update markers and a range selector; weekly clicks by page group; a note on what to look for |
| Keywords and pages | device and country split; 55 tracked keywords (rank then and now, movement, volume, intent, branded or not, landing page); top landing pages; content decay; Core Web Vitals pass rates; mobile vitals against average position; backlinks by week and referring domains |

Both pages carry the same filters in one compact group: period (28, 90 or 180 days), device, country, page group
and a branded or non-branded toggle. Filters re-run the tiles as you change them. The period drives the cards
and tables; the trends always show all 18 months.

## The story in the data

All of it is invented, and none of it is tied to a real search engine's updates or dates.

- **A dip and a recovery.** "Synthetic update 1" (2025-10-09): the How-to pages rank worse for about a month,
  then climb back.
- **One page group surges.** "Synthetic update 2" (2026-02-18): the Buying guides climb for weeks and become a large
  share of clicks. A link campaign follows on the backlinks chart.
- **A mobile regression.** A site release on 2026-05-06 pushes mobile LCP and CLS out of the good range. About two
  weeks later the mobile rankings of the category pages slip. The fix ships on 2026-08-04, the vitals recover, and
  the rankings follow a few weeks after. Set Device to Mobile and Page group to Desks to see it.
- **Content decay.** A handful of old How-to pages lose clicks steadily.
- "Synthetic update 3" (2026-09-24) only ripples.

## 30-second talk track

> This is a marketing dashboard, not an engineering one, and it runs on the same platform. Eighteen months of
> organic search data for a fictional furniture brand: clicks, rankings, Core Web Vitals, backlinks. Watch the
> trend: an invented update knocks the how-to content down and it recovers; the buying guides take off after a
> second one. Filter to mobile and the story changes: a site release slows the pages, the Core Web Vitals fall
> out of the good range, and the rankings follow a fortnight later. Every card, table and chart is the same
> data, so they all reconcile. All of it is synthetic.

## What to click (for a recorded walkthrough)

Open `http://127.0.0.1:8054/dashboard/seo_tracker_overview` (a deployed install: Apps, SEO Tracker). Tiles load
in about a second; wait for the six KPI cards to fill before the first action.

1. Hold on the KPI band: the green and red pills are the change against the previous 90 days. Hover a card badge
   ("Lower is better").
2. Scroll to the clicks chart. Hover the dotted lines for the update and release notes. Click `6m`, then `All`.
3. In the filter box, set **Page group** to **How-to**. The charts redraw: the dip after Synthetic update 1 and the
   recovery. Set it back to **All groups**.
4. Set **Device** to **Mobile**, **Page group** to **Desks**; look at the clicks trend around the May release.
5. Open the **Keywords and pages** page. Set **Queries** to **Non-branded**. Click the **Clicks** header, then
   **Move**, to sort the keyword table. Page through it.
6. Scroll to **Core Web Vitals** and **Mobile Core Web Vitals and average position**: the vitals fall in May and
   the mobile position drifts down a fortnight later, then both recover.
7. Set **Period** to **Last 28 days** and look at the content decay table, then the backlinks chart (the links
   campaign for the guides).

## Run it locally (no AWS)

```bash
pip install "moto[server]>=5"           # from the repository root, with the venv active
python samples/modules/seo-tracker/run_local.py            # http://127.0.0.1:8054/dashboard/seo_tracker_overview
python samples/modules/seo-tracker/run_local.py --check    # runs and renders every tile, for four filter combinations
python -m pytest -q samples/modules/seo-tracker/tests      # the module's own tests
```

`run_local.py` does what an install does against the mock: the module's registry row in an in-memory table, and a
stand-in for AWS Lambda that calls the two handlers in this process with the same event. The tiles are the real
Lambda tiles, so the filters re-run them exactly as a deployed module would.

```
build.py                    writes module.json and local-pages/seo_tracker_*.json from one definition
src/seo/model.py            the data generator: a seeded cube of keyword x device x country x day
src/seo/tiles.py            one function per tile: filters in, DataFrame out
src/seo/handler.py          two Lambda entry points (overview, detail) following the tile contract
run_local.py                local run and --check
tests/test_seo_tracker.py   determinism, reconciliation, the story, bound columns, handlers
tofu/, stratabi-module.json, install.schema.json, scripts/build.sh    packaging for an AWS install
llm_context.txt             how a dashboard or your coding agent uses the module
```

## Why Lambda tiles with a generator

The data is generated on demand from a fixed seed, as the other example modules do, rather than read from files.
That keeps the repository small, makes the filters real (each change re-runs the tiles) and works the same
locally, against the mock and in a deployed data plane. The cube has about 840,000 cells; one tile takes about
0.1 s warm. The first page has eight Lambda tiles and the second seven, each well under a second, so a page stays
under a deployed account's concurrent-Lambda limit (10 in a new account). Every table is a sum over the same cube,
so a KPI card equals the sum of its detail rows (the tests check it, including the long tail of untracked queries).

The generated period ends on 2026-11-30 (`model.END`). To move the story forward, change `END` and the event dates
in `model.EVENTS` together.

## Point it at your own data

The Developer Edition has no Search Console or analytics connector, and this module does not pretend to. A team can
use the same dashboard layout with its own exports, in either of two ways.

1. **Keep the module, replace the generator.** Export the Search Console performance data (date, query, page,
   country, device, clicks, impressions, position) and your analytics sessions and conversions by landing page and
   date, as CSV or Parquet in your own S3 bucket. In `model.py`, replace `Cube._build_cube` with a loader that reads
   those files into the same arrays (`impressions`, `clicks`, `sessions`, `conversions`, `pos_x_impr`, indexed by
   keyword, device, country, day) and rebuild `kw` from your query list. Give the function's role `s3:GetObject` on
   that prefix. The Core Web Vitals and backlink tables are separate inputs (the field-data export and your link
   tool's export). `tiles.py` and both pages do not change.
2. **Use Athena instead of a module.** Load the same exports as Parquet tables, keep the two page JSON files, and
   turn each tile into an `exec` of type `athena` with SQL that returns the columns the tile binds (the column
   names are listed in `llm_context.txt`). This drops the Lambdas, and the filters become `:params`.

Things to expect with real exports: Search Console hides rare queries, so keyword rows do not sum to the site
total (this example shows the same gap as an untracked long tail), and sessions come from a second system, so join
them on landing page and date.

## Deploy with OpenTofu (your own AWS account)

Needs OpenTofu 1.6+ and a Developer Edition data plane (`CLAUDE.md` section 7). Confirm account, region and profile
first; this creates billable resources.

```bash
bash scripts/build.sh                  # assembles tofu/pkg/seo (the shared package)
cd tofu
tofu init -backend-config="bucket=<state bucket>" -backend-config="key=seo_tracker/module.tfstate" \
          -backend-config="region=<region>"
tofu plan  -var name_prefix=<your StrataBI name prefix>
tofu apply -var name_prefix=<your StrataBI name prefix>
```

Offline checks: `tofu init -backend=false && tofu validate && tofu test` (mocked providers, no AWS).
Each function's role may write its logs and tile results under `runtime/results/` and nothing else. The functions
need numpy, pandas and pyarrow from the deployment's AWS SDK for pandas layer.
