# Where the coding-agent steering comes from

One row per piece of steering in `CLAUDE.md` and `docs/claude/`: its source, what was taken (a
summary, not the text), and whether that source is already public. "In this repo" means it ships
publicly in `stratabi-dev` already; "new" means written for this repo.

## CLAUDE.md

| Section | Source | What was taken | Public? |
|---|---|---|---|
| What this is | README.md, LICENSE.md (SGCL), shaleio.com/docs/stratabi-sdk | what the SDK is; a short may / may not summary of the license (managed or serverless hosting, Platform Features, notices, benchmarks) pointing to `docs/claude/license.md` and LICENSE.md | yes |
| Rules for you, the agent | new | no AWS before section 7 and confirm first; no secrets; background servers on loopback; venv paths; read the guides first; finish with validate, lint, a rendered check | n/a |
| Rules: keep the work in git; stay inside the license | LICENSE.md Articles 5, 8, 10 and 15 (in this repo) | a git repository as the record of use and deployment and of marked modifications; stop before an action that crosses the license and offer the permitted alternative | yes |
| 3. The uPlot custom-block example pointer, and its feature-table row | new | where the example is and that it shows a charting library other than Plotly | n/a |
| 1. Install | README.md, pyproject.toml, runs on Windows and Linux | install from the checkout (venv, uv, pipx), expected test counts, `--check` without AWS, `.env` lookup | yes |
| 2. Quick Demo | README.md ("ForgeWorks demo") | `stratabi demo quick` with expected output | yes |
| 3. Preview, validate, lint | new (the `preview` and `validate` commands were added on this branch); `stratabi lint` from README.md | the authoring loop and its expected output | yes |
| 3. Read the packaged guides | `stratabi/data/docs/design_guide.txt`, `dashboard_digest.txt`, `table_guide.txt`, `llm_contract.txt`, `module_guide.txt`, `gallery/*.json` (in this repo) | a pointer to each (`stratabi design table` added for the table guide) and one paragraph naming the topics the guides cover; nothing restated | yes |
| 3. Choose the pattern: Reuse, Extend, Embed, Externalize | `design_guide.txt` section 0b (in this repo) | a one-paragraph summary pointing to the section; prefer Markdown basic HTML over `raw_html`, a custom block once `raw_html` repeats; name the pattern in one line | yes |
| 3. The HTML rule (2026-11-30 wording) | wording set by the maintainers (2026-11-30), identical to `design_guide.txt` section 0b rule 2 (in this repo); replaces the 2026-11-29 wording | quoted word for word | yes |
| 3. SDK notes on extensions | CHANGELOG.md, "Embedded applications" (in this repo) | Markdown basic HTML and inline `raw_html` render locally (no permissions here); custom blocks and `html_app` need the AWS data plane | yes |
| 3. Rule: Markdown, plain or basic HTML | CHANGELOG.md "Markdown with basic HTML", dashboard schema 1.14.0, `dashboard_digest.txt` (in this repo) | opt in with `"html": "basic"` only where layout helps; the `md-*` class list; no `style`; `data:` images; links; headings from `###`; numbers through a template | yes |
| 3. Rule: a time slider is Plotly's | new; Plotly's public range slider; input wiring as in `design_guide.txt` section 6 (in this repo) | range slider for scrubbing time, `input_range` for values that change the query | yes |
| 3. Time slider details (range-selector colors, pinned range) | new, from benchmark round 1 runs (two agents hit the unreadable buttons; one found the shrinking slider) | two Plotly settings and why | n/a |
| 3. Rule: series the reader must tell apart | new, from benchmark rounds 1 and 2 (task t8 both times); colors from `stratabi/themes/guildmaster.css` (in this repo) | the first two theme series colors look alike; bars plus a line, or one explicit color | yes |
| 3. Note: `card.badge` not drawn by the SDK | new, from benchmark round 2 (task t2), checked in `stratabi/pages/dashboard.py` | say slowness in the title or a note instead | n/a |
| 3. PERMITTED EXECUTION note | `dashboard_digest.txt` (in this repo) | why the digest names a list this CLI does not print; never invent locations | yes |
| 3. Bigger jobs: work in parallel | new | pointer to `docs/claude/workflow.md` | n/a |
| 3. How to tell a dashboard works | new, from this branch's runs | page HTML holds no tile data; trust validate, lint, preview, then rendered tiles | n/a |
| 4. Write a first dashboard | new | an example that validates and lints 100; field basics from shaleio.com/docs/tiles | yes |
| 5. What the renderer does | shaleio.com/docs/blocks, tiles, exec-types, inputs; CHANGELOG.md (large data) | a feature table with where each can be seen (static, mock, AWS) | yes |
| 5. Feature table rows for basic HTML, AG Grid 35.3, custom blocks and `html_app` | CHANGELOG.md, `table_guide.txt` (in this repo) | where each can be seen (static, mock, AWS) | yes |
| 6. Mock S3 | new (`samples/mock-aws/` added on this branch) | in-process moto, `--data`, `--check`, the bundled mock dashboards | n/a |
| 7. Test against AWS | README.md, `infra/README.md`, shaleio.com/docs/stratabi-sdk | StrataCTL and manual OpenTofu paths, `--check --online`, AWS demo, push, teardown | yes |
| Troubleshooting, Repository map | new | symptoms seen in the runs; where things are | n/a |

## docs/claude/

| File | Source | What was taken | Public? |
|---|---|---|---|
| `workflow.md` | new (general practice for a harness with subagents) | plan first with a column contract; data builder, tile writer and contract checker in parallel; merge, then validate, lint, `--check` | n/a |
| `workflow.md`, the pattern per tile in the plan, and the design adjudicator step | new, written from `design_guide.txt` section 0b and its checklist, `table_guide.txt` and `dashboard_digest.txt` (in this repo); not from any internal prompt | a reviewer subagent that sees only the draft and the public guides and rules keep or replace on every non-native tile, with the reason from the HTML rule | yes |
| `local-mocks.md` | new; moto and LocalStack images (public); DuckDB (public); SQL dialect points from `design_guide.txt` section 4b (in this repo) | the mock in Docker with `--endpoint-url`; Athena SQL kept as written and run locally with DuckDB into stand-in tiles; what the local run cannot show | yes |
| `performance.md` | new; settings from CHANGELOG.md, `.env.example` and `stratabi/core/large_data.py` (in this repo) | building a heavy case, measuring with `--check --timings`, a settings table, what to report | yes |
| `performance.md`, "What heavy runs typically show" | new, from benchmark round 1 (task t5's measurements) | six patterns and their fixes, without numbers | n/a |
| `modules.md` | `module_guide.txt` (in this repo); shaleio.com/docs/build-a-module, modules, module-templates | pointers; a table of the seams (tile to function, inputs, result columns, manifest, `llm_context.txt`); a local test loop against the mock | yes |
| `modules.md`, "A custom block example: uPlot" | new, describing `samples/modules/uplot-blocks/` | what each file shows; preview from disk; use in a dashboard; install on AWS; when to choose it (the HTML rule) | n/a |
| `scientific-apps.md` (Example modules) | new; written from `module_guide.txt` section 5b, `llm_contract.txt`, `dashboard_digest.txt` and `docs/result-layouts.md` (in this repo) and from the three sample modules below | the `html_app` bridge (`setParam`, `onParam`, `call`, declared params, `triggered_by`), sync against async tiles, prefix results, `downsample`, the native resampler, the HTML rule; what the local run cannot show | yes |
| `scientific-apps.md` (the cost-forecast row and why it uses an app) and the example list in `CLAUDE.md` | new; written from `samples/modules/cost-forecast/` (in this repo) | what the example is for; the HTML-rule reason for its app | n/a |
| `scientific-apps.md` (the ed-forecast row) and the example list in `CLAUDE.md` | new; written from `samples/modules/ed-forecast/` (in this repo) | what the example is for | n/a |
| `scientific-apps.md` (Lint an html_app module) and the "What this is" application-platform paragraph in `CLAUDE.md` | new; written from `stratabi/core/html_app_lint.py` and its tests (in this repo) and the product positioning on shaleio.com | `stratabi lint <module dir>`, what each rule catches, the exit codes and flags; StrataBI described as an application platform and a BI runtime | yes |
| `scientific-apps.md` (the `frame-policy` and `frame-navigation` rows, `block lint`) | new; written from `stratabi/core/html_app_lint.py` (`frame_findings`, `lint_blocks`) and its tests (in this repo) | what the two frame rules catch and that they run on every block package | yes |
| `license.md` | LICENSE.md (in this repo) | how to answer a license question (may, may not, must, with articles); the AI line (your own coding agent and module calls to AI services are allowed, an AI dashboard builder in StrataBI is a Platform Feature); git practice for Articles 8, 10 and 15; what to stop and check before acting | yes |
| `benchmark/README.md` | new; method only from Shaleio's internal benchmark notes (score against independent checks, report scores only) | eight day-one tasks and a rubric; no text, results or model commentary from the internal notes | method only |
| `benchmark/README.md`, task t9 and the updated rubric | new | a task where Markdown basic HTML is the right answer; the markdown and html checks follow the 2026-11-30 rules | n/a |
| `benchmark/score.py`, basic HTML checks | new; class list from dashboard schema 1.14.0 (in this repo) | only `md-*` classes, no `style`, refused tags or handlers, `data:` images; `raw_html` and `html_app` listed for review | yes |
| `benchmark/score.py` | new; uses this repo's schema and design lint; rubric checks follow `design_guide.txt` (in this repo) | schema errors, lint score, controls / Plotly / Markdown / HTML checks | yes |
| `benchmark/results.md` | new | scores per round and the steering changes between rounds | n/a |

## Sample module

| Path | Source | What was taken | Public? |
|---|---|---|---|
| `samples/modules/uplot-blocks/` | Shaleio's uPlot sample module (synthetic data; uPlot 1.6.32, MIT, with its notice and checksums) | the module as published, without its catalog publish workflow; three lines that referred to that workflow, the module's old location and internal design notes were removed | yes |
| `samples/modules/cost-forecast/` | new, written for this repo (synthetic ledger from a seeded generator; no third-party code) | a financial-projection example: numpy SARIMA, decomposition, log-log driver regression with HAC intervals, scenarios and a backtest in two Lambdas, cross-checked against statsmodels in its tests; a scenario-designer `html_app`; OpenTofu copied from engine-health | n/a |
| `samples/modules/ed-forecast/` | new, written for this repo (synthetic hospital from a seeded generator; no third-party code); `src/edfc/sarima.py` copied unchanged from the cost-forecast example | an emergency-department example: arrivals forecast with SARIMA (weekly season), admissions and a midnight bed census through a length-of-stay model, days over an alert level under surge, bed and length-of-stay scenarios, blind backtests; OpenTofu copied from reservoir-lab | n/a |
| `samples/modules/engine-health/`, `reservoir-lab/`, `vibration-lab/` | Shaleio's demonstration modules (synthetic data; Three.js r170, MIT, with its notice) | the modules as built, with their physics and maths; deploy scripts, release-staging scripts, sandbox-expiry tofu variables and media removed; local runs added or adjusted (a stand-in page for reservoir-lab, 4.1 M samples by default for vibration-lab) | yes |

## Consulted, nothing taken

- Shaleio's internal benchmark notes (not in this repo): read for the benchmarking method (above);
  no text, numbers or per-model findings were copied.
- Not used: Shaleio's internal assistant material (skills, prompts, design rules, the knowledge
  corpus), and any model-specific tuning, model routing, tool definitions or orchestration prompts.

## Code on this branch (tools, not steering)

`stratabi validate` (dashboards and module manifests), `stratabi preview`, `stratabi design table`, `samples/mock-aws/serve.py`
(`--data`, `--check`, `--timings`, `--endpoint-url`), the mock dashboards, the UTF-8 fixes, and tests.
