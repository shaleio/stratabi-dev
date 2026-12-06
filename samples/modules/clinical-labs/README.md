# Example module: Clinical Labs, messy lab results and a page that shows nothing was dropped

A StrataBI module with **synthetic data only**. It generates about 2,000 patients (ids such as `P000306`, an age
band, sex, department and clinic; no names, no addresses, no dates of birth) with about five years of results for
ten common tests, then injects the mess real lab feeds carry, at known rates, and keeps the ground truth. A pure
Python harmoniser reads every row into a canonical test, value and unit, with a per-row flag naming what was done.
Module id `clinical_labs`, type `multi_page_app`, native blocks only (no HTML extension). The patient picker
lists the 40 patients whose records carry the most kinds of flag (and the two the walkthrough below opens); any
patient opens with `?patient=<id>`. A picker of all 2,000 would be 4,000 text values, and a deployment that
screens page text through StrataIndex screens at most 400 and withholds the rest.

The rule it demonstrates: **never drop a row silently.** A value that cannot be read safely becomes NULL with its
reason on that row; the raw value is always kept. The Data quality page shows `0 rows dropped`.

```
src/labs/labdefs.py     the ten tests: LOINC, units and conversions, reference ranges, flag catalogue
src/labs/synth.py       seeded generator: patients, visits, true values, injected mess, ground truth
src/labs/harmonise.py   the parser and harmoniser (pure Python, no I/O)
src/labs/cohort.py      aggregates and small-cell suppression (pure Python)
src/labs/handler.py     three Lambda entry points (trend, quality, cohort); the only file that uses pandas
scripts/make_feed.py    writes the raw feed as feed.csv.gz (a build product, git-ignored)
build.py                writes module.json and local-pages/clinical_labs_*.json
run_local.py            runs every tile on an in-memory S3 (moto); --check, or serve
tests/                  66 tests, including the ground-truth recovery (also run by tests/test_clinical_labs_module.py)
tofu/, stratabi-module.json, install.schema.json, scripts/build.sh   packaging for an AWS install
llm_context.txt         how a dashboard or your coding agent uses the module
```

## The ten tests and their LOINC codes

Each code was checked against the NLM Clinical Tables LOINC search (loinc.org itself returned 403 to the tool used):
glucose 2345-7 (mass) and 14749-6 (moles), HbA1c 4548-4 and 17856-6 (HPLC), creatinine 2160-0 and 14682-9, eGFR
98979-8 (CKD-EPI 2021) and 62238-1 (CKD-EPI), potassium 2823-3, sodium 2951-2, hemoglobin 718-7, LDL 13457-7
(calculated) and 2089-1, TSH 3016-3, ALT 1742-6. The feed uses LOINC for about two thirds of rows, local codes
(`GLU`, `GLUC`, `CREAT`...) for 29% and a description only for 6%. The module does not use the IFCC-specific HbA1c
code 59261-8: its name was confirmed but not its reported unit.

## Injected mess (measured on the 78,112 rows)

| Mess | Rate | What the harmoniser does |
|---|---|---|
| local codes (`GLU`) beside LOINC | 29.4% | maps the code, flag `local_code`; no code at all (5.7%): from the description, `desc_mapped` |
| unknown test (`ZZ99`, send-out) | 0.6% | `unknown_test`, no value read, raw kept |
| mixed units (glucose mg/dL and mmol/L, creatinine mg/dL and µmol/L, HbA1c % and mmol/mol IFCC, also hemoglobin and LDL) | 12.5% | converts, `converted_unit` (against the unit system you pick) |
| decimal comma `5,4` | 2.0% | `decimal_comma`; `1,234` is ambiguous (1234 or 1.234) and is not guessed |
| unit pasted into the value `5.4 mmol/L` | 2.8% | splits it, `unit_in_value` |
| unit missing | 2.4% | assumed only if just one unit is plausible (`unit_inferred`), else NULL `unit_missing` |
| SI number under a US label | 0.04% | impossible in that unit: NULL `implausible_value` |
| censored `<0.2`, `>1000`, `>=600`, `≥600` | 0.9% | value is the bound, `is_censored`, operator and bound kept |
| text: `HEMOLYZED`, `QNS`, `see comment`, `pending` | 3.5% | NULL with `text_hemolyzed`, `text_qns`, `text_comment`, `text_pending` |
| corrections that supersede finals | 1.1% | the final gets `superseded`, the correction `correction` |
| exact duplicates | 1.4% | later copies get `duplicate` |
| timestamps with no timezone, two sites | 97% | `tz_assumed`: NORTH is US Eastern, WEST is US Pacific, over five clock changes |
| local time that never happens / happens twice | 0.7% / 0.3% | `dst_gap` (read as standard time), `dst_ambiguous` (first occurrence assumed) |
| unreadable timestamp | 0.3% | `bad_timestamp`: the row keeps its value but has no date |

The ground truth is in the generator (`gen_patient` returns it). The tests check that every readable value comes
back within the precision the lab printed, that every NULL has a reason, that nothing readable is lost, that an
ambiguity is never guessed, that every injected kind is named on its row, and that the UTC time matches the
`zoneinfo` database outside the two ambiguous hours.

## Pages (and what is in them)

Widgets: patient picker, test picker, date range, unit system (US conventional or SI), and a flagged-rows toggle
(include, hide, only).

1. **Patient lab trend.** The reference band, results as dots, flagged results as amber diamonds and censored
   results as open triangles; superseded and duplicate rows are not plotted but are in the table. The table shows the
   raw value and unit next to the canonical one and what was done. Three tiles.
2. **Data quality.** "What we couldn't read, and why": rows by reason and by site, the share of each month's rows by
   reason group, and sample rows from raw to canonical (pick a reason). Four tiles.
3. **Cohort summary.** The share of patients whose latest result is out of range, by department and age band.
   Three tiles.

Each page opens with a Synthetic data badge and ends with a synthetic note.

## Run it locally (no AWS)

```bash
pip install "moto[server]>=5"           # from the repository root, with the venv active
python samples/modules/clinical-labs/run_local.py --check   # runs each tile's Lambda, renders every tile
python samples/modules/clinical-labs/run_local.py           # serves http://127.0.0.1:8056/dashboard/clinical_labs_trend
```

Add `--port N` and `--s3-port N` when 8056 or 5068 is taken. The default run is **live**: it registers the module
against the mock and calls the three functions in process, so changing a control re-runs the tiles. The first
quality or cohort tile takes about 3 s (it harmonises the 78,000 rows once per process); the rest follow in about a
second. `--static` serves the cache stand-ins in `local-pages/` for the default inputs only. The pages are
`clinical_labs_trend`, `clinical_labs_quality` and `clinical_labs_cohort`. What the local run cannot show: a real
`exec.type: lambda` call, the module tabs, IAM and the registry; those need the AWS data plane (CLAUDE.md section 7).

Checks: `stratabi validate samples/modules/clinical-labs/module.json samples/modules/clinical-labs/local-pages`,
`stratabi lint samples/modules/clinical-labs` (0 errors, 0 warnings; two info notes about the text columns that hold
raw values), `python -m pytest samples/modules/clinical-labs/tests`.

## Hardening

- **Synthetic data only.** The generator is seeded and makes only ids, an age band, sex, department and clinic. No
  name, address or date of birth exists in any file or result. Replace the feed with real data and everything below
  becomes a real obligation.
- **Suppression is server-side.** `cohort.py` turns a count of 1 to 10 into the label `<11` (the CMS cell-size rule)
  before any frame is built, withholds the share, and adds complementary suppression: if one cell in a row or column
  is hidden the smallest other non-zero cell goes too (or the margin is hidden), so it cannot be subtracted from a
  total; the in-range remainder of a shown cell is protected as well. The tile result in S3 holds labels, never the
  small number. The Data quality counts use the same rule. Limit: one grid and its margins are protected as a set;
  publishing another cut of the same people (say by site) would need the same treatment. The patient page is by
  design a view of one id; on real data it is the page to restrict.
- **Access by department.** This module does not restrict by department, and Dev Edition has no sign-in. What
  StrataBI provides to a module is the identity in each call: `actor` and `actor_verified` in the tile event and its
  `status_context` (trust `actor` only when `actor_verified` is true), and sign-in, RBAC and module access are Enterprise
  features (`docs/claude/license.md`), not part of Dev. A deployment that needs department scoping would add code in
  the Lambda that maps a verified actor to departments; nothing in this module or the docs does that for you.
- **Audit.** Each tile run is a recorded run with a run id and status (the page's Status button shows them). The
  Lambda logs one line per call to its own CloudWatch log group (30 days in `tofu/`): the tile id, the run id and the
  time, never an input. Who asked is in the event as above; a verified actor is only available with sign-in.
- **Identifiers out of URLs, logs and errors.** Inputs reach the function in the event body, are validated
  (`P` and six digits, a known test, a date) and fall back to defaults; they are never logged. An unknown patient
  answers "That patient is not in this data set" without repeating the id, and other errors name only the exception type.
  There is a test for this (`test_handler_frames_and_error_hygiene`).
- **Finding: page inputs and the URL (Dev Edition 1.9.7).** The runtime does not write input values into the URL:
  nothing sets the location's search part, and the only history call is the app bridge's `navigate()`, which takes a
  StrataBI path. The page path holds only the dashboard name. The runtime does read `?input_id=value` on load as an
  initial value for any declared input (`_url_input_values` in `stratabi/pages/dashboard.py`), so a link such as
  `...?patient=P000306` works. If someone builds or shares such a link, the id lands in browser history, server
  access logs and referrers. Do not publish deep links that carry patient ids; a real deployment should keep ids
  out of any shared link. I did not change the runtime.

## Deploy with OpenTofu (your own AWS account)

As in `../reservoir-lab/README.md`: `PYTHON=python bash scripts/build.sh` (it also writes the feed), then `tofu init`,
`plan` and `apply` in `tofu/` against a Developer Edition data plane. Offline: `tofu init -backend=false && tofu
validate && tofu test`. Each role may write its logs and tile results, nothing else; there is no data store, network
or secret. The registry row carries `module.json` (about 110 KB compact, mostly the 2,000-patient picker). Confirm the
account first; this creates billable resources.

## 30-second talk track (website or LinkedIn)

"Real lab data is messy. Glucose in mg/dL from one site and mmol/L from another. Five-point-four with a comma.
Hemolyzed, QNS, pending. Less-than-point-two. Corrections that replace finals. Timestamps with no timezone, across a
clock change. We built the parser for it in StrataBI, on synthetic patients. Every row comes out with its raw value,
a canonical value, and a flag that says what we did. If we can't read it safely it is NULL with the reason, never
guessed, never dropped. The data quality page says it: zero rows dropped. And the cohort page applies the
cell-size rule inside the function, so a count under eleven never leaves it. All synthetic. Healthcare data is
hard; the platform should be honest about it."

## What to click (for a Playwright recording)

Start at `http://127.0.0.1:8056/dashboard/clinical_labs_trend` and wait about 2 s for the tiles.

1. Patient lab trend (default P000306, glucose): point at the reference band, an amber diamond, hover it for what was
   done. Scroll to the table: a row with raw `5.8 MMOL/L` next to canonical `104 mg/dL`.
2. Click the **SI** radio: the unit changes, the band moves. Back to **US conventional**.
3. Click **Only flagged rows**, then **Hide flagged rows**, then **Include flagged rows**.
4. Open the **Test** dropdown, pick **HbA1c**, then **Creatinine** (mg/dL against µmol/L in the raw columns).
5. Open the **Patient** dropdown, type `P002421` and pick it (it has a hemolyzed result and a censored one).
6. Click **Data quality** in the Pages line. Wait for the tiles (about 3 s the first time). Point at `0 rows dropped`.
7. Hover the longest bars in the reasons chart; read `unit missing` and `implausible value`.
8. In **Sample rows with this reason** pick `decimal comma`, then `text hemolyzed`; scroll the sample table.
9. Click **Cohort summary**. Point at the heatmap: most cells show a share, a few say `<11`. Change **Test** to
   HbA1c to show more suppression.
10. Scroll to the table: the same counts with `<11` and no number behind it.

## Steering text proposed for the repository docs (not applied)

For `docs/claude/scientific-apps.md`, the table of examples: "`clinical-labs/` | messy healthcare lab results parsed
and harmonised per row in pure Python, a `multi_page_app` of native tiles, small-cell suppression inside the Lambda, a
ground-truth test of the parser". For `CLAUDE.md`, the list of Example modules: add `clinical-labs`.
