# Module Lambda tiles: the execution contract

A tile with `"exec": {"type": "lambda", ...}` calls a function of an installed module. This page is
the contract between StrataBI and that function: what the function receives, what it answers, how
long it has, how its failures reach the tile, and when StrataBI reuses a result instead of calling
it again.

## Sync or async

A Lambda tile runs **async** unless it sets `exec.sync: true`.

| | Async (default) | Sync (`exec.sync: true`) |
| --- | --- | --- |
| How StrataBI calls the function | In the background (`Event` invoke); the page polls the tile's status | Waits for the answer (`RequestResponse`) |
| Use it for | Anything that can take more than a few seconds: queries, scans, model calls, long jobs | Quick reads and actions that finish in seconds |
| Time the call may take | No limit, unless the tile sets `exec.timeout_seconds` (any number of seconds) | The install's default (25 s unless the operator changed it); `exec.timeout_seconds` may lower or raise it, up to 120 s |
| How the function reports | Through the status writer (`status_writer_lambda_arn`) | Its return value |
| Where the result goes | `s3://<status_context.system_bucket>/<status_context.result_s3_key>` | The same |

A sync tile that reads data from a connector:

```json
{
  "id": "orders",
  "triggered_by": ["region"],
  "load": {"mode": "input"},
  "exec": {"type": "lambda", "module_id": "sales_db", "lambda_index": 0, "sync": true, "timeout_seconds": 20},
  "block": {"type": "table", "config": {}}
}
```

## The event

StrataBI invokes the function with one JSON event. The fields a tile function uses:

| Field | Meaning |
| --- | --- |
| `inputs` | The dashboard's inputs, `{"inputs": {"region": "West"}}`. May be empty. |
| `tile`, `tile_id` | The calling tile's JSON and id. |
| `run_id` | The run. Make work idempotent on it. |
| `trigger` | Why this call happened: `load`, `input`, `run` (▷), `refresh`, `interval`, `action`, `app`. |
| `invocation` | `"sync"` for a sync tile; absent for an async one. |
| `budget_ms` | How long this call may take, in milliseconds. Always set on a sync call; on an async call only when the tile sets `exec.timeout_seconds`. |
| `deadline_epoch_ms` | When the call must have answered: milliseconds since the Unix epoch, UTC. Set together with `budget_ms`. |
| `status_context` | Where the result goes and how the run is recorded: `system_bucket`, `result_s3_key`, `result_kind`, `result_format`, `runtime_tile_key`, `run_id`, `execution_id`, `actor`, `actor_verified`, and `budget_ms` and `deadline_epoch_ms` when set. |
| `status_writer_lambda_arn` | Async only: the function to report to when done. `null` for a sync call. |
| `module` | `module_id`, `version`, `lambda_index`, `lambda_name`. |

`status_context.execution_id` identifies this invocation: 32 hexadecimal characters, new on every
call. A ▷ rerun of a finished run keeps the `run_id` and gets a new `execution_id`.

## The answer: a status payload

The function writes its result to `status_context.result_s3_key`, then answers with a status payload:

```json
{"status": "SUCCEEDED", "message": "1,204 rows"}
```

| `status` | What StrataBI does |
| --- | --- |
| `SUCCEEDED` | Reads the result from `status_context.result_s3_key` and renders it. |
| `FAILED` | Shows `message` as the tile's error. |
| `TIMEOUT` | The function stopped at its deadline. The status row records `TIMEOUT`, and the tile shows an error titled **Timed out** with `message` below it. |

- **Sync:** return the payload from the handler. A sync call may also return `inline_html` (a
  one-time result such as a launch link): it is rendered once and never stored.
- **Async:** send the payload to the status writer with `InvocationType="Event"`, merged into the
  whole status context: `{**status_context, "status": "SUCCEEDED", "message": "..."}`. Keeping
  `status_context` whole carries `execution_id`, which the status writer checks (see
  [One execution owns the row](#one-execution-owns-the-row)).
- A sync answer with no `status` counts as `SUCCEEDED`.
- A sync call cannot hand work over to the background. A sync answer of `RUNNING` fails the tile
  with a message saying so. For work that continues after the call returns, make the tile async.
- Write `message` for the person looking at the tile, for example: "The query was cancelled at the
  tile's 25 s limit. Narrow the date range, or run this tile async."

## Long ids

A browser holds whole numbers up to 2^53 (9,007,199,254,740,992) and rounds longer ones. In a dataframe result
(Parquet or CSV) StrataBI takes care of it: a column with a longer number reaches tables, blocks and labels as
text, every digit kept. JSON is passed on as your function wrote it, and so are values typed into a dashboard's
JSON, so write such a number as text: `{"order_id": "1234567890123456789"}`.

A value that comes back from the page (a dropdown, a click) is text too. In SQL, compare one with
`order_id = CAST(:order_id AS bigint)`, and several (a multi-select) with `CAST(order_id AS varchar) IN :order_ids`.

## Big results: the prefix layout

A dataframe result of millions of rows can be written in parts instead of one object. Write the
Parquet parts, then the manifest last, and add two fields to the answer:

```json
{"status": "SUCCEEDED", "message": "48,000,000 rows",
 "result_layout": "prefix",
 "result_manifest_key": "runtime/results/dash=…/run=…/result/_manifest.json"}
```

| Field | Value |
| --- | --- |
| `result_layout` | `"single"` (the default: one object at `result_s3_key`) or `"prefix"` |
| `result_manifest_key` | Optional. `result_s3_key` without its extension, then `/<execution_id>/_manifest.json`. Any other key is refused. |

The parts go in a folder of this execution's own: `result_s3_key` without its extension, then
`status_context.execution_id` (`…/result/<execution_id>/part-00000.parquet`). The manifest goes in
the same folder and lists them. StrataBI never lists the folder: if the manifest is missing, or its
counts do not add up, the tile says the result is not finished. A part outside the execution's
folder, or a manifest that does not match its parts' footers, is refused. A ▷ rerun gets a new
`execution_id` and so a new folder; never change a part once its manifest is written. The manifest's fields, the Parquet layout to use and how StrataBI reads, pages and
downloads big results are in [Result layouts](result-layouts.md).

A result cut short (a row or size limit, a value that did not fit its column's type) is shown, never
silent. Put `"truncated": true` and a `"truncated_reason"` in the manifest, or in the Parquet
footer's key-value metadata as `strata.truncated` and `strata.truncated_reason`. Then report
`"truncated": true` with `"rows"`. StrataBI shows a notice above the tile, such as "Showing the
first 50,000 rows: postgresql_connector cut the result at its row limit (max_rows)." See
[Result layouts](result-layouts.md#a-result-the-module-cut).

A tile can ask for a layout with `exec.result_layout` (`"single"` or `"prefix"`). The request
reaches the function in the event, as `tile.exec.result_layout`. Honour it when you can. StrataBI
reads whichever layout the function reports, so a function that ignores the request still works.

## Deadlines

A sync call always carries `budget_ms` and `deadline_epoch_ms`. An async call carries them only when
its tile sets `exec.timeout_seconds`. When a call has a deadline, the function is expected to stop
before it and answer `TIMEOUT` with a readable message. It should not let StrataBI or Lambda cut it
off.

- Measure from the deadline, not from when the function started. The deadline counts from when
  StrataBI sent the call, so a cold start, or for an async call a wait in Lambda's queue, uses part
  of it.
- Use the smaller of the time to the deadline and Lambda's own remaining time
  (`context.get_remaining_time_in_millis()`), less a safety margin to cancel the query and answer.
- Give the function a Lambda timeout longer than the tiles that call it allow, so the deadline
  ends a call before Lambda does.
- An async call that starts after its deadline has already passed should answer `TIMEOUT` at once.

```python
import time

SAFETY_MS = 1500  # time to cancel the query and answer


def remaining_ms(event, context) -> int:
    left = []
    if event.get("deadline_epoch_ms"):
        left.append(int(event["deadline_epoch_ms"]) - int(time.time() * 1000))
    if context is not None:
        left.append(context.get_remaining_time_in_millis())
    return (min(left) if left else 900_000) - SAFETY_MS


def handler(event, context):
    budget_s = int(event.get("budget_ms", 0)) // 1000
    if remaining_ms(event, context) <= 0:
        return {"status": "TIMEOUT", "message": "The request waited too long to start. Run the tile again."}
    # ... run the query with a statement timeout of remaining_ms(event, context) ...
    # If the database cancels it:
    #   return {"status": "TIMEOUT",
    #           "message": f"The query was cancelled at the tile's {budget_s} s limit. Narrow the filters, or run this tile async."}
    # ... write the result to status_context.result_s3_key ...
    return {"status": "SUCCEEDED", "message": "ok"}
```

### A function that ignores the deadline

- **Sync:** StrataBI waits the budget plus 5 seconds, then fails the tile with its own message:
  "Timed out: the module did not answer within 25 s, so StrataBI stopped waiting (the module may
  still be running)...". The status row records `TIMEOUT`. Nothing stops the function: it keeps
  running, and holds one of the account's concurrent Lambda executions, until it finishes or its own
  Lambda timeout ends it. Its late answer is ignored. If the function's own Lambda timeout ends it
  first, the tile says it "reached its own Lambda timeout".
- **Async, with `exec.timeout_seconds`:** a run that has not reported by its deadline plus a grace
  period (60 s) is marked `FAILED` the next time the page checks on it, with a message that starts
  "Timed out". This is a backstop: a Lambda timeout normally reaches the tile sooner through the
  [failure destination](#failure-destinations). If the function finishes later anyway, its final
  report replaces that row, and the tile shows the late result the next time it loads.

## Long-running async work

StrataBI sets no time limit on an async run whose tile does not set `exec.timeout_seconds`. A single
connector query is bounded by Lambda's 15 minutes; longer work belongs in a module's own async logic
(S3 caching, a job service), which core supports without a time limit.

The one rule that applies to every async run is about silence, not run time: a run that has reported
nothing for 15 minutes (`STRATABI_ASYNC_STALE_SECONDS`) is treated as a stopped worker and marked
`FAILED` with "No completion reported within 15 min". A job that runs longer reports progress at
least that often: send `{**status_context, "status": "RUNNING", "message": "40 % done"}` to the status
writer. The tile shows the message while it waits. If a silent job finishes after all, its final
report replaces that row; a progress report does not reopen it.

## Failure destinations

A function invoked async can fail in ways it cannot report itself: Lambda ends it at its timeout,
it runs out of memory, or it crashes before its handler catches the error. Give every function a
tile invokes async a **failure destination**: the status writer. Lambda then sends the status writer
a record of the failed invocation, and the status writer turns it into the run's status:

| What happened | Status | Message on the tile |
| --- | --- | --- |
| Lambda ended the function at its timeout | `TIMEOUT` | "The *module* module timed out: its function reached its Lambda time limit before it reported a result..." |
| The function raised an error or crashed | `FAILED` | "The *module* module stopped with an error before it reported a result..." |
| The event waited in Lambda's queue past its maximum age | `FAILED` | "The *module* module did not start..." |

The message names the module and nothing else: the status writer never copies the event, the error
text or the provider's message into the row. The details stay in the function's CloudWatch logs.

Configure it in the module's OpenTofu with no retries, so the work never runs twice for one call:

```hcl
data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  # The status writer is always named <name_prefix>-status-writer. Core's OpenTofu also outputs
  # its ARN as status_writer_lambda_arn.
  status_writer_arn = "arn:aws:lambda:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:function:${var.name_prefix}-status-writer"
}

resource "aws_lambda_function_event_invoke_config" "fn" {
  for_each               = aws_lambda_function.fn
  function_name          = each.value.function_name
  maximum_retry_attempts = 0

  destination_config {
    on_failure {
      destination = local.status_writer_arn
    }
  }
}
```

Lambda delivers the record using the function's own execution role, so that role needs
`lambda:InvokeFunction` on the status writer. A function that reports its status already has it.

Keep Lambda's default maximum event age unless you have a reason to change it. A function that
handles its own errors (it catches them and reports `FAILED` with a precise message) should return
after reporting, not raise: a raised error also sends a failure record, and if that record reaches
the status writer first, the run's final status is its generic message instead of yours.

## One execution owns the row

A run's status row belongs to the execution that last started it. When a status carries
`status_context.execution_id`, the status writer applies it only if:

- the row was written by the same execution, and
- that execution has not already reached a final status (`SUCCEEDED`, `FAILED`, `CANCELLED`,
  `TIMEOUT`). The one exception is a failure StrataBI recorded as a backstop; the execution's own
  late final report may still replace it, a late `RUNNING` may not.

Anything else is refused: a late report or failure record from an older execution of the run (a ▷
rerun started a newer one), or a second final status from the same execution. The status writer logs
it as `superseded` and answers:

```json
{"ok": true, "applied": false, "reason": "superseded"}
```

A refused report needs no retry and is not an error: a newer execution or a final status owns the
row. Because the function reports with an `Event` invoke, it does not see this answer; it appears in
the status writer's logs.

**`RUNNING` never replaces a final status.** A function reports `RUNNING` when it starts and its
final status when it ends, as two `Event` invokes, and Lambda does not deliver them in order: a
throttled invoke is retried for up to 6 hours. A `RUNNING` (or any other active status) that reaches a
row which already has its final status is late, so the status writer drops it, with or without
`execution_id`. A ▷ rerun is not affected: StrataBI writes the new execution's `RUNNING` row itself,
before it invokes the function.

A status **without** `execution_id` (a function that rebuilds the status instead of echoing
`status_context`, or a run started by an older StrataBI) has only that protection. Its final status is
written as before, with no check, and can replace a newer execution's status. Echo `status_context`
whole to be protected.

### Side effects run once

Turning retries off keeps Lambda from running a call twice after an error, but an `Event` invoke can
still, rarely, be delivered more than once. A function that sends, writes or charges something
should claim the run before acting: for example, a DynamoDB put with
`attribute_not_exists(...)` on a key made from `run_id` and `execution_id`, and act only when the
claim succeeds. A repeated delivery then does nothing a second time. Use `run_id` alone as the key
when a ▷ rerun must not repeat the action either.

## Timeouts

| Setting | Where | Default | Range |
| --- | --- | --- | --- |
| Default for sync tiles | `STRATABI_SYNC_LAMBDA_TIMEOUT` (environment, `.env`) | 25 s | 1–120 s |
| A tile's own | `exec.timeout_seconds` | Sync: the install's default. Async: none (no deadline) | Sync: 1–120 s (a larger value is treated as 120). Async: at least 1 s, no maximum |
| StrataBI's extra wait on a sync call | Fixed | 5 s | |
| Grace after an async run's deadline | Environment `STRATABI_ASYNC_GRACE_SECONDS` | 60 s | |
| Silence before an async run is treated as stopped | Environment `STRATABI_ASYNC_STALE_SECONDS` | 900 s | |

**Why a sync call stops at 120 seconds.** While it waits, a sync call holds one of the web
server's request threads, and the page's request must come back inside the server's and the load
balancer's 300-second limits. 120 seconds, plus the 5-second margin and the time to read the result,
stays well inside them. Work that needs longer belongs in an async tile, where nothing waits. If a
CDN or proxy with a shorter limit sits in front of StrataBI, keep sync tiles under its limit.

## When StrataBI reuses a result

**Async tiles** reuse a run as they always have. A run is identified by the tile, the dashboard, the
browser session, the load mode and, except for `load_once`, the inputs. A call that matches a run
reports that run instead of starting another. `always` tiles start a new run every time, and ▷
starts a new execution of a finished one.

**Sync tiles** follow the same rules, and call the function only when they have to. A sync tile
answers from its last successful result, without calling the function, when all of these hold:

- its `load.mode` is `load_once`, `input` or `interval`;
- nothing explicitly asked for a new result: the call comes from a page load, an input change or a
  tick of the page clock;
- that result was produced for the same tile, dashboard, browser session, inputs and signed-in
  person, and for `interval` tiles within the same `load.interval_ms` period;
- the result can still be read.

Every other call runs the function:

- ▷ (Run), Refresh, and a finished action that re-runs the tiles listing it in `triggered_by`;
- an operation of an embedded app;
- every `manual` tile. A manual tile is an action: it runs when someone asks;
- every `always` tile.

An explicit run replaces the result the next page load reuses. A failed or timed-out result is never
reused.

**Put tiles that change something in `load.mode: "manual"`.** A tile that sends, creates, deletes or
writes must run every time it is asked. A manual tile runs on ▷, or when an input it lists in
`triggered_by` changes, and it never answers from an earlier result. In `load_once` or `input` mode,
the same tile could be answered from cache and its action skipped.

## Common mistakes

| Symptom | Cause | Fix |
| --- | --- | --- |
| "Timed out: the module did not answer within 25 s" | The function ignores the deadline, or the work is too slow for a sync tile | Stop at the deadline and answer `TIMEOUT`, raise `exec.timeout_seconds` (up to 120 s), or make the tile async |
| "Timed out: the function reached its own Lambda timeout" | The function's Lambda timeout is shorter than the tile's budget | Raise the function's timeout above the tile's, and stop at the deadline |
| "...a sync tile (exec.sync) does not wait for background work" | A sync call answered `RUNNING` | Answer `SUCCEEDED` once the result is written, or remove `exec.sync` |
| An async tile stays "running" after the function crashed or timed out | The function has no failure destination | Add the event invoke config above (`on_failure` = the status writer, no retries) |
| "Timed out: no result within N s (the tile's deadline)" | The async run did not report by the deadline the tile set | Report `TIMEOUT` before the deadline, raise or remove `exec.timeout_seconds`, or move longer work into module logic |
| "No completion reported within 15 min" | A long async job reported nothing for 15 minutes | Report `RUNNING` progress at least every 15 minutes |
| A report did not change the tile; the status writer logged `superseded` | A newer execution owns the row (▷ was pressed), or the run already had its final status | Nothing to fix: the newer execution's result is the one shown |
| An older run's late report replaced a newer status | The report did not carry `execution_id` | Report `{**status_context, ...}`, not a status built field by field |
| A sync tile shows the same data after a page reload | The tile reuses its last result for the same inputs | Press Refresh or ▷. A tile that must read on every load can use `load.mode: "always"`, which also re-reads on every tick of the page clock |
| An action ran once, then not again for the same inputs | The action tile is in `load_once` or `input` mode | Use `load.mode: "manual"` |
| "Result not finished: … _manifest.json is missing or not readable" | The function answered `SUCCEEDED` with `result_layout: "prefix"` before writing the manifest, or wrote it elsewhere | Write the manifest last, at `result_s3_key` without its extension, then `/<execution_id>/_manifest.json`, and answer after it |
| "Result refused: the manifest names …" | A part key is outside the execution's folder, not `.parquet`, or listed twice | Write the parts directly in `STEM/<execution_id>/` and list each once |
| "Too large to load: this result needs about N GB…" | Showing the result would take more memory than the StrataBI task has free | Bind fewer columns, filter or aggregate in the query, or give the task more memory ([sizing](result-layouts.md#sizing-the-stratabi-task)) |
