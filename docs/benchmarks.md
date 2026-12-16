# Benchmarks

A benchmark fixes one data series, a test window and a version of the data, so that models are
compared on exactly the same data. Model runs made from it are scored once and ranked on its
leaderboard.

## What a benchmark is

A benchmark is one series of a processed dataset:

- `dataset_qid`, a `target_column` and a `date_column`;
- any number of equality **filters** (`filters`: a list of `{column, value}`), needed when one
  column does not identify a series, e.g. `Bundesland_id = 5` and `Altersgruppe = 35-59`. The API
  takes any number; the designer form offers up to five. The first filter is also given as
  `filter_column` / `filter_value`;
- the **input range** `history_start`..`history_end`: what a model run may see. The start is
  optional; if the end is empty, the last observation before the test start is used;
- the **reference range** `test_start`..`test_end`: what forecasts are scored against;
- a name, an optional description and the name of the input file (default `input.parquet`).

**Covariates** add further data sources (`covariates`: a list of
`{name, dataset_qid, date_column, columns, filters, aggregation}`; the designer has
**Add covariate** with its own filters). The target series sets the time steps. The rows of a
covariate between two steps are combined into the later one (`aggregation`: `mean`, `sum` or
`last`); nothing is filled in.

## Lifecycle

`draft` → `final` → `retired`

A benchmark is **one object with one QID for its whole life**, in the lakeFS repository
`benchmarks`. Its FDO names its state and owner in `profile.episerveBenchmark`: `status` (`draft`,
`final` or `retired`) and `owner`, the pseudonym `episerve_user_<id>` of the user it belongs to.
No user name or e-mail goes into the object or its commits.

- A **draft** is public: creating or copying one stores its FDO (mutable, `status: draft`) and its
  definition so far (`benchmark-definition.json`) under a new QID, and the sync flow lists it in
  the catalog marked as a draft. Every change to the draft is a new commit of the object. The
  benchmark lists and `GET /benchmarks/{id}` of this API show drafts to logged-in users only.
- A draft without a QID is **private**: it is only in the database and cannot be copied. Its
  creator makes it public with **Publish draft** (`POST /benchmarks/{id}/publish`; an admin, for
  a draft without a recorded creator, who then is the owner). Publishing is permanent.
- **Delete draft** (`DELETE /benchmarks/{id}`; the creator or an admin) removes a draft from the
  list and, if it is public, its files from the head of the branch and so from the catalog. The
  history of the object stays retrievable. Retiring a public draft deletes it.
- **Check** reads the data at the current lakeFS head and reports problems (which block
  finalizing), warnings, the number of reference observations, the derived forecast length and
  the columns of the generated input file. The check shows the columns and the share of empty
  values.
- **Finalize** keeps the draft's QID (a private draft gets one now), checks the data again and,
  if there are no problems:
    - pins one lakeFS commit of the `data-processed` repository (`data_commit`, used for input and
      reference alike);
    - stores the forecast length (`prediction_length`: the number of steps, at the data's
      frequency, from the last input observation to the last reference observation) and the
      dataset file name (`component_name`);
    - generates the two data files (see below) and commits them with the frozen definition and
      the final FDO (`kernel.immutable`, `status: final`) in one commit of the object.

    In the designer, finalizing is refused when the data changed since the check. A draft records
    its creator (`created_by`, the user's id; **Copy as draft** makes the copier the creator) and
    **only the creator can finalize it** (`403` otherwise). A draft made before creators were kept
    can be finalized by an admin. The benchmark shows the creator's display name, never the email.
    Changing a draft (`PATCH`) and retiring a benchmark are likewise for **its creator or an admin**
    (`403` otherwise).
- A **final** benchmark cannot change. **Copy as draft** creates a new draft with the same
  definition; that is the way to change one. An admin can always edit the description
  (`PUT /benchmarks/{id}/description`).
- **Retire** hides a benchmark from the lists and sets `status: retired` in its FDO; its
  leaderboard stays readable. Only the creator or an admin can retire one.
- A description change is written to `profile.episerveBenchmark.description` of the object as
  well as to the database; the frozen files stay as they are. A private draft has no object, so
  only the database changes.

## The generated data files

When a benchmark is finalized, the server builds **two Parquet files** from the pinned data
commit (`app/benchmarks/materialize.py`) and stores them unchanged in the lakeFS repository
`benchmarks` (`LAKEFS_BENCHMARKS_REPO`), as components of **the benchmark's FDO** (the usual
layout `pp/qq/rr/<QID>/<QID>.fdo.json` and `components/<file>`; `app/benchmarks/fdo.py`):

- `input.parquet`: the history window only: date, target, and the covariate columns, named
  `<name>__<column>` (other characters replaced by `_`);
- `reference.parquet`: the test window: date and target. It is never given to a model.

The DOIP server serves them, and the sync flow `sync_ckan_with_lakefs_benchmarks` registers them
in CKAN in the group `type-benchmark-data`. They are always open (`accessRights = open`): the
check refuses a benchmark whose target or covariate dataset is `restricted`.

The manifest (commit, QID, SHA-256, rows, columns) is kept in `benchmarks.materialized`. The
FDO's `provenance.prov:wasDerivedFrom` names every source file read, at the pinned commit:

```json
{"@id": "<dataset QID>", "schema:name": "<file>", "schema:roleName": "target | <covariate name>",
 "schema:version": "<data_commit>",
 "schema:url": "<DOIP>/doip/retrieve/<QID>/<file>?version=<data_commit>"}
```

`profile.episerveBenchmark` keeps `source_qids` and `data_commit`, which the sync flow copies into
CKAN. Benchmarks finalized before this list only the QIDs there; their version is `data_commit`.

`GET /benchmarks/{id}/run-spec` returns the DOIP URL of the input file
(`<DOIP>/doip/retrieve/<QID>/input.parquet?version=<commit>`), an empty SQL and the column names.
`generated_files` of `GET /benchmarks/{id}` lists both files with their download URLs.

The finalized definition is also saved next to the files, so that a benchmark can be restored
from lakeFS alone: see [Frozen benchmark definitions](benchmark-recovery.md).

## Running a model on a benchmark

On `/ui/run_workflow/1`, **Start from a benchmark** fills in the run from a final benchmark: the
DOIP URL of the generated input file, no SQL, the input file name and, for models that declare
them, `prediction_length` and `prediction_offset` (`0`). Step 5 warns when the current input is
not that file. An SQL on the file (for example a selection of columns) is allowed: it can only
select from the generated file, which holds nothing but the history.

## Leaderboard entries

An **entry** is a model run added to a benchmark. The run is checked and scored once; the
metrics (MAE, RMSE, 80% coverage, 80% interval score), parameters, history window and per-date
points are stored in the MariaDB database `benchmarks`, and reading a leaderboard only queries
that database. Removing an entry hides it (soft delete); adding the run again recomputes it.
**Adding and removing entries is for admins only.**

Which runs are on a leaderboard is recorded in `leaderboard.json` in the folder of the benchmark's
object in the lakeFS repository `benchmarks` (next to the FDO, not a component):

```json
{"schema_version": 1, "benchmark": "Q1792274309877",
 "runs": [{"run_qid": "Q1792300000123", "added_at": "2026-12-16T09:30:00Z", "added_by": "episerve_user_16"}]}
```

`runs` is sorted by `run_qid`; `added_by` is the admin's pseudonym or `null`. Every addition or
removal is one commit, made before the entry's row is written or soft-deleted. If lakeFS fails, the
row stays as it was; if the database fails after the commit, repeating the request completes it.
The file holds no scores, and leaderboards are read from the database.

A run can be added only if:

- its status is `success`;
- it read exactly the benchmark's generated input file at the stored version, and nothing else
  (`input_sources` of the run record, taken from its DOIP provenance `prov:used`). A run with
  another version, with further inputs or without that input is refused or not listed;
- it forecasts every observed date in the reference range.

A run may select columns or rows of the input file with a `data_transformation_sql`.
`app/benchmarks/columns.py` evaluates the SQL on an empty table with the file's columns to find
the columns the model got to see. The entry stores them (`entries.used_columns`) and the
leaderboard shows them as *Used columns*.

The truth is read from the benchmark's `reference.parquet` (checked against its SHA-256), so a
later revision of the data never changes a score. Predictions are read from the run's
`predictions.tsv` CKAN DataStore resource. Coverage and interval score need the `<target>_q10`
and `<target>_q90` columns; they are shown only when every scored date has both.

## Endpoints

In the paths below, `{id}` is the benchmark's number (`3`) or the QID of its object (`Q1792274309877`); a private
draft has only the number. `qid` in the answers is that QID, `null` for a private draft. The pages under `/ui/benchmarks/` accept both too.

| Endpoint | Needs | Answer | Purpose |
|---|---|---|---|
| `GET /benchmarks` | open | 200 | Final benchmarks with entry counts |
| `GET /benchmarks/drafts` | `benchmarks` | 200 | Draft benchmarks |
| `GET /benchmarks/{id}` | open (draft: `benchmarks`) | 200 | One benchmark in any state; drafts, also retired ones, are hidden from anonymous readers (`404`) |
| `POST /benchmarks` | `benchmarks` | 201 | Create a draft (public, with a QID) |
| `PATCH /benchmarks/{id}` | `benchmarks`, the draft's creator or an admin | 200 | Change fields of a draft (only the fields sent; `null` clears an optional one) |
| `POST /benchmarks/{id}/check` | `benchmarks` | 200 | Check a draft against the current data; stores nothing |
| `POST /benchmarks/{id}/finalize` | `benchmarks`, the draft's creator | 200 | Pin the current lakeFS commit and make the draft final |
| `POST /benchmarks/{id}/copy` | `benchmarks` | 201 | Copy a benchmark as a new draft (not a private draft) |
| `POST /benchmarks/{id}/publish` | `benchmarks`, the draft's creator (an admin if it has none) | 200 | Make a private draft public; permanent |
| `DELETE /benchmarks/{id}` | `benchmarks`, the creator or an admin | 204 | Delete a draft that was never finalized |
| `POST /benchmarks/{id}/retire` | `benchmarks`, the creator or an admin | 204 | Retire a benchmark |
| `PUT /benchmarks/{id}/description` | `admin` | 200 | Change the description in any state |
| `GET /benchmarks/{id}/run-spec` | open | 200 | Generated input file (DOIP URL with `?version=`), empty SQL, column names, file name and `prediction_length`/`prediction_offset` of a final benchmark |
| `GET /benchmarks/{id}/leaderboard?rank_by=&all_runs=` | open | 200 | Stored ranking. `rank_by`: `mae` (default), `rmse`, `coverage`, `interval_score`; `all_runs=false` (default) shows each model's best entry |
| `POST /benchmarks/{id}/entries` | `admin` | 201 | Score and add a run (`{"run_qid": ...}`) |
| `DELETE /benchmarks/{id}/entries/{entry_id}` | `admin` | 204 | Remove an entry |

Errors:

- `401` / `403`: missing or invalid token, or the right is missing;
- `404`: unknown benchmark, entry, run or dataset; a draft requested without a token; `run-spec`
  or adding an entry for a benchmark that is not final; retiring a retired benchmark
  (`GET /benchmarks/{id}` and `/leaderboard` still answer `200` for a retired benchmark);
- `409`: changing, checking or finalizing a benchmark that is not a draft; copying a private
  draft; publishing a draft that is public already; deleting a benchmark that was finalized;
  changing or deleting a draft whose finalization is not complete (finalize it again with `POST /benchmarks/{id}/finalize`);
  uncommitted changes on the `benchmarks` branch; a run that is already on the board;
- `422`: invalid input, a check with problems on finalize, or a run that cannot be scored (reason
  in `detail`);
- `502`: the database or the data storage is unavailable.

## Database

The tables `benchmarks` and `entries` are created by an administrator; there is no schema code.
The columns of `benchmarks` that define a benchmark:

- `name`, `description`, `dataset_qid`, `target_column`, `date_column`;
- `filters`: JSON text, all equality filters as `[[column, value], ...]` in order, NULL if none.
  It replaces the earlier columns `filter_column`, `filter_value` and `extra_filters`;
- `covariates`: JSON text, NULL if none (`ALTER TABLE benchmarks ADD COLUMN covariates TEXT NULL`);
- `materialized`: JSON text, the manifest of the generated files of a finalized benchmark,
  `{"draft_qid": "Q..."}` for a public draft (with `owner` if it has no recorded creator), NULL
  for a private draft
  (`ALTER TABLE benchmarks ADD COLUMN materialized TEXT NULL`);
- `test_start`, `test_end`, `history_start`, `history_end`, `input_filename`;
- `created_by`: user id, set when the draft is created or copied
  (`ALTER TABLE benchmarks ADD COLUMN created_by INT NULL` on an existing database).

Finalizing sets `data_commit`, `component_name`, `prediction_length`, `truth_points` and
`finalized_at`; retiring sets `retired_at`. The migrations in `migrations/` add later columns and
tables.

Configuration: `BENCHMARKS_DB`, `BENCHMARKS_USER`, `BENCHMARKS_PASSWORD`; user and password
default to the `BLACKBOARD_*` values. The database user needs SELECT, INSERT and UPDATE.
