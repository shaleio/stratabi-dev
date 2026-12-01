# Benchmark results

Each task ran in a fresh agent with only CLAUDE.md, the task text, its folder and its ports
(`README.md`). Scores are from `score.py` and the task checks, not from the agents' reports. Every
dashboard a task wrote is scored (deliverables and local stand-ins alike); a cell shows the worst
of them.

## Round 1 (2026-11-29, steering at 465f5d5)

| Task | Dashboards | Schema errors | Lint | Lint err/warn | Controls | Plotly | Markdown | HTML | Task check |
|---|---|---|---|---|---|---|---|---|---|
| t1 KPI explorer with controls | 3 | 0 | 100 | 0/0 | pass | pass | pass | pass | pass |
| t2 time slider | 1 | 0 | 100 | 0/0 | n/a | pass | pass | pass | pass |
| t3 Markdown narrative | 1 | 0 | 100 | 0/0 | n/a | pass | pass | pass | pass |
| t4 Docker, Athena-style | 2 | 0 | 100 | 0/0 | n/a | pass | pass | pass | pass |
| t5 performance test | 2 | 0 | 100 | 0/0 | n/a | pass | pass | pass | pass (1) |
| t6 module stub | 3 + manifest | 0 | 100 | 0/0 | pass | pass | pass | pass | pass |
| t7 status board | 1 | 0 | 100 | 0/0 | n/a | pass | pass | pass | pass |
| t8 support lead | 1 | 0 | 100 | 0/0 | n/a | pass | pass | pass | pass |

(1) The report's content was complete; the benchmark harness does not let its agents write `.md`
report files, so it came back in the agent's message.

Changes after round 1:

- `serve.py --check` lists Athena and Lambda tiles as skipped (they need AWS) instead of failing
  them, and `--timings` includes serializing what the page sends.
- CLAUDE.md, time slider: give range-selector buttons a background (unreadable on the dark theme
  otherwise) and pin a downsampled chart's range slider to the whole period.
- `performance.md`: what heavy runs show and the fix for each (grouping many long series,
  histograms of raw rows, a table's row cap keeping the first rows, transforms after the read, the
  per-trace downsampling threshold, projection on parquet only).

## Round 2 (2026-11-29, steering at 4d13dd0; the tasks the round-1 changes touch)

| Task | Dashboards | Schema errors | Lint | Lint err/warn | Controls | Plotly | Markdown | HTML | Task check |
|---|---|---|---|---|---|---|---|---|---|
| t1 KPI explorer with controls | 2 | 0 | 100 | 0/0 | pass | pass | pass | pass | pass (Athena tiles listed as skipped by `--check`, stand-in 10/10) |
| t2 time slider | 1 | 0 | 100 | 0/0 | n/a | pass | pass | pass | pass (pinned slider and readable buttons, unprompted) |
| t5 performance test | 2 | 0 | 100 | 0/0 | n/a | pass | pass | pass | pass (1) |
| t8 support lead | 1 | 0 | 100 | 0/0 | n/a | pass | pass | pass | pass |

(1) As in round 1, the report came back in the agent's message.

Changes after round 2:

- CLAUDE.md: `card.badge` is accepted by the schema but not drawn by this edition, so slowness goes
  in the title or a note (the feature table, `performance.md` and a mock sample no longer use it).
- CLAUDE.md: a rule for series that must be told apart (the default dark theme's first two series
  colors look alike; both t8 runs hit it).
- `performance.md`: a table sends only its plain `column_defs` fields from a parquet result (the
  round-1 wording said every column; t5 measured otherwise).

Scores held across both rounds: every dashboard written in 12 runs validated with 0 schema errors,
linted 100 with no errors or warnings, and passed the controls, Plotly, Markdown and HTML checks; no
run used a `raw_html` block.

## Round 3 (2026-11-30, steering at 6e3ae1e; the 2026-11-30 composition rules)

The HTML-tempting task and a new task where Markdown basic HTML is the right answer.

| Task | Dashboards | Schema errors | Lint | Lint err/warn | Controls | Plotly | Markdown | HTML | Task check |
|---|---|---|---|---|---|---|---|---|---|
| t7 status board | 1 | 0 | 100 | 0/0 | n/a | pass | pass | pass (all native: table with status colors and in-cell bars, Plotly) | pass |
| t9 weekly brief | 1 | 0 | 99 (1) | 0/0 | n/a | n/a | pass | pass (Markdown basic HTML: `md-cols-2`, `md-callout-warn`, `md-badge`) | pass (late-order count through a `template`) |

(1) One polish note: no intro tile above it, on a task that asked for a single tile.

No steering changes after round 3.
