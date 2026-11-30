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
