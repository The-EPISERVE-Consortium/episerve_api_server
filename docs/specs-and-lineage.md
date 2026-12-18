# Specs and lineage

## Specs and validation

The formats of the platform (model card, FDO, pathogen card, scenario card, benchmark definition) are specs of
[episerve_specs](https://github.com/The-EPISERVE-Consortium/episerve_specs). The API serves
them:

- `GET /schemas` lists every spec, its versions and their schema URLs.
- `GET /schemas/{spec}/v{N}.json` serves the JSON Schema at exactly the URL a document names in
  `conformsTo`, e.g. <https://api.episerve.zib.de/schemas/model-card/v1.json>.
- `POST /validate/{spec}` validates the JSON body, e.g. a model's `model-card.json` against
  `model-card`. The version is `?version=N`, else the one the document's `conformsTo` names,
  else the newest. The answer is the same as that of the `episerve-validate` command of
  episerve_specs: `spec`, `version`, `schema`, `valid` (no errors; warnings are allowed) and
  `issues` (`severity`, `path`, `message`).

An invalid document is a normal `200` answer. An unknown spec or version is `404`, a body that
is not JSON `400`. These endpoints need no login and change nothing. Their body is limited to
1 MiB (`413` above).

## Lineage

`GET /lineage/events?object=<QID>` returns the upstream lineage of an object as
[OpenLineage](https://openlineage.io/) `RunEvent`s (spec 2-0-2), built from the FDO records
when asked (`app/lineage.py`; nothing is stored). Each FDO is one `COMPLETE` event:

| Object | Event | Job |
|---|---|---|
| dataset | the download from its primary source; `episerve` facet with `code_revision` (the downloader's commit) | `dataset-downloader/<name>` |
| benchmark data object | its source files at the pinned commit → `input.parquet` / `reference.parquet` | `benchmark/<id>` |
| model run | the files it read (`prov:used`) → its output files; run facets `nominalTime` and `episerve` (QID, model image, `executed_by`, `parameters` as `{name, value, source, unit?}` with `source` = `set` or `default`, `defaults_recorded`, `model_card`) | `model-runner/<model>` |

Records written before parameters or code commits were recorded have no such fields.

From the requested object the links are followed upstream, nearest first: a run on a benchmark
leads to the benchmark, its source datasets and their external sources. At most 50 FDOs are
read; the rest is listed in `truncated`.

- Datasets on the platform are named `<QID>/<file>` in the namespace of the DOIP base URL, so
  one event's output and the next event's input have the same name; the lakeFS commit is the
  `version` facet.
- When a run or benchmark read a dataset at a commit, the dataset's FDO is read from
  `data-processed` at that commit, so its download event is the download that produced exactly
  the version used. A dataset read at two versions gives two download events. If the FDO is not
  there at that commit, the current one is used.
- Benchmarks whose FDO names only source QIDs get the pinned `data_commit` and, when the source
  has one file, that file.
- A model (software) and a pathogen card (written by hand) have no event.
- A scenario card that pins a pathogen card has one event (`SCENARIO`) with that card, at the pinned
  commit, as its input; a scenario without a pathogen card has none.

Answer: `{"object", "kind", "events", "unresolved", "truncated"}`, or with `format=ndjson` one
event per line (`application/x-ndjson`), e.g. to post to Marquez. Unknown QID `404`, DOIP
unreachable `502`. No login: it shows only FDO metadata, which the DOIP server serves openly.
