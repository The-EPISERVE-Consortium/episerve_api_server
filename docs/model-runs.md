# Models and runs

The dataset, model and model-run lists are read from CKAN. `POST /model-runs` starts a Prefect
flow run.

## Models and their cards

`GET /models` returns, besides image, tag and links, the sections of each model's model card
(spec `model-card` v1 of [episerve_specs](https://github.com/The-EPISERVE-Consortium/episerve_specs),
stored in CKAN by the sync flow): `task`, `parameters` (the JSON Schema of `config.json`),
`inputs`, `outputs`, `resources`, `documentation` (each `null` when the card has none), and
the card's validation: `card_valid` (`null` = not checked) and `card_issues`.

## Checking a config

`POST /model-runs` first checks `config` against the model's `parameters` with
`episerve_specs.check_model_config`: types, bounds, `enum`, required parameters, and unknown
keys when the card forbids them; a `null` value fails its type. It answers `422` with every
violation, before any Prefect flow run is created. A model the catalog does not know, a model
without parameters in its card, or an unavailable catalog does not block the run: the model
container checks its config itself. Step 5 of the run workflow in the web interface applies
the same check.

`POST /models/{model}/check-config` (body `{"config": {...}}`, `model` = name or QID) runs the
same check without starting anything. It answers `valid`, `problems` (the messages
`POST /model-runs` would refuse the run with) and `config` with the declared defaults filled in.
`valid` is `null` when the card declares no parameters.

`POST /model-runs?dry_run=true` uses the same request validation, run-permission check and
model-config validation as a submission, but returns before scheduling a flow. Its response has
`dry_run`, `config_checked` and `warnings` and uses HTTP 200. A successful check does not verify input
availability or compatibility, the model image, or execution. As with a normal submission,
parameters are not checked against the current card when a model digest is supplied.

A run is registered in the catalog when it ends, so a run that failed inside the model
container (for example on its own config check) is listed with status `failed`. Only `success`
runs can be added to a benchmark.

## Pinned model images

`POST /model-runs` accepts an optional `model_digest` (`sha256:` followed by 64 lowercase hex
digits), or a digest inside `model_image`. With neither, `model_tag` defaults to `latest`. The
Prefect runner resolves a tag once and runs the resulting immutable image; an explicit digest
takes precedence over the tag. Invalid or conflicting digests return `422` before anything is
scheduled.

```json
{
  "model_image": "ghcr.io/the-episerve-consortium/model__prediction__generic__timesfm",
  "model_digest": "sha256:<64 hex digits from the original run>",
  "input_data_files": [["<original versioned input URL>", "input.parquet"]],
  "config": {"history_length": 91, "prediction_length": 4}
}
```

For a pinned image, the API does not check the config against the current model card, since
that card may have changed since the image was built; the pinned model container checks its own
configuration. Unpinned runs are checked as described above.

## What a run records

Run answers include `model_image`, `model_digest` and `model_source_revision`.
`GET /model-runs/{run_id}` reads these from the run's FDO through DOIP, even before the catalog
sync has indexed them. A failed lookup returns `502`; a missing historical FDO keeps the
catalog fields. `GET /model-runs` returns the fields indexed in CKAN without fetching an FDO
for every row; they stay `null` until the sync flow has indexed them. Older runs have no
fabricated digest or source revision. The lakeFS client and the OpenLineage run facets also
keep the recorded model snapshots.

**Who started a run**: `POST /model-runs` and the run pages pass the pseudonym
`episerve_user_<id>` (the user's id in the `users` table, which only an administrator can
resolve) as the flow parameter `executed_by`. The model runner records it in the run's
provenance (`schema:agent`), the sync copies it to the CKAN field `executed_by`, and
`GET /model-runs` and the Model Runs page show it. Neither name nor email is ever written to
the metadata.

## Previews

`GET /model-runs/{qid}/forecast-preview` shows the input a run was given next to its forecast,
without running anything. See [Input and forecast previews](forecast-preview.md).
