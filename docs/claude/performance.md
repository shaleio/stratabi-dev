# Performance-testing a heavy dashboard locally

The renderer is built for large results: long line traces are downsampled (at most `max_points`,
default 2,000, per trace, redrawn in detail on zoom), tables send at most `max_rows` (default
100,000) to the browser, and a parquet result is read only for the columns a tile binds. This guide
measures that on your own data, with no AWS.

## 1. Build the heavy case

Generate data with the shape and size of the real thing (numpy and pandas are installed), as parquet
in `my-data/`. For example, 5,000,000 timestamped readings across 20 sensors, a 1,000,000-row event
table with a dozen columns, and a one-row KPI result. Fix the random seed so runs compare.

Write the dashboard the design guide's way, then make it heavy on purpose:

- long series: `plotly` lines (downsampled automatically over 200,000 points) or `plotly_resampler`
  (always), with `split_by` for many series;
- a wide `table` with `column_defs` that name only the columns shown;
- KPI cards reading a one-row result.

## 2. Measure without a browser

```bash
python samples/mock-aws/serve.py --check --timings --data ./my-data --dashboards ./perf
# ->   ok   perf/sensors: 5,000,000 row(s) x 3 column(s)  2,104 ms  130 KB to the browser
#      ok   perf/events: 1,000,000 row(s) x 6 column(s)  1,850 ms  9,734 KB to the browser
```

Each line is one tile run and rendered as the Dashboard page does it, against the mock: the time
includes reading the object, binding, downsampling, building the component and serializing it, and
the size is what the page would send the browser for that tile. Run it three times and take the
median; the first tile (and the first chart) of a run also pays imports and connection setup.
`--check` runs tiles one at a time; a page runs them together in one Python process, so the page's
time to its last tile is closer to the sum of the heavy tiles than to the slowest one.

Compare settings by changing one at a time (set them in the same command, `VAR=value python ...`,
or `$env:VAR="value"; python ...` in PowerShell):

| Setting | Default | What it changes |
|---|---|---|
| block `max_points` | 2,000 | points per line trace sent to the browser |
| block `"resample": false` | on | keep every point of a plain `plotly` line (slow on purpose) |
| `STRATABI_PLOTLY_AUTO_RESAMPLE` | 200000 | above this many points a plain `plotly` line is downsampled |
| block `max_rows`, `STRATABI_TABLE_MAX_ROWS` | 100000 | rows a table sends (0 = all) |
| `STRATABI_COLUMN_PROJECTION` | 1 | 0 reads every column of a parquet result instead of the bound ones |

What heavy runs typically show, and the fix (no setting replaces these):

- **Many long series through `split_by`** is the expensive step: grouping millions of rows by a text
  column per render. Aggregate in the query (an hourly or daily heatmap for many entities, as the
  design guide suggests for 8+), or filter to the entity shown.
- **A histogram of raw rows** sends every row to the browser, which then bins them. Aggregate to
  counts per bucket in the query and draw bars.
- **A table's row cap keeps the first rows** of the result. For "latest events", order and limit in
  the query (`ORDER BY ts DESC LIMIT 500`); the cap is a safety net. A table reads and sends only
  its plain `column_defs` fields from a parquet result; from a CSV result, with projection off, or
  with getters or renderers in `column_defs`, it sends every column. Select only the columns shown.
- **Transforms run after the read.** A `filter` or `aggregate` transform still reads the whole
  column first; filter and aggregate in the query when the input is large.
- **The automatic downsampling threshold is per trace.** Many traces just under it are all sent in
  full; use `plotly_resampler` for long series instead of relying on the threshold.
- **Column projection works on parquet only.** A CSV result is read whole; keep heavy results in
  parquet.

## 3. In a browser (if you have a browser tool)

Open the page served by `serve.py` (no `--check`), wait for every tile, and note the time to the
last tile and how the browser tab behaves; zoom into a long series and confirm the detail
redraws. Without a browser tool, say that this part was not measured.

## 4. Report

A table: tile, rows in, milliseconds (median of 3), size to the browser, the settings used, and the
machine (CPU, RAM, OS). Then what it means: which tile is slow and why (rows read, columns read,
points drawn), and the fix (bind fewer columns, aggregate before the tile, lower `max_points`, a
paged table, a precomputed result).

What a local run does not include: Athena query time and bytes scanned, the network to AWS, async
runs, and many viewers at once. On AWS, measure those separately (Athena's query statistics, the
tile's time to result). A tile that has to stay slow says so in its title or a note (the
design guide's `card.badge` is not drawn by this edition yet).
