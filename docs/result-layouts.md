# Result layouts: big dataframe results

A tile's dataframe result is Parquet (or CSV) in StrataBI's system bucket. A module writes it where
`status_context.result_s3_key` says, in one of two layouts:

| Layout | What is in S3 | Use it for |
| --- | --- | --- |
| `single` (the default) | One object at `result_s3_key` | Everything up to a few hundred MB. Stream big ones with a multipart upload. |
| `prefix` | Parquet parts under `result_s3_key` without its extension, and a manifest written last | Results written in parallel or in pieces: millions to tens of millions of rows |

StrataBI reads both layouts straight from S3 with pyarrow. It reads only the columns the tile binds,
row groups in parallel, and skips row groups that a chart's filters rule out. Before it reads
anything big, it checks that the result fits in the task's memory.

In the StrataBI SDK, "the task" on this page is the `stratabi` process on your machine (or a
container you run it in), and the settings are environment variables (`.env`).

## The prefix layout

Take `result_s3_key` and drop its extension (STEM). Then add `status_context.execution_id`, which
is new on every call, and write into that folder:

```
runtime/results/dash=…/session=…/tile=…/run=<run_id>/result.parquet    <- result_s3_key (not written)
runtime/results/dash=…/session=…/tile=…/run=<run_id>/result/<execution_id>/part-00000.parquet
runtime/results/dash=…/session=…/tile=…/run=<run_id>/result/<execution_id>/part-00001.parquet
…
runtime/results/dash=…/session=…/tile=…/run=<run_id>/result/<execution_id>/_manifest.json   <- written last
```

Then answer (sync) or report (async):

```json
{"status": "SUCCEEDED", "message": "48,000,000 rows",
 "result_layout": "prefix",
 "result_manifest_key": "runtime/results/dash=…/run=<run_id>/result/<execution_id>/_manifest.json"}
```

`result_manifest_key` is optional. If you send it, it must be exactly that key. StrataBI reads the
manifest of the execution recorded in the tile's status row.

### Asking for a layout from the dashboard

A Lambda tile can ask its module for a layout (dashboard schema 1.16.0):

```json
"exec": {"type": "lambda", "module_id": "postgresql_connector", "lambda_index": 0,
         "result_layout": "prefix"}
```

Leave it out and the module chooses. StrataBI connectors use their install setting, which is `auto`
by default: `prefix` when the query is extracted in parallel, otherwise `single`. The field is a
request. StrataBI reads whichever layout the module reports.

### The manifest

```json
{
  "layout_version": 1,
  "format": "parquet",
  "rows": 48000000,
  "bytes": 1153433600,
  "parts": [
    {"key": "runtime/results/dash=…/run=<run_id>/result/part-00000.parquet", "rows": 4194304, "bytes": 100663296}
  ],
  "schema": [{"name": "ts", "type": "timestamp[us]"}, {"name": "value", "type": "double"}],
  "source": "postgresql_connector"
}
```

| Field | Meaning |
| --- | --- |
| `layout_version` | `1` |
| `format` | `"parquet"` |
| `rows` | Rows in the whole result: the sum of the parts' `rows` |
| `bytes` | Bytes of all parts: the sum of the parts' `bytes` |
| `parts[].key` | The part's full S3 key, directly in the execution's folder, ending `.parquet` |
| `parts[].rows` | Rows in the part |
| `parts[].bytes` | The part's exact object size. StrataBI uses it as the file size and does not look it up. |
| `schema` | Every column: `name`, and `type` as pyarrow prints it (`str(field.type)`) |
| `source` | The module id. Shown in the notice of a cut result. |
| `truncated` | Optional. `true` when the module stopped before the query's end: the result is its first `rows` rows. |
| `truncated_reason` | Optional. Why: `max_rows`, `max_bytes`, `engine_max_bytes`, `type`, or a short word of your own. |

### Rules StrataBI applies

- **The manifest is written last.** StrataBI never lists the folder. If the manifest is missing, or
  its counts do not add up, the tile shows **Result not finished**. Answer `SUCCEEDED` only after
  the manifest is written.
- **Parts stay in the execution's folder.** If a part key is outside the folder, is not `.parquet`,
  is in a subfolder or is listed twice, the tile shows **Result refused** and nothing is read. The
  same happens if the row names another bucket, or if `result_s3_key` is not this run's own key.
- **The manifest describes its parts.** Before anything is read, StrataBI reads every part's footer.
  Each part must hold the rows the manifest gives it, and the manifest's columns in its order, of
  the same kind (number, text, time). Every part must have the first part's column types. If not,
  the tile shows **Result refused**. The memory check uses the footers, not the manifest.
- **A rerun writes a new folder.** ▷ runs the same run id again with a new `execution_id`, so a
  rerun never touches an earlier execution's parts or manifest. Never change a part after its
  manifest is written. Earlier folders expire with the rest of the results (see below).
- **Limits.** At most 10,000 parts, and a manifest of at most 16 MiB.
- **Zero rows.** `"rows": 0` with `"parts": []` is a valid empty result (its columns come from `schema`).

## Writing Parquet that reads fast

These apply to both layouts.

| Setting | Use | Why |
| --- | --- | --- |
| Row group size | 128Ki–1Mi rows | StrataBI reads row groups in parallel, and skips whole row groups. Don't write one row group per small fetch: thousands of tiny row groups make big footers and slow reads. |
| Statistics | On (the pyarrow default) | Min and max values let StrataBI skip row groups that a chart's filters rule out. |
| Compression | `snappy` or `zstd` | Both decode fast. StrataBI reads Snappy, ZSTD, LZ4, gzip, Brotli and uncompressed Parquet. A Lambda on the deployment's Python layer (`<name_prefix>-awswrangler-py313-arm64`) reads all of them from 1.9.10; before that the layer was the AWS SDK for pandas build, which reads only Snappy and gzip, so use `snappy` if such a Lambda also reads the result. |
| Part size (prefix) | 64–256 MiB | Enough parts to read in parallel; each is one ranged read per column chunk. |
| Columns | Only what tiles bind, with stable names | Charts read only bound columns. Text columns cost far more memory than numbers. |

## What StrataBI does with a big result

### Charts

`plotly` and `plotly_resampler` tiles read the columns their figure binds (`@ts`, `@value`). The
columns reach the chart as NumPy arrays without per-value Python objects. Each line trace keeps at
most `max_points` points (default 2,000), chosen by MinMaxLTTB, so peaks and troughs survive. Zooming
re-downsamples the visible window from the full series, which StrataBI keeps in local files on the
task. A chart is drawn before those files are finished. If you zoom before they are ready, the chart
keeps its overview.

If every trace of a chart applies the same `filter` transform before any `aggregate`, StrataBI
applies that filter while reading. Row groups whose statistics rule it out are not fetched. A
figure that binds a column outside its traces (for example `"@value[0]"` in the layout) reads every
row.

### External blocks (uPlot)

An external block receives rows as JSON, at most `STRATABI_EXTERNAL_BLOCK_MAX_DATA_BYTES` (8 MB).
To draw a long series, set `config.downsample` on the tile (dashboard schema 1.16.0):

```json
"block": {"type": "raw_html", "config": {
  "extension": {"module_id": "uplot_blocks", "block": "timeseries", "version": "1.0.0"},
  "options": {"x": "ts", "series": ["value", "flow"]},
  "downsample": {"x": "ts", "y": ["value", "flow"], "max_points": 20000}}}
```

For each `y` column, StrataBI keeps the `max_points` rows MinMaxLTTB picks against `x`. It sends
the block the union of those rows, whole and in `x` order. The tile then reads only `x` and the `y`
columns. uPlot zooms in the browser over those rows.

### Tables

A table whose result has more rows than its `max_rows` (default 100,000; `STRATABI_TABLE_MAX_ROWS`)
is not loaded. The grid shows the row count and asks for rows as the viewer pages. StrataBI reads
only the row groups that hold those rows, with the table's columns, and caches recent row groups
(`STRATABI_TABLE_PAGE_CACHE_MB`, 256). A row group is decoded once however many viewers ask for it,
after a memory check. A row group too large to decode whole (`STRATABI_TABLE_PAGE_GROUP_MB`, 128) is
read batch by batch instead, which is slower further into the group: write row groups of at most 1Mi
rows. Sorting and filtering are off in this mode because they would need every row. Sort and filter
in the query instead.

### A result the module cut

A module that stops writing before the query's end marks the result as cut. The tile then shows a
notice above the chart or table, and still draws what there is:

> Showing the first 50,000 rows: postgresql_connector cut the result at its row limit (max_rows).

StrataBI reads the mark from any of these:

| Where | How to mark it |
| --- | --- |
| The answer or status report (every format) | `"truncated": true`, with `"rows"` and `"truncated_reason"` |
| The manifest (prefix layout) | `"truncated": true`, `"truncated_reason"` |
| The Parquet footer (single object) | Key-value metadata `strata.truncated` = `"true"`, `strata.truncated_reason`, `strata.rows`, `strata.connector` |
| The S3 object, when written in one PUT | User metadata `strata-truncated` = `"true"`, `strata-rows` |

A CSV has no place for the mark in the file, so for a CSV the answer or status report is the one
that counts. Always report it. A streamed object (a multipart upload) cannot carry the S3 user
metadata, because that metadata is fixed when the upload starts, before the module knows the
result will be cut.

When the status has the module's own message, the notice shows it on hover. A cut result is never
a failure: say why it was cut, and the viewer can narrow the query.

### Downloads

With `artifact.download`, a single-object result downloads as before: a presigned link to the object.
A prefix result downloads as its manifest plus one presigned link per part (at most 200 are listed;
the manifest lists every part). Each part downloads straight from S3 and nothing passes through the
StrataBI task. Read the parts together as one dataset: `pyarrow.dataset.dataset([...])`, DuckDB
`read_parquet([...])`, or pandas.

### The memory check

Before a big load, StrataBI estimates the memory the load needs. For a prefix result the estimate
comes from the manifest's `rows` and `schema`, and the first part's footer sizes text columns. For a
single object it comes from the Parquet footer. StrataBI compares the estimate with what the task
has free: its memory limit minus what is in use and what loads running in any worker have reserved,
less a reserve for the rest of the app. A load keeps its reservation until its frame exists. If the
load does not fit, the tile shows **Too large to load** with the numbers, and nothing is read:

> Too large to load: this result needs about 2.3 GB of memory to show (50,000,000 rows x 3 columns),
> and this StrataBI task has about 1.7 GB free of 2.0 GB. Bind fewer columns, filter or aggregate in
> the query, or run StrataBI where it has more memory (sizing: docs/result-layouts.md).

The estimate counts the Arrow table and the pandas frame as both held at once. Measured peaks are
lower (see below), so it errs toward refusing.

## Memory on your machine

Memory decides whether a chart loads at all; CPUs decide how fast it draws. Tables that page past
`max_rows`, and downloads, never load the result into memory, so they never need more.

The limit StrataBI checks against is the machine's memory, or a container's memory limit when you
run `stratabi` in one. To give it more, close what else is using memory, raise the container's limit
(for Docker Desktop, its VM's memory), or run it on a bigger machine.

### What one chart load needs

For number and timestamp columns, the memory check asks for:

```
rows x bound columns x 16 bytes + 16 MB
```

That is 8 bytes per value in Arrow plus 8 in pandas. For example, a chart that binds `ts`, `value`
and `flow` over 50M rows asks for 2.3 GB; over 10M rows, about 0.5 GB. Text columns cost more; their
size comes from the Parquet footer. Measured peaks were about 0.7 of the estimate.

The process needs room for all of these at once:

- about 0.3 GB for the app at idle;
- the reserve: 256 MB, or a tenth of the memory if that is less;
- the estimate of every big load running at the same moment. Two browser tabs that open the same big
  chart together count as two loads.

Above roughly 100M points, aggregate in the query or filter the chart rather than adding memory.

## Storage and cleanup

Results live in the system bucket under `runtime/results/`. They expire 2 days after they are
written, whether they finished or not, so a prefix result that never got its manifest goes too.

A multipart upload that was never completed holds billed parts but is not an object, so no
expiry rule removes it. This happens when a module streaming a big result is cut off by its
timeout or crashes. The bucket aborts any such upload one day after it started; no upload
StrataBI starts runs that long.

## Settings

All of these are environment variables: put them in `.env`, or in the environment of the shell that
runs `stratabi`. The SDK has no admin console.

| Variable | Default | What it does |
| --- | --- | --- |
| `STRATABI_TABLE_MAX_ROWS` | `100000` | A table pages past this many rows (`config.max_rows` per table). |
| `STRATABI_RESULT_MEMORY_CHECK` | `1` | `0` turns the memory check off. |
| `STRATABI_RESULT_MEMORY_MB` | unset | The most memory one result may need, whatever the task has free. |
| `STRATABI_RESULT_MEMORY_RESERVE_MB` | `256` | Memory left for the rest of the app (at most a tenth of the task). |
| `STRATABI_RESULT_MEMORY_FACTOR` | `1.0` | Multiplies the estimate (at least 0.75). |
| `STRATABI_BIG_RESULT_MB` | `64` | A single Parquet object this large or larger is read with the dataset reader (row groups in parallel, filter push-down, memory check). Smaller objects keep the ranged read. |
| `STRATABI_ARROW_S3` | `native` | `native`: pyarrow's own S3 client, with the credentials boto3 resolves. `boto`: read through boto3, one ranged GET at a time (slower). |
| `STRATABI_ARROW_IO_THREADS` | `16` | S3 requests in flight. |
| `STRATABI_ARROW_CPU_THREADS` | the CPUs available | Decode threads. Taken from a container's CPU quota when there is one, so a container limited to 0.5 CPU runs one, not one per host core. |
| `STRATABI_ARROW_FRAGMENT_READAHEAD` | 2 per vCPU, 2–8 | Chunks of row groups read at once. More is faster on S3 and holds more memory. |
| `STRATABI_ARROW_CHUNK_MB` | `64` | Row groups are read in chunks of about this many compressed bytes. |
| `STRATABI_ARROW_JEMALLOC_DECAY_MS` | `0` | Arrow gives freed memory back at once. |
| `STRATABI_TABLE_PAGE_CACHE_MB` | `256` | Row groups kept for paging tables, per worker. |
| `STRATABI_TABLE_PAGE_GROUP_MB` | `128` | A row group larger than this, decoded, is never decoded whole for a page: its rows are read batch by batch. |
| `STRATABI_RESULT_MEMORY_LEDGER` | `/dev/shm/stratabi-memory-reservations.json` | Where worker processes share their memory reservations (Linux only; elsewhere the process counts only its own). `off`: each worker counts only its own. |
| `STRATABI_RESULT_MEMORY_LEDGER_TTL` | `1800` | A reservation older than this many seconds is dropped. |
| `STRATABI_RESAMPLE_SYNC_MB` | `64` | A chart's zoom files larger than this are written after the chart is drawn. |
| `STRATABI_RESAMPLE_MAX_MB` | `2048` | Disk kept for zoom files. |

## Common mistakes

| Symptom | Cause | Fix |
| --- | --- | --- |
| "Result not finished: … _manifest.json is missing or not readable" | `SUCCEEDED` was reported before the manifest was written, or the manifest is elsewhere | Write the manifest last, at the key above, then report |
| "Result not finished: the manifest's parts add up to …" | `rows` or `bytes` does not match the parts | Sum the parts' `rows` and `bytes` |
| "Result refused: the manifest names …" | A part outside the execution's folder, in a subfolder, not `.parquet`, or listed twice | Write parts directly in `STEM/<execution_id>/` |
| "Result refused: part … holds N rows; the manifest says M" (or a column's type or name differs) | The manifest does not describe the parts it lists | Write the manifest from the parts you wrote |
| "Result refused: the status row has no execution_id" | The row was written without `status_context.execution_id` | Report `{**status_context, …}`, as the module contract says |
| "Result refused: result_manifest_key must be …" | The answer named another manifest key | Send the key above, or leave the field out |
| "Too large to load: …" | The load would not fit in the free memory | Bind fewer columns, filter or aggregate in the query, or run with more memory |
| "Result unreadable: the result is compressed with LZO, …" | The Parquet uses a codec this build of pyarrow cannot decode | Write Snappy, ZSTD, LZ4, gzip or Brotli |
| A table shows "N rows, read from the result as you page" and cannot be sorted | The result has more rows than `max_rows` | Sort and filter in the query, or raise `max_rows` if the rows fit in the browser |
| An external block reports its data is too large | Millions of rows sent as JSON | Set `config.downsample` |
