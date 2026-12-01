# Working in parallel with subagents

You run in a harness that can start subagents. Use them for any dashboard of more than a handful of
tiles, a module with pages, or a performance test: the work splits cleanly by role, and the
roles check each other.

## 1. Plan alone, first

Before starting anyone, write the plan yourself, in a scratch file the subagents can read:

- the page skeleton from `stratabi design guide` (Explorer or Monitor), row by row with widths;
- every tile: `id`, title, block type, and the **columns it binds** (`@month`, `{revenue:,.0f}`,
  `column_defs` fields), with names and types;
- the inputs: `input_id`, default value, and which tiles they drive;
- every tile's pattern (design guide, section 0b): Reuse, unless you can say in one line why a
  native block cannot reach parity or what the extension adds for the reader;
- where each tile's data comes from: a file in `my-data/`, a DuckDB query, an Athena table, a
  module function.

The column list is the contract between the roles. Agree it before anyone writes, and do not
change it mid-way without telling every role.

## 2. Fan out in one message

Start the independent roles together. Give each the plan file's path, the guide sections it
needs and the exact files it owns; one writer per file.

| Role | Owns | Returns |
|---|---|---|
| **Data builder** | `my-data/` (or `sql/` + the local runner of `local-mocks.md`) | one file per tile with exactly the planned columns, row counts, and anything that differs from the plan |
| **Tile writer** (one per row, or per page) | its tiles' JSON, in a fragment file | the fragment; tiles follow the design guide and the CLAUDE.md block rules |
| **Contract checker** | nothing (reads only) | `stratabi validate`, `stratabi lint`, `serve.py --check` results with paths and fixes, and plan columns missing from the data |

For a module, add a **handler writer** (`src/<function_id>/`, tests for `build()`) and a
**manifest writer** (`module.json`, `llm_context.txt`); pages are tile-writer work.

Subagents start with no context: each brief says the goal, the plan path, which CLAUDE.md sections
and `stratabi design ...` outputs to read, the files it may write, the ports it may use (servers
collide otherwise), and what to report. Ask for findings, not narration.

## 3. Merge, adjudicate, check

1. Assemble the fragments into one dashboard file yourself.
2. **Design adjudicator (suggested).** Start one more subagent that sees only the assembled draft,
   the plan file and the public guides (`stratabi design guide`, its section 0b and checklist;
   `stratabi design table`; `stratabi design digest`), not your reasoning, so it judges the result
   rather than the intent. Ask it to rule on every tile that is not native (Markdown with
   `"html": "basic"`, `raw_html`, a custom block, an `html_app`): **keep** with the reason from the
   HTML rule (no native parity, a view or interaction the reader gains from, or the developer's
   explicit override), or **replace** with the native block and config that reaches parity (a
   table with `cellClassRules` instead of an HTML table, a Plotly indicator instead of a drawn
   gauge, plain Markdown where the HTML only restyles). Ask it also to flag native tiles that miss
   what the guide asks for: inputs not wired, numbers typed in, unformatted columns. It edits
   nothing and returns one line per tile. Apply its rulings, or tell the developer where you
   disagree and why.
3. Run the checker (or the commands yourself): `stratabi validate` without errors, `stratabi lint`
   without warnings, and `serve.py --check` (or a browser) with every tile `ok`.
4. Send each failure back to the role that owns the file, with the exact message. Repeat until all
   three pass.

Report to the developer what each check showed, the pattern of every non-native tile with its
one-line reason, and what you could not check (Athena SQL, installed custom blocks, `html_app`
modules and deployed Lambdas can only run in section 7 of CLAUDE.md).

## When not to split

A single tile, a fix to one file, or a question about the schema: do it yourself. Subagents pay
for their own context; spend them where roles really run side by side. The adjudicator is worth
its cost whenever a draft has a non-native tile, even a small one.
