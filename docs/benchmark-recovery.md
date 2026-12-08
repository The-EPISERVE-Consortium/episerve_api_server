# Frozen benchmark definitions

At finalization, one lakeFS commit in the configured `benchmarks` repository contains:

```text
<sharded-QID>/<QID>.fdo.json
<sharded-QID>/components/input.parquet
<sharded-QID>/components/reference.parquet
<sharded-QID>/components/benchmark-definition.json
```

The FDO names the FDO spec in `conformsTo`
(`https://api.episerve.zib.de/schemas/fdo/v1.json`), as a pathogen card's record does,
lists the descriptor as `application/json` with
`"conformsTo": "https://api.episerve.zib.de/schemas/benchmark-definition/v1.json"` on its
component entry, and records its SHA-256 checksum in
`profile.episerveBenchmark.files.definition`. The FDO spec requires this component for a
benchmark, as it requires `pathogen-card.json` for a pathogen card. The API exposes its versioned
download URL under `GET /benchmarks/{id}` → `generated_files.definition.url`.
MariaDB records the manifest only after the lakeFS commit succeeds. The database
row and descriptor use the same finalization timestamp.

## Descriptor format: the benchmark-definition spec

The descriptor follows the
[`benchmark-definition` spec, version 1](https://github.com/The-EPISERVE-Consortium/episerve_specs/blob/main/src/episerve_specs/specs/benchmark_definition/README.md)
of `episerve_specs` (status: draft). It names it in
`conformsTo: "https://api.episerve.zib.de/schemas/benchmark-definition/v1.json"`,
and the API serves the schema at that URL. Check a file with
`episerve-validate benchmark-definition.json`. The spec describes every key; in short:

| Section | Information |
|---|---|
| `benchmark` | Original ID, name, description, target dataset and column roles, filters, covariates with aggregation rules, resolved history/test windows, input filename, source commit and component, forecast horizon, reference-point count, and timestamps |
| `generated_files` | Object QID, repository, branch, input/reference components, SHA-256 checksums, column lists, row counts, available date bounds, and source components |
| `recipe` | Frozen source pins, filters, windows, generation rules, merge details, and reproduction code |
| `generator` | Materializer format version and Python, pandas, and PyArrow versions |
| `exported_at` | UTC timestamp at which this file was written: at finalization or later |

`benchmark.finalized_at` is always the original finalization time, also in a file
written later. `tests/test_benchmark_descriptor.py` checks that what `build()`
writes conforms to the spec without warnings.

For a newly finalized object, `generated_files.commit` is absent: it means the
**exact containing commit of the retrieved descriptor**. A document cannot include
the hash of the commit containing itself. Never substitute the latest branch head
when resolving this implicit version.

A descriptor written after finalization names the original data version explicitly in
`generated_files.commit`. The
descriptor's containing commit can differ.

Older versions of a descriptor in lakeFS history may lack `conformsTo`. Recovery
(`rebuild_row`) still reads them: it checks every descriptor against the spec,
reports all errors at once, and only tolerates the missing `conformsTo`.

Ownership, users, permissions, leaderboard registrations/scores, and the generated
chart images are outside this scientific-definition descriptor. A restored row
has `created_by = NULL`, so an administrator must explicitly assign ownership.
The chart can be regenerated from the preserved files. Later description edits or
retirements are not an event log in this finalization snapshot.

## Recovering when only lakeFS survives

1. Enumerate generated FDO objects and their historical versions in the
   `benchmarks` repository. Find their `benchmark-definition.json` components.
   Keep each component's **exact containing commit**.
2. Verify descriptor bytes against the checksum in that FDO version. Verify the
   input/reference bytes against the checksums in `generated_files`, using the
   explicit data commit or the descriptor's containing commit when implicit.
3. Validate and reconstruct the row without querying MariaDB, CKAN, or source
   datasets:

   ```python
   from pathlib import Path
   from app.benchmarks.descriptor import rebuild_row

   row = rebuild_row(
       Path("benchmark-definition.json").read_bytes(),
       object_commit="<exact lakeFS commit of this descriptor>",
   )
   ```

   This returns database column values, including the original benchmark ID and
   the reconstructed `materialized` JSON. Input/reference QIDs, checksums, and data
   commits are preserved. `target_preview` is initially NULL. Unsupported descriptor
   versions or invalid required metadata raise `DefinitionError`.
4. Recreate the database schema using administrator-managed schema backups or
   migrations, then insert these reviewed rows with their **original IDs**. Do not
   overwrite conflicting IDs or automatically import private user accounts. When
   multiple historical descriptors exist for one ID, compare their pinned
   definitions and resolve the desired version explicitly.
5. Regenerate images with `actions.store_target_preview(id)`. Restore registrations,
   scores, user accounts, and ownership separately; those are not reconstructed by
   this helper.

The row reconstruction helper performs no writes and does not regenerate the
Parquet files. There is no automatic whole-service database restore command.
