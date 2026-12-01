# episerve_api_server

FastAPI + NiceGUI server that is the primary user-facing entry point to the EPISERVE platform. Exposes a REST API and a web UI for browsing datasets, listing models, and triggering model runs.

GitHub: `https://github.com/The-EPISERVE-Consortium/episerve_api_server`  
Production: `https://api.episerve.zib.de`  
Interactive API docs: `https://api.episerve.zib.de/docs`

## Endpoints

The dataset, model and model-run GET endpoints read from CKAN. `POST /model-runs` triggers a Prefect flow run.

`GET /models` returns, besides image, tag and links, the sections of each model's model card (spec
`model-card` v1 of [`episerve_specs`](https://github.com/The-EPISERVE-Consortium/episerve_specs), stored in
CKAN by the sync flow): `task`, `parameters` (the JSON Schema of `config.json`), `inputs`, `outputs`,
`resources`, `documentation` (each `null` when the card has none), and the card's validation: `card_valid`
(`null` = not checked) and `card_issues`.

`POST /model-runs` first checks `config` against the model's `parameters` with
`episerve_specs.check_model_config` (types, bounds, `enum`, required parameters, unknown keys when the card
forbids them; a `null` value fails its type) and answers `422` with every violation, before any Prefect flow
run is created. A model the catalog does not know, a model without parameters in its card, or an unavailable
catalog, is not blocked: the model container checks its config itself.
The UI run workflow (step 5) applies the same check. A run is registered in the catalog when it ends, so a
run that failed inside the model container (for example on its own config check) is listed with status `failed`;
only `success` runs can be added to a benchmark.

### Pinned model images

`POST /model-runs` accepts an optional `model_digest` (`sha256:` followed by
64 lowercase hex digits), or an embedded digest in `model_image`. With neither,
`model_tag` defaults to `latest`. The Prefect runner resolves a tag once and
executes the resulting immutable image; an explicit digest takes precedence
over the tag. Invalid or conflicting digests return `422` before scheduling.

```json
{
  "model_image": "ghcr.io/the-episerve-consortium/model__prediction__generic__timesfm",
  "model_digest": "sha256:<64 hex digits from the original run>",
  "input_data_files": [["<original versioned input URL>", "input.parquet"]],
  "config": {"history_length": 91, "prediction_length": 4}
}
```

For a pinned image, the API skips validation against the current catalog's
model card, since that schema may have changed since the image was built. The
pinned model container validates its own configuration. Unpinned submissions
retain their existing catalog validation.

Run responses include `model_image`, `model_digest`, and
`model_source_revision`. `GET /model-runs/{run_id}` reads these from the run's
FDO through DOIP, even before catalog synchronization indexes them. A failed
provenance lookup returns `502`; a missing historical FDO retains catalog
fields. `GET /model-runs` returns the fields indexed in CKAN without fetching
an FDO for every row; snapshot fields remain `null` until indexed by the sync
workflow. Older runs have no fabricated digest or source SHA. The lakeFS
client and OpenLineage run facets also preserve recorded model snapshots.

`POST /models/{model}/check-config` (body `{"config": {...}}`, `model` = name or QID) runs the same check
without starting anything: `valid`, `problems` (the messages `POST /model-runs` would refuse with) and
`config` with the declared defaults filled in. `valid` is `null` when the card declares no parameters.

Specs of platform formats (from `episerve_specs`):

- `GET /schemas` lists every spec, its versions and their schema URLs.
- `GET /schemas/{spec}/v{N}.json` serves the JSON Schema at exactly the URL a document names in
  `conformsTo`, e.g. `https://api.episerve.zib.de/schemas/model-card/v1.json`.
- `POST /validate/{spec}` validates the JSON body, e.g. a model's `fdo.json` against `model-card`; the
  version is `?version=N`, else the one the document's `conformsTo` names, else the newest. The answer is
  the same as the `episerve-validate` CLI's: `spec`, `version`, `schema`, `valid` (no errors; warnings are
  allowed) and `issues` (`severity`, `path`, `message`). An invalid document is a normal `200` answer; an
  unknown spec or version is `404`, a body that is not JSON `400`.

These endpoints need no login and change nothing. Their body is limited to 1 MiB (`413` above).

`GET /lineage/events?object=<QID>` returns the upstream lineage of an object as
[OpenLineage](https://openlineage.io/) `RunEvent`s (spec 2-0-2), built from the FDO records when asked
(`app/lineage.py`; nothing is stored). Each FDO is one `COMPLETE` event: a **dataset** = the download from its
primary source (job `dataset-downloader/<name>`), a **benchmark** data object = its source files at the pinned
commit to `input.parquet` / `reference.parquet` (job `benchmark/<id>`), a **model run** = the files it read
(`prov:used`) to its output files (job `model-runner/<model>`; run facets `nominalTime` and `episerve` with the
QID, the model image and `executed_by`). From the requested object the links are followed upstream, nearest
first, so a run on a benchmark leads to the benchmark, its source datasets and their external sources; at most
50 FDOs are read (the rest is listed in `truncated`). Datasets on the platform are named `<QID>/<file>` in the
namespace of the DOIP base URL, so one event's output and the next event's input have the same name; the lakeFS
commit is the `version` facet. When a run or benchmark read a dataset at a commit, the dataset's FDO is read
from `data-processed` at that commit, so its download event (time, version) is the download that produced exactly
the version used; a dataset read at two versions gives two download events. If the FDO is not there at that
commit, the current one is used. Benchmarks whose FDO names only source QIDs get the pinned
`data_commit` and, when the source has one file, that file. A model (software) and a pathogen card (written by hand) have no event. Answer:
`{"object", "kind", "events", "unresolved", "truncated"}`, or with `format=ndjson` one event per line
(`application/x-ndjson`), e.g. to post to Marquez. Unknown QID `404`, DOIP unreachable `502`. No login: it
shows only FDO metadata, which the DOIP server serves openly.

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Health check → `{"status": "ok"}` |
| `GET` | `/datasets` | List processed FDO datasets from CKAN (`type-raw-data` group) |
| `GET` | `/models` | List forecast models from CKAN (`type-model` group) |
| `POST` | `/models/{model}/check-config` | Check a run config against the model's card, without starting a run |
| `GET` | `/pathogen-cards?status=` | List pathogen cards from CKAN (`type-pathogen-card` group); `published` (default), `draft` or `all` |
| `GET` | `/pathogen-cards/{qid}?version=` | One card with its document (read through DOIP) and validation result |
| `GET` | `/pathogen-cards/{qid}/evidence?parameter=&subtype=&include_excluded=&version=` | The estimates of a card; excluded records are left out unless asked for, `subtype=none` selects records without a subtype |
| `GET` | `/schemas` | List the specs and their versions |
| `GET` | `/schemas/{spec}/v{N}.json` | JSON Schema of one spec version |
| `POST` | `/validate/{spec}` | Validate a JSON document against a spec |
| `GET` | `/lineage/events?object=<QID>` | Upstream lineage of a dataset, benchmark data object or model run as OpenLineage events |
| `POST` | `/model-runs` | Trigger a model run via Prefect (returns `202`) |
| `GET` | `/model-runs` | List all model runs from CKAN (`type-model-run` group), including runs that ended `failed` |
| `GET` | `/model-runs/{run_id}` | Get a run by QID from CKAN, enriched with its recorded model snapshot from DOIP |
| `GET` | `/ui` | NiceGUI web interface |

## Web UI

The landing page is served at `/`. The NiceGUI entry point `/ui` redirects to
`/ui/datasets`.

### UI code organization

`app/ui/pages.py` registers routes only. Feature modules own their page builders
and event handlers: `auth_pages.py`, `datasets_page.py`, `models_page.py`,
`model_runs_page.py`, `blackboard_page.py`, `trigger_page.py`,
`benchmarks_page.py`, and `leaderboard_page.py`. The five-step run workflow lives
in `app/ui/workflow/`, with separate modules for routes, session state, and shared
workflow components. Business rules and backend access stay in the existing
benchmark, leaderboard, preview, and client modules.

Shared navigation belongs in `app/ui/layout.py`; reusable API hints and messages
belong in `app/ui/components/`. Feature modules import those helpers directly,
rather than importing the page registrar. Session identity and permission checks
belong in `app/ui/session.py`.

`app/ui/theme.py` defines the design tokens and loads `app/static/css/theme.css`
and the separate authentication stylesheet, `auth.css`. Use shared `epi-*` classes
for recurring appearances (page padding, titles, navigation, search fields, table
containers, and workflow panels), utility classes for local arrangement, and
NiceGUI/Quasar properties for component behavior. Scope application shell styles
to pages with `.epi-header`; authentication screens use their own layout. Document
new functions with Google-style docstrings.

| Page | URL | Description |
|---|---|---|
| Datasets | `/ui/datasets` | Processed FDO datasets, previews, and DOIP links |
| Models | `/ui/models` | Registered forecast models |
| Model Runs | `/ui/model-runs` | All runs with status and provenance |
| Trigger | `/ui/trigger` | Select a dataset + model and submit a run |
| Run Workflow | `/ui/run_workflow/1` | Five-step dataset, transformation, model, configuration, and review flow |
| Benchmarks | `/ui/benchmarks` | Browse benchmarks and manage drafts |
| Benchmark detail | `/ui/benchmarks/{benchmark_id}` | Overview, data, and leaderboard |
| AI Blackboard | `/ui/blackboard` | Task monitoring and routing controls |

The `/ui/datasets` preview uses column selection, filtering, sorting, and server-side
pagination instead of executable SQL. The server resolves the selected dataset from
its own catalog records. Use **Add filter** and **Remove filter** to combine up to
20 conditions with AND, then click **Apply**; pagination retains those applied
conditions until you apply changes. Selecting another dataset resets the filters.
The server downloads its Parquet component only from the configured
DOIP service's retrieve path. Redirects are rejected. Downloads and decoded samples
are each limited to 64 MiB; queries cover the first 50,000 rows, with a visible notice
when the source has more rows. Query connections have external access and automatic
extension installation/loading disabled. Components hosted elsewhere or exceeding
these limits remain available through their download links but cannot be previewed.

Model-run previews use the same restricted DOIP downloads and generated Parquet
queries. Metadata downloads are capped at 1 MiB, each run previews at most 20
components, and the **Max rows** control accepts 1–500 rows. CSV/TSV previews request
at most 4 MiB and reject larger responses even if the gateway ignores that request.
All preview downloads reject redirects and unapproved destinations.

Saved input components take priority over original input references. If no saved
inputs exist, original inputs are explicitly labelled as untransformed data.
Recorded transformation SQL is available as provenance only; previews never execute
it. Changing **Max rows** uses the same validated component list and input preference.

## Benchmarks and leaderboard

A **benchmark** is one series: a processed dataset (`dataset_qid`), a target column, a date column and any number of equality filters (`filters`: a list of `{column, value}`, no limit through the API; the designer form offers up to five with an **Add filter** button; the first is also given as `filter_column` / `filter_value`, which older clients still use). Several filters are needed when one column does not identify a series, e.g. `Bundesland_id = 5` and `Altersgruppe = 35-59`. The series is cut into two ranges, both generated from lakeFS: the **input range** (`history_start`..`history_end`, what a model run may see; the start is optional and, if the end is left empty, the last observation before the test start is used) and the **reference range** (`test_start`..`test_end`, what forecasts are scored against). A benchmark also has a name, an optional description and the name of the input file (default `input.parquet`).

**Covariates**: a benchmark can add further data sources (`covariates`: a list of `{name, dataset_qid, date_column, columns, filters, aggregation}`; the designer has **Add covariate** with its own filters). The target series sets the time steps; the rows of a covariate between two steps are combined into the later one (`aggregation`: `mean`, `sum` or `last`), nothing is filled in. When **any** benchmark is finalized (with or without covariates), the server builds **two Parquet files** from the pinned data commit (`app/benchmarks/materialize.py`) and stores them unchanged in the lakeFS repository `benchmarks` (`LAKEFS_BENCHMARKS_REPO`) as **one FDO object with two components** (own QID and the usual layout: `pp/qq/rr/<QID>/<QID>.fdo.json` and `components/<file>`; `app/benchmarks/fdo.py`): `input.parquet` (history window only: date, target, and the covariate columns named `<name>__<column>`, other characters replaced by `_`) and `reference.parquet` (test window: date and target; never given to a model). The DOIP server serves them (its `LAKEFS_REPOS` lists `benchmarks`), the sync flow `sync_ckan_with_lakefs_benchmarks` registers them in CKAN in the group `type-benchmark-data`, and they are always open (`accessRights = open`): the check refuses a benchmark whose target or covariate dataset is `restricted`. The manifest (commit, QID, SHA-256, rows, columns) is kept in `benchmarks.materialized`. The FDO's `provenance.prov:wasDerivedFrom` names every source file read, with the pinned commit as its version: `{"@id": <dataset QID>, "schema:name": <file>, "schema:roleName": target | <covariate name>, "schema:version": <data_commit>, "schema:url": "<DOIP>/doip/retrieve/<QID>/<file>?version=<data_commit>"}`; `profile.episerveBenchmark` keeps `source_qids` and `data_commit`, which the sync flow copies into CKAN. Benchmarks finalized before this list only the QIDs there; their version is `data_commit`. The check shows the columns and the share of empty values before finalizing. A run qualifies when it read exactly the generated input object at the stored version and nothing else (`input_sources` of the run record, taken from its provenance); the reference file is read and checked against its hash when a run is added. `run-spec` then returns the DOIP URL of the input file (`<DOIP>/doip/retrieve/<QID>/input.parquet?version=<commit>`), an empty SQL and the column names; `generated_files` of `GET /benchmarks/{id}` lists both files with their download URLs, and the Data tab shows the sources and the download links.

**Lifecycle**: `draft` -> `final` -> `retired`.

- A **draft** can be edited by logged-in users and is invisible to anonymous readers. **Check** reads the data at the current lakeFS head and reports problems (which block finalizing), warnings, the number of reference observations, the derived forecast length and the columns of the generated input file.
- **Finalize** re-checks the data and, if there are no problems, pins one lakeFS commit of the `data-processed` repository (`data_commit`, used for input and reference alike) and stores the forecast length (`prediction_length`, the number of steps of the data's frequency from the last input observation to the last reference observation) and the dataset file name (`component_name`). In the designer, finalizing is refused when the data changed since the check. A draft records its creator (`created_by`, the user's id; `Copy as draft` makes the copier the creator) and **only the creator can finalize it** (`403` otherwise); a draft made before creators were kept (no `created_by`) can be finalized by an admin. The benchmark shows the creator's display name (`created_by` in `GET /benchmarks*`, "Created by" on the Overview tab), never the email.
- A **final** benchmark is immutable. **Copy as draft** creates a new draft with the same definition; that is the way to change one.
- **Retire** hides a benchmark from the lists; its leaderboard stays readable.

**Run workflow**: on `/ui/run_workflow/1`, **Start from a benchmark** prefills the run from a final benchmark: the DOIP URL of the generated input file (`<DOIP>/doip/retrieve/<QID>/input.parquet?version=<commit>`), no SQL, the input file name and, for models that declare them, `prediction_length` and `prediction_offset` (`0`). Step 5 shows a warning when the current input is not that file. An SQL on the file (for example a selection of columns) is allowed: it can only select from the generated file, which holds nothing but the history, and the leaderboard shows which columns a run used.

An **entry** is a model run added to a benchmark on its leaderboard page `/ui/benchmarks/{id}` (logged-in users only). The run is qualified and scored once; the metrics (MAE, RMSE, 80% coverage, 80% interval score), parameters, history window and per-date points are stored in the MariaDB database `benchmarks`, and reading a leaderboard only queries that database. Removing an entry hides it (soft delete); adding the run again recomputes it.

A run can be added only if:

- its status is `success`;
- it read exactly the benchmark's generated input file at the version stored in the benchmark (`input_sources` of the run record, taken from its DOIP provenance `prov:used`), and nothing else; a run with another version, with further inputs or without that input is refused or not listed;
- it forecasts every observed date in the reference range.

A run may select columns or rows of the input file with a `data_transformation_sql`; `app/benchmarks/columns.py` evaluates the SQL on an empty table with the file's columns to find the columns the model got to see. The entry stores them (`entries.used_columns`, JSON; NULL for entries made before) and both tables of the Leaderboard tab show them as *Used columns* (`all (5)` or the names; the API returns `used_columns` per entry).

The truth is read from the benchmark's generated `reference.parquet` (checked against its SHA-256), so a later revision of the data never changes a score.

Predictions are read from the run's `predictions.tsv` CKAN DataStore resource. Coverage and interval score need the `<target>_q10` and `<target>_q90` columns; they are shown only when every scored date has both.

| Endpoint | Auth | Status | Purpose |
|---|---|---|---|
| `GET /benchmarks` | open | 200 | Final benchmarks with entry counts |
| `GET /benchmarks/drafts` | Bearer | 200 | Draft benchmarks |
| `GET /benchmarks/{id}` | open (draft: Bearer) | 200 | One benchmark in any state; drafts, including retired drafts, are hidden from anonymous readers (`404`) |
| `POST /benchmarks` | Bearer | 201 | Create a draft |
| `PATCH /benchmarks/{id}` | Bearer | 200 | Change fields of a draft (only the fields sent; `null` clears an optional one) |
| `POST /benchmarks/{id}/check` | Bearer | 200 | Check a draft against the current data; stores nothing |
| `POST /benchmarks/{id}/finalize` | Bearer (the draft's creator) | 200 | Pin the current lakeFS commit and make the draft final |
| `POST /benchmarks/{id}/copy` | Bearer | 201 | Copy a benchmark as a new draft |
| `POST /benchmarks/{id}/retire` | Bearer | 204 | Retire a benchmark |
| `GET /benchmarks/{id}/run-spec` | open | 200 | Generated input object (DOIP URL with `?version=`), empty SQL, column names, file name and `prediction_length`/`prediction_offset` of a final benchmark |
| `GET /benchmarks/{id}/leaderboard?rank_by=&all_runs=` | open | 200 | Stored ranking. `rank_by`: `mae`, `rmse`, `coverage`, `interval_score` (default); `all_runs=false` (default) shows each model's best entry, `true` every entry |
| `POST /benchmarks/{id}/entries` | Bearer | 201 | Score and add a run (`{"run_qid": ...}`) |
| `DELETE /benchmarks/{id}/entries/{entry_id}` | Bearer | 204 | Remove an entry |

Error codes: `401`/`403` missing or invalid token on a Bearer endpoint; `404` unknown benchmark, entry, run or dataset, a draft (retired drafts included) requested without a token, `run-spec` or adding an entry for a benchmark that is not final, or retiring a retired benchmark (`GET /benchmarks/{id}` and `/leaderboard` still return `200` for a retired benchmark); `409` changing, checking or finalizing a benchmark that is not a draft, a run that is already on the board; `422` invalid input, a check with problems on finalize, or a run that cannot be scored (reason in `detail`); `502` backend (database or data storage) unavailable.

Pages:

- **API box**: every UI page shows a gray box under the top bar with the curl command for what the page shows (`/datasets`, `/models`, `/model-runs`, `/benchmarks`, `/benchmarks/{id}/leaderboard`; the run workflow pages show `POST /model-runs`). The copy button adds the bearer token. The AI blackboard and the login page have none, because there is no REST endpoint behind them.
- `/ui/benchmarks`: the final benchmarks as cards (the whole card links to the benchmark's overview). A card shows the name, the description (or a sentence generated from the definition), `Dataset · target · filter`, and in a dark block on the right the date it was finalized and the number of runs; a strip below it has the test window and input range, the best entry (ranked by interval score, or by MAE if none has one), the data commit and a quick link to the leaderboard tab. Logged-in users also get the draft list, the designer (create, edit, check, finalize) and **Copy as draft** and **Retire**.
- `/ui/benchmarks/{id}`: one benchmark in three tabs (`?tab=overview` (default), `?tab=data`, `?tab=leaderboard`; the former names `get-started`, `evaluation` and `run` open the tab that now holds their content; the old `/ui/leaderboard[?benchmark=N]` redirects here). The header is the title only. **Overview**: the description (or a sentence generated from the definition) and, in a small table, the series, the forecast horizon and the number of runs. An admin can always edit the description (pencil button, or `PUT /benchmarks/{id}/description`), also of a final benchmark. **Data**: where the data comes from and how it was generated, and nothing more. *The two data files* (what a row is, columns with roles, rows, date range, SHA-256, the DOIP download link and a link to the data hub (CKAN) entry of each), and *How the files are generated* (the pinned data commit, then: a *Sources and filters* table with one row per dataset (catalog link, file at the pinned version, filters, date column, columns taken), a *Time windows* table (input and reference: from, to, rows, content), a *Rules* note (casting, text comparison of filters, inclusive windows, one row per date), with covariates a *Merge* table (covariate, joined to, rule, output columns), and a collapsed **Show code to reproduce both files** (a Python script with DuckDB and pandas that re-creates the two Parquet files from the sources); generated from the definition by `app/benchmarks/recipe.py` when the benchmark is finalized and kept in the manifest, so the text stays as it was; one stored in the earlier format, a list of numbered steps, is regenerated when shown; a test runs the script and compares the files with the builder; a stored description without rules and code is regenerated when shown). **Leaderboard**: the best entry, rank-by (default MAE), a show-all-runs switch (off: only the top 3 runs of the current ranking and filters), a search box (model, run QID or parameter), model and minimum-history filters and a sortable, paginated table (a tooltip on every column title explains it, e.g. MAE, RMSE, 80% coverage, interval score) with run QID (a link), date, parameters, history, the four metrics and the scored count; a model whose name contains `baseline` carries a *baseline* badge. Clicking a row opens that run in a new browser window (`/ui/benchmarks/{id}/runs/{run_qid}`, also usable as a shareable link) with the chart, the per-date table and the data pin. Logged-in users (right `benchmarks`) also get, below the table, **Potential candidates for this leaderboard**: the finished runs that fit the benchmark but are not on it yet, with model, tag, run, date, parameters and history window (no scores: those are computed when a run is added), with a checkbox per row, **Select all** and **Add selected** (the runs are scored and stored one after the other; the ones that are refused are listed with the reason) (the list is read from CKAN/DOIP after the page is shown, only for these users). The *Evaluation criteria* (each metric with its definition and direction) close the Leaderboard tab.

The tables `benchmarks` and `entries` are created by an administrator (no schema code). The columns of `benchmarks` that define a benchmark are `name`, `description`, `dataset_qid`, `target_column`, `date_column`, `filters` (JSON text, all equality filters as `[[column, value], ...]` in order, NULL if none; replaces the earlier columns `filter_column`, `filter_value` and `extra_filters`), `covariates` (JSON text, NULL if none; `ALTER TABLE benchmarks ADD COLUMN covariates TEXT NULL`) and, set when a benchmark with covariates is finalized, `materialized` (JSON text, the manifest of the generated files; `ALTER TABLE benchmarks ADD COLUMN materialized TEXT NULL`), `test_start`, `test_end`, `history_start`, `history_end`, `input_filename`; `created_by` (user id, set when the draft is created or copied; `ALTER TABLE benchmarks ADD COLUMN created_by INT NULL` on an existing database); finalizing sets `data_commit`, `component_name`, `prediction_length`, `truth_points` and `finalized_at`, retiring sets `retired_at`. Configuration: `BENCHMARKS_DB`, `BENCHMARKS_USER`, `BENCHMARKS_PASSWORD`; user and password default to the `BLACKBOARD_*` values. The database user needs SELECT, INSERT and UPDATE.

## Running locally

```bash
cp .env.example .env        # fill in PREFECT_API_URL at minimum
./run_local.sh              # creates venv, pulls K8s secrets, starts server
```

Server starts at `http://localhost:8000` (override with `PORT=8009 ./run_local.sh`).

**Prefect for local use** — set `PREFECT_API_URL` to either:
- `https://prefect.episerve.zib.de/api` (external)
- `http://localhost:4200/api` after `kubectl port-forward svc/prefect-server 4200:4200`

> If `http_proxy` is set in your environment, prefix curl commands with `no_proxy=localhost,127.0.0.1`.

## Configuration

All configuration via environment variables. In K8s these come from sealed secrets. Locally, `run_local.sh` pulls secrets from the cluster and loads the rest from `.env`.

| Variable | Source | Default |
|---|---|---|
| `PORT` | `.env` | `8000` |
| `LAKEFS_URL` | `.env` | `https://lake-episerve.zib.de` |
| `LAKEFS_RAW_REPO` | `.env` | `data-raw` |
| `LAKEFS_PROCESSED_REPO` | `.env` | `data-processed` |
| `LAKEFS_MODEL_RUNS_REPO` | `.env` | `model-runs` |
| `LAKEFS_BRANCH` | `.env` | `main` |
| `LAKEFS_ACCESS_KEY` | K8s secret `lakefs-credentials` | — |
| `LAKEFS_SECRET_KEY` | K8s secret `lakefs-credentials` | — |
| `CKAN_URL` | `.env` | `https://data.episerve.zib.de` |
| `CKAN_API_TOKEN` | K8s secret `ckan-credentials` | — |
| `PREFECT_API_URL` | `.env` | — |
| `PREFECT_API_KEY` | `.env` | — |
| `PREFECT_MODEL_RUNNER_DEPLOYMENT` | `.env` | `model-pipeline/model-runner` |
| `DOIP_URL` | `.env` | `https://doip.episerve.zib.de` |
| `SESSION_SECRET` | K8s sealed secret | — (required; the server refuses to start while unset or still the shipped default) |

## Backend connections

| Endpoint | Backend |
|---|---|
| `GET /datasets`, `GET /models`, `GET /model-runs*` | CKAN (`ckan.ckan.svc.cluster.local` in K8s) |
| `GET /pathogen-cards*` | CKAN, and the DOIP server for a card's document |
| `POST /model-runs` | Prefect (`prefect-server.default.svc.cluster.local:4200` in K8s) |

## Known issues

- **Authentication**: every user has a row in the `users` table (database `benchmarks`: `email`, `name`, `password_hash` (scrypt), `rights`, `active`). Log in on `/login` or `POST /auth/token` (`username` = the email) to get a personal token for the current UTC day (`<id>.<day>.<signature>`; changing the password or disabling the user kills it at once). Rights, one per feature: `runs` (`POST /model-runs`, the trigger/workflow pages), `benchmarks` (drafts and all benchmark/entry writes), `blackboard` (the AI Blackboard), `admin` (all). Catalog reads and the benchmark/leaderboard pages stay public. Manage users on the server: `kubectl -n default exec -it deploy/episerve-api-server -- python -m app.users add|list|passwd|rights|disable|enable`. `AUTH_MASTER_SECRET` and `SESSION_SECRET` must be set to strong random values — the server refuses to start on the shipped placeholder session secret.
- **Table** (hand-provisioned; the blackboard credentials need SELECT/INSERT/UPDATE on it): `CREATE TABLE users (id INT AUTO_INCREMENT PRIMARY KEY, email VARCHAR(255) NOT NULL UNIQUE, name VARCHAR(255) NOT NULL, password_hash VARCHAR(255) NOT NULL, rights VARCHAR(255) NOT NULL DEFAULT '', active TINYINT(1) NOT NULL DEFAULT 1, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP) CHARSET utf8mb4;`
- **Tests**: `pytest tests/` runs the unit and in-memory UI tests (previews, SQL validation, secrets, benchmarks, leaderboard, workflow); no network needed.
- **CKAN plugins**: `CKAN__PLUGINS` hot-patches to `wsgi.py` persist across container restarts within the same pod — a `kubectl rollout restart` is needed to clear them.
- **WebSocket**: requires the `shared-gateway-websocket` HTTPListenerPolicy (already applied via `episerve-k8s`).

- **Mail**: `app/mailer.py` (`send_mail(to, subject, text)`) sends through AgentMail (`AGENTMAIL_API_KEY`, `AGENTMAIL_INBOX` = the sending inbox address, from the optional secret `agentmail-credentials`, keys `api-key` and `inbox`). Without them nothing is sent and the call returns False. Check with `python -m app.mailer <to> <subject> <text>` in the pod.
- **Password reset**: `/login` links to `/forgot-password` (email -> a mail with a one-hour link, always the same answer, one mail per address and minute) and `/reset-password?token=…` (new password, at least 10 characters). The link is signed with the password hash, so it works once. Links use `PUBLIC_URL` (default `https://api.episerve.zib.de`).
- **Login lock**: `app/login_guard.py` counts failed logins (`/login` and `POST /auth/token`) in memory over 15 minutes: at most 5 per IP address (whatever accounts they were for) and 30 per email (guessing spread over many IPs). At the limit the login is refused before any password is checked (`429` with `Retry-After`, a message on the page). A success clears the counter of that email but not that of the IP. The IP is the last `X-Forwarded-For` entry (the one the gateway appended). A restart resets the counters; each replica counts on its own. People behind one shared address share the 5 attempts.
- **Look of the UI pages**: `app/ui/theme.py` (applied by the page header): beige page background, the content in a white card with rounded corners, the footer in the same beige, blue accent (`ACCENT`) for links, tabs, buttons and the active menu item, navy for the other menu items. Colours are constants at the top of the file.
- **Who executed a run**: `POST /model-runs` and the trigger/workflow pages pass the pseudonym `episerve_user_<id>` (`users.pseudonym`; the id of the user in the `users` table, which only an administrator can resolve) as the flow parameter `executed_by`. The model runner records it in the run's provenance (`schema:agent`), the sync copies it to the CKAN extra `executed_by`, and `GET /model-runs` and the Model Runs page show it ("Executed by"; empty for runs from before). Neither name nor email is ever written to the metadata.

