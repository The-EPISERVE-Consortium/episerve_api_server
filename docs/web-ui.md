# Web interface

The landing page is served at `/`. The NiceGUI entry point `/ui` redirects to `/ui/datasets`.

| Page | URL | What it shows |
|---|---|---|
| Datasets | `/ui/datasets` | processed datasets, previews and DOIP links |
| Models | `/ui/models` | registered forecast models |
| Model Runs | `/ui/model-runs` | all runs with status and provenance |
| Trigger | `/ui/trigger` | select a dataset and a model and start a run |
| Run Workflow | `/ui/run_workflow/1` | five steps: dataset, transformation, model, configuration, review |
| Benchmarks | `/ui/benchmarks` | the benchmarks; designing and managing drafts |
| Benchmark | `/ui/benchmarks/{id}` | one benchmark: overview, data, leaderboard |
| AI Blackboard | `/ui/blackboard` | task monitoring and routing controls |
| Logs | `/ui/logs` | process log entries, filtered by severity; for every logged-in user |

Every page except the AI blackboard, the logs and the login page shows a gray **API box** under the top
bar with the `curl` command for what the page shows (`/datasets`, `/models`, `/model-runs`,
`/benchmarks`, `/benchmarks/{id}/leaderboard`; the run workflow pages show `POST /model-runs`).
Its copy button adds the bearer token.

## Dataset previews

The `/ui/datasets` preview uses column selection, filtering, sorting and server-side pagination
instead of executable SQL. The server resolves the selected dataset from its own catalog
records.

- **Add filter** and **Remove filter** combine up to 20 conditions with AND; **Apply** applies
  them. Pagination keeps the applied conditions until you apply changes. Selecting another
  dataset resets the filters.
- The server downloads the Parquet file only from the configured DOIP service's retrieve path;
  redirects are rejected.
- Downloads and decoded samples are each limited to 64 MiB. Queries cover the first 50,000 rows,
  with a visible notice when the source has more.
- Query connections have external access and automatic extension installation and loading
  turned off.

Files hosted elsewhere or above these limits keep their download links but cannot be previewed.

## Model run previews

Model run previews use the same restricted DOIP downloads and generated Parquet queries:

- metadata downloads are capped at 1 MiB, each run previews at most 20 files, and **Max rows**
  accepts 1–500 rows;
- CSV/TSV previews request at most 4 MiB and reject larger answers even if the gateway ignores
  that request;
- all preview downloads reject redirects and unapproved destinations.

Saved input files take priority over original input references. If there are no saved inputs,
original inputs are labelled as untransformed data. Recorded transformation SQL is shown as
provenance only; previews never execute it.

The input and forecast chart of a run is described in
[Input and forecast previews](forecast-preview.md).

## Benchmark pages

**`/ui/benchmarks`** shows the final benchmarks as cards; the whole card links to the
benchmark's overview. A card shows the name, the description (or a sentence generated from the
definition), `Dataset · target · filter`, and in a dark block on the right the date it was
finalized and the number of runs. A strip below has the test window and input range, the best
entry (by interval score, or by MAE if none has one), the data commit and a link to the
leaderboard. Users with the right `benchmarks` also get the draft list, the designer (create,
edit, check, finalize), **Copy as draft** and **Retire**. A draft row shows its QID or that the
draft is private, with **Publish draft** for a private draft and **Delete draft**.

**`/ui/benchmarks/{id}`** shows one benchmark in three tabs: `?tab=overview` (default),
`?tab=data` and `?tab=leaderboard`. The former tab names `get-started`, `evaluation` and `run`
open the tab that now holds their content, and the old `/ui/leaderboard[?benchmark=N]`
redirects here.

- **Overview**: the description (or a sentence generated from the definition) and a small
  table with the series, the forecast horizon and the number of runs. An admin can always edit
  the description (pencil button).
- **Data**: where the data comes from and how it was generated:
    - *The two data files*: what a row is, the columns with their roles, rows, date range,
      SHA-256, the DOIP download link and a link to the catalog entry of each;
    - *How the files are generated*: the pinned data commit; a *Sources and filters* table (one
      row per dataset: catalog link, file at the pinned version, filters, date column, columns
      taken); a *Time windows* table; a *Rules* note (casting, text comparison of filters,
      inclusive windows, one row per date); with covariates a *Merge* table; and a collapsed
      **Show code to reproduce both files** (a Python script with DuckDB and pandas that
      re-creates the two Parquet files from the sources).

    This text is generated from the definition by `app/benchmarks/recipe.py` when the benchmark
    is finalized and kept in the manifest, so it stays as it was. A description stored in an
    earlier format is regenerated when shown. A test runs the script and compares the files with
    the builder.
- **Leaderboard**: the best entry, rank-by (default MAE), a show-all-runs switch (off: only the
  top 3 runs of the current ranking and filters), a search box (model, run QID or parameter),
  model and minimum-history filters, and a sortable, paginated table: run QID, date, parameters,
  history, the four metrics and the scored count, with a tooltip explaining each column. A model
  whose name contains `baseline` carries a *baseline* badge. Clicking a row opens that run in a
  new window (`/ui/benchmarks/{id}/runs/{run_qid}`, also a shareable link) with the chart, the
  per-date table and the data pin.

    Users with the right `benchmarks` also see **Potential candidates for this leaderboard**: the
    finished runs that fit the benchmark but are not on it yet, with a checkbox per row,
    **Select all** and **Add selected**. The runs are scored and stored one after the other;
    refused ones are listed with the reason. The *Evaluation criteria* (each metric with its
    definition and direction) close the tab.

## How the code is organised

`app/ui/pages.py` only registers routes. Feature modules own their page builders and event
handlers: `auth_pages.py`, `datasets_page.py`, `models_page.py`, `model_runs_page.py`,
`blackboard_page.py`, `logs_page.py`, `trigger_page.py`, `benchmarks_page.py` and `leaderboard_page.py`. The
five-step run workflow lives in `app/ui/workflow/`, with separate modules for routes, session
state and shared workflow components. Business rules and backend access stay in the
benchmark, leaderboard, preview and client modules.

- Shared navigation belongs in `app/ui/layout.py`; reusable API hints and messages in
  `app/ui/components/`. Feature modules import those helpers directly rather than the page
  registrar.
- Session identity and permission checks belong in `app/ui/session.py`.
- `app/ui/theme.py` defines the design tokens and loads `app/static/css/theme.css` and the
  separate login stylesheet `auth.css`. Use the shared `epi-*` classes for recurring looks
  (page padding, titles, navigation, search fields, table containers, workflow panels), utility
  classes for local arrangement, and NiceGUI/Quasar properties for component behaviour. Scope
  application shell styles to pages with `.epi-header`; the login screens have their own
  layout.
- The look: beige page background, the content in a white card with rounded corners, the
  footer in the same beige, a blue accent (`ACCENT`) for links, tabs, buttons and the active
  menu item, navy for the other menu items. The colours are constants at the top of
  `app/ui/theme.py`.
- Document new functions with Google-style docstrings.
