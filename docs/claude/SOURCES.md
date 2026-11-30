# Where the coding-agent steering comes from

One row per piece of steering in `CLAUDE.md` and `docs/claude/`: its source, what was taken (a
summary, not the text), and whether that source is already public. "In this repo" means it ships
publicly in `stratabi-dev` already; "new" means written for this repo.

## CLAUDE.md

| Section | Source | What was taken | Public? |
|---|---|---|---|
| What this is | README.md, LICENSE.md (SGCL), shaleio.com/docs/developer-edition | what the edition is; a short summary of the license terms, pointing to LICENSE.md | yes |
| Rules for you, the agent | new | no AWS before section 7 and confirm first; no secrets; background servers on loopback; venv paths; read the guides first; finish with validate, lint, a rendered check | n/a |
| 1. Install | README.md, pyproject.toml, runs on Windows and Linux | install from the checkout (venv, uv, pipx), expected test counts, `--check` without AWS, `.env` lookup | yes |
| 2. Quick Demo | README.md ("ForgeWorks demo") | `stratabi demo quick` with expected output | yes |
| 3. Preview, validate, lint | new (the `preview` and `validate` commands were added on this branch); `stratabi lint` from README.md | the authoring loop and its expected output | yes |
| 3. Read the packaged guides | `stratabi/data/docs/design_guide.txt`, `dashboard_digest.txt`, `llm_contract.txt`, `module_guide.txt`, `gallery/*.json` (in this repo) | a pointer to each and one paragraph naming the topics the design guide covers; nothing restated | yes |
| 3. Rule: existing blocks before `raw_html` | new; wording decided by Alex (2026-11-29); related: shaleio.com/docs/blocks (raw_html warning) | `raw_html` only when no existing block reaches parity or the developer overrides, and say which | yes |
| 3. Rule: clean Markdown | new | no HTML tags, start at `###` under a tile title, numbers from data through `template` | n/a |
| 3. Rule: a time slider is Plotly's | new; Plotly's public range slider; input wiring as in `design_guide.txt` section 6 (in this repo) | range slider for scrubbing time, `input_range` for values that change the query | yes |
| 3. Time slider details (range-selector colors, pinned range) | new, from benchmark round 1 runs (two agents hit the unreadable buttons; one found the shrinking slider) | two Plotly settings and why | n/a |
| 3. Rule: series the reader must tell apart | new, from benchmark rounds 1 and 2 (task t8 both times); colors from `stratabi/themes/guildmaster.css` (in this repo) | the first two theme series colors look alike; bars plus a line, or one explicit color | yes |
| 3. Note: `card.badge` not drawn by this edition | new, from benchmark round 2 (task t2), checked in `stratabi/pages/dashboard.py` | say slowness in the title or a note instead | n/a |
| 3. PERMITTED EXECUTION note | `dashboard_digest.txt` (in this repo) | why the digest names a list this CLI does not print; never invent locations | yes |
| 3. Bigger jobs: work in parallel | new | pointer to `docs/claude/workflow.md` | n/a |
| 3. How to tell a dashboard works | new, from this branch's runs | page HTML holds no tile data; trust validate, lint, preview, then rendered tiles | n/a |
| 4. Write a first dashboard | new | an example that validates and lints 100; field basics from shaleio.com/docs/tiles | yes |
| 5. What the renderer does | shaleio.com/docs/blocks, tiles, exec-types, inputs; CHANGELOG.md (large data) | a feature table with where each can be seen (static, mock, AWS) | yes |
| 6. Mock S3 | new (`samples/mock-aws/` added on this branch) | in-process moto, `--data`, `--check`, the bundled mock dashboards | n/a |
| 7. Test against AWS | README.md, `infra/README.md`, shaleio.com/docs/developer-edition | StrataCTL and manual OpenTofu paths, `--check --online`, AWS demo, push, teardown | yes |
| Troubleshooting, Repository map | new | symptoms seen in the runs; where things are | n/a |

## docs/claude/

| File | Source | What was taken | Public? |
|---|---|---|---|
| `workflow.md` | new (general practice for a harness with subagents) | plan first with a column contract; data builder, tile writer and contract checker in parallel; merge, then validate, lint, `--check` | n/a |
| `local-mocks.md` | new; moto and LocalStack images (public); DuckDB (public); SQL dialect points from `design_guide.txt` section 4b (in this repo) | the mock in Docker with `--endpoint-url`; Athena SQL kept as written and run locally with DuckDB into stand-in tiles; what the local run cannot show | yes |
| `performance.md` | new; settings from CHANGELOG.md, `.env.example` and `stratabi/core/large_data.py` (in this repo) | building a heavy case, measuring with `--check --timings`, a settings table, what to report | yes |
| `performance.md`, "What heavy runs typically show" | new, from benchmark round 1 (task t5's measurements) | six patterns and their fixes, without numbers | n/a |
| `modules.md` | `module_guide.txt` (in this repo); shaleio.com/docs/build-a-module, modules, module-templates | pointers; a table of the seams (tile to function, inputs, result columns, manifest, `llm_context.txt`); a local test loop against the mock | yes |
| `benchmark/README.md` | new; method only from Shaleio's internal benchmark notes (score against independent checks, report scores only) | eight day-one tasks and a rubric; no text, results or model commentary from the internal notes | method only |
| `benchmark/score.py` | new; uses this repo's schema and design lint; rubric checks follow `design_guide.txt` (in this repo) | schema errors, lint score, controls / Plotly / Markdown / HTML checks | yes |
| `benchmark/results.md` | new | scores per round and the steering changes between rounds | n/a |

## Consulted, nothing taken

- `stratadev/docs/benchmarks-2026-11.md`, `stratadev/docs/agent-lifecycle-testing.md`: read for the
  benchmarking method (above); no text, numbers or per-model findings were copied.
- Not used: `stratadev/docs/assistant.md`, `stratadev/ide/extension/assistant/skills.js`, the
  stratadev `design_lint.py` / `design.py`, the Guildmaster Archive corpus, and any model-specific
  tuning, model routing, tool definitions or orchestration prompts.

## Code on this branch (tools, not steering)

`stratabi validate` (dashboards and module manifests), `stratabi preview`, `samples/mock-aws/serve.py`
(`--data`, `--check`, `--timings`, `--endpoint-url`), the mock dashboards, the UTF-8 fixes, and tests.
