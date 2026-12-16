"""Design, check, finalize and retire benchmarks; build run specs.

A benchmark is edited as a draft and frozen by ``finalize``, which pins the current lakeFS
head commit of ``data-processed``: the reference data is read at that commit and the run
spec makes model runs read their input at the same commit.
"""

import json
import logging
import re
from io import BytesIO
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from app.benchmarks import descriptor, fdo, materialize, objects, preview, recipe, store
from app.benchmarks.definition import (
    Benchmark, DefinitionError, covariates_json, derive_horizon, draft_qid_from_row, input_uri,
    materialized_from_row, normalize_covariates, normalize_filters, target_preview_from_row, validate,
)
from app.benchmarks.errors import Conflict, Forbidden, NotDraft, NotFound  # noqa: F401  (re-exported)
from app.clients import ckan as ckan_client
from app.clients import lakefs as lakefs_client
from app.clients import prefect as prefect_client
from lakefs.exceptions import NotFoundException

from app.config import settings
from app.dataset_preview import MAX_DOWNLOAD_BYTES
from app.leaderboard import loaders
from app.leaderboard.loaders import LoadError
from app.users import User

log = logging.getLogger(__name__)

_EDITABLE = {
    "name", "description", "dataset_qid", "target_column", "date_column", "test_start", "test_end",
    "filters", "covariates", "history_start", "history_end", "input_filename",
}


@dataclass
class CheckReport:
    """What a check of a draft found (problems block finalization, warnings do not)."""

    ok: bool
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    data_commit: str | None = None
    component_name: str | None = None
    truth_points: int | None = None
    history_end: date | None = None
    last_history_date: date | None = None
    prediction_length: int | None = None
    frequency_days: int | None = None
    columns: list[str] | None = None            # the columns of the generated input file (benchmarks with covariates)
    missing: dict | None = None                 # share of empty values per covariate column
    input_rows: int | None = None
    built: object = field(default=None, repr=False)      # the generated tables, kept for finalize
    sources: list = field(default_factory=list)           # the datasets (QID, file) the tables were built from


def _dataset(qid: str) -> dict:
    dataset = next((d for d in ckan_client.list_processed_datasets() if d["qid"] == qid), None)
    if dataset is None:
        raise NotFound(f"Dataset {qid!r} not found")
    return dataset


def _row(benchmark_id: int) -> dict:
    row = store.get(benchmark_id)
    if row is None:
        raise NotFound(f"Benchmark {benchmark_id} not found")
    return row


def _draft_row(benchmark_id: int) -> dict:
    row = _row(benchmark_id)
    if store.state(row) != "draft":
        raise NotDraft(f"Benchmark {benchmark_id} is final or retired and cannot be changed.")
    return row


def create_draft(
    name: str,
    description: str | None,
    dataset_qid: str,
    target_column: str,
    date_column: str,
    test_start: date,
    test_end: date,
    filters=(),
    history_start: date | None = None,
    history_end: date | None = None,
    input_filename: str = "input.parquet",
    created_by: int | None = None,
    covariates=(),
) -> int:
    """Validate a definition and create it as a draft made by the user with id ``created_by``.

    The draft is an object in lakeFS from the start (with a new QID; see :mod:`app.benchmarks.objects`) and a
    database row naming it. The object is committed first; when the row cannot be written the object is
    deleted again.

    Raises:
        DefinitionError: Invalid definition, or no creator.
        NotFound: Unknown dataset.
    """
    benchmark = Benchmark(
        dataset_qid=dataset_qid, target_column=(target_column or "").strip(), date_column=(date_column or "").strip(),
        test_start=test_start, test_end=test_end, filters=normalize_filters(filters),
        history_start=history_start, history_end=history_end, input_filename=input_filename,
        covariates=normalize_covariates(covariates),
    )
    validate(benchmark, name)
    _dataset(dataset_qid)
    for covariate in benchmark.covariates:
        _dataset(covariate.dataset_qid)
    return _create_object(name.strip(), description, benchmark, created_by)


def _start_sync() -> None:
    """Start the benchmarks sync so the catalog follows a commit; a failure only delays it to the next run."""
    if not settings.prefect_api_url or not settings.prefect_benchmark_sync_deployment:
        return
    try:
        prefect_client.trigger_benchmark_sync()
    except Exception as e:      # noqa: BLE001 -- the commit stands; the scheduled sync picks it up
        log.warning("Could not start the benchmark sync (the next scheduled run picks the change up): %s", e)


def _commit_metadata(user_id: int | None, operation: str) -> dict[str, str]:
    """Commit metadata naming who made the change by pseudonym only (lakeFS history is public in part)."""
    meta = {"operation": operation}
    if user_id is not None:
        meta.update(episerve_user=objects.pseudonym(user_id), episerve_user_id=str(user_id))
    return meta


def _draft_view(row: dict, name: str, description: str | None, benchmark: Benchmark) -> dict:
    """``row`` with the given name, description and definition, as the draft files are built from it."""
    return {**row, "name": name, "description": description, "dataset_qid": benchmark.dataset_qid,
            "target_column": benchmark.target_column, "date_column": benchmark.date_column,
            "filters": [list(pair) for pair in benchmark.filters], "covariates": covariates_json(benchmark.covariates),
            "test_start": benchmark.test_start, "test_end": benchmark.test_end,
            "history_start": benchmark.history_start, "history_end": benchmark.history_end,
            "input_filename": benchmark.input_filename}


def _now_text() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _undo(qid: str, files: dict[str, bytes], what: str, user_id: int | None) -> None:
    """Remove an object committed for a database write that failed; a failure here is logged (the first error
    is the one the caller sees)."""
    try:
        objects.commit(qid, {}, f"{qid}: remove draft ({what} failed in the database)", delete=list(files),
                       metadata=_commit_metadata(user_id, "undo"))
    except Exception:      # noqa: BLE001
        log.exception("Could not remove the draft object %s after the database write failed", qid)


def _create_object(name: str, description: str | None, benchmark: Benchmark, created_by: int | None) -> int:
    """Commit a new draft object (new QID), then insert its row; the object is removed when the insert fails."""
    if created_by is None:
        raise DefinitionError("A draft needs its creator.")
    with objects.lock:
        qid = _free_qid()
        view = _draft_view({"created_by": created_by, "created_at": _now_text()}, name, description, benchmark)
        files = objects.draft_files(qid, view)
        objects.commit(qid, files, f"{qid}: create draft", metadata=_commit_metadata(created_by, "create"))
        try:
            benchmark_id = store.create_draft(name, description, benchmark, created_by, qid=qid)
        except Exception:
            _undo(qid, files, "create", created_by)
            raise
    _start_sync()
    return benchmark_id


def may_change(row: dict, user: User) -> bool:
    """Only the creator or an admin changes or retires a benchmark; one without a recorded creator (made before
    creators were kept) only an admin."""
    creator = row.get("created_by")
    return user.can("admin") or (creator is not None and user.id == creator)


def _require_owner(row: dict, user: User) -> None:
    if not may_change(row, user):
        raise Forbidden("Only the creator of this benchmark or an admin can change it.")


def update_draft(benchmark_id: int, *, by: User, **fields) -> None:
    """Change fields of a draft (only the given ones; ``None`` clears an optional field); only its creator
    (``by``) or an admin may do this.

    Raises:
        Forbidden: ``by`` is neither the creator of the draft nor an admin.
        NotFound: Unknown benchmark or dataset.
        NotDraft: The benchmark is final or retired.
        DefinitionError: The merged definition is invalid.
    """
    unknown = set(fields) - _EDITABLE
    if unknown:
        raise DefinitionError(f"Unknown field(s): {', '.join(sorted(unknown))}.")
    with objects.lock:
        _update_draft(benchmark_id, by, fields)


def _update_draft(benchmark_id: int, by: User, fields: dict) -> None:
    row = _draft_row(benchmark_id)
    _require_owner(row, by)
    current = store.benchmark_from_row(row)
    name = fields.get("name", row["name"])
    description = fields.get("description", row["description"])
    changes = {k: v for k, v in fields.items() if k not in ("name", "description")}
    for key in ("target_column", "date_column"):
        if isinstance(changes.get(key), str):
            changes[key] = changes[key].strip()
    if "filters" in changes:       # the whole list of filters at once (null or empty removes them)
        changes["filters"] = normalize_filters(changes["filters"])
    if "covariates" in changes:    # the whole list of covariates at once (null or empty removes them)
        changes["covariates"] = normalize_covariates(changes["covariates"])
    merged = replace(current, **changes)
    validate(merged, name)
    if "dataset_qid" in changes:
        _dataset(merged.dataset_qid)
    for covariate in merged.covariates:
        _dataset(covariate.dataset_qid)
    qid = draft_qid_from_row(row)
    if qid is None:             # a private draft (made before drafts were objects) stays private
        if not store.update_draft(benchmark_id, name.strip(), description, merged):
            raise NotFound(f"Benchmark {benchmark_id} not found")
        return
    meta = _commit_metadata(by.id, "edit")
    objects.commit(qid, objects.draft_files(qid, _draft_view(row, name.strip(), description, merged)),
                   f"{qid}: edit draft", metadata=meta)
    try:
        updated = store.update_draft(benchmark_id, name.strip(), description, merged)
    except NotDraft:
        raise                   # final or retired meanwhile: its object is no draft to restore
    except Exception:
        _restore(qid, row, by)
        raise
    if not updated:
        _restore(qid, row, by)
        raise NotFound(f"Benchmark {benchmark_id} not found")
    _start_sync()


def _restore(qid: str, row: dict, by: User) -> None:
    """Commit the draft as its row still has it, after the row could not take an edit already in lakeFS; a
    failure here is logged (the next edit writes the object again)."""
    try:
        objects.commit(qid, objects.draft_files(qid, row), f"{qid}: restore draft (the edit failed in the database)",
                       metadata=_commit_metadata(by.id, "undo"))
    except Exception:      # noqa: BLE001
        log.exception("Could not restore the draft object %s after the database write failed", qid)


def _evaluate(benchmark: Benchmark, dataset: dict, commit: str, component_name: str | None = None) -> CheckReport:
    """Read the data at ``commit``, build the model input and the reference, and report problems, warnings and the
    derived values. ``component_name`` is the pinned file of an already finalized benchmark."""
    report = CheckReport(ok=False, data_commit=commit)
    if dataset.get("access") == "restricted":
        report.problems.append(f"Dataset {dataset['qid']} is restricted; benchmarks are always open.")
        return report
    components = dataset.get("components") or []
    if not components:
        report.problems.append("The dataset has no downloadable component.")
        return report
    report.component_name = component_name or components[0]["name"]
    try:
        data = lakefs_client.read_processed_component(commit, dataset["qid"], report.component_name, MAX_DOWNLOAD_BYTES)
    except NotFoundException:
        report.problems.append("The dataset file does not exist at the pinned commit.")
        return report
    except ValueError as exc:
        report.problems.append(str(exc))
        return report
    try:
        history_end = benchmark.history_end
        if history_end is None:      # the last observation before the test window
            before = benchmark.test_start - timedelta(days=1)
            series = loaders.read_series(
                data, benchmark, date(1900, 1, 1), before, require_unique=False,
                empty_message=f"the dataset has no observations on or before {before.isoformat()}")
            history_end = series["date"].max().date()
        elif history_end >= benchmark.test_start:
            raise LoadError("The history must end before the test start.")
        report.history_end = history_end
        resolved = replace(benchmark, history_end=history_end)
        sources = [{"role": "target", "qid": dataset["qid"], "component": report.component_name}]
        built = materialize.build(resolved, history_end, data, _covariate_data(benchmark, commit, sources))
        report.sources = sources
    except LoadError as exc:
        report.problems.append(str(exc))
        return report
    report.truth_points = len(built.reference)
    report.last_history_date = built.input[benchmark.date_column].max()
    try:
        horizon = derive_horizon(list(built.reference[benchmark.date_column]), report.last_history_date)
    except DefinitionError as exc:
        report.problems.append(str(exc))
        return report
    report.prediction_length, report.frequency_days = horizon.prediction_length, horizon.frequency_days
    if not horizon.regular:
        report.warnings.append(
            "The observed dates are not evenly spaced; one forecast grid may not hit every observed date."
        )
    report.warnings.extend(built.warnings)
    report.columns, report.missing, report.input_rows, report.built = (
        built.columns, built.missing, len(built.input), built)
    report.ok = True
    return report


def _covariate_data(benchmark: Benchmark, commit: str, sources: list | None = None) -> dict[str, bytes]:
    """The Parquet bytes of every covariate's dataset at ``commit``; raises ``LoadError`` with the reason.

    ``sources`` (when given) collects ``{"role", "qid", "component"}`` for every covariate read."""
    out = {}
    for covariate in benchmark.covariates:
        try:
            dataset = _dataset(covariate.dataset_qid)
        except NotFound as exc:
            raise LoadError(f"covariate {covariate.name!r}: {exc}") from exc
        if dataset.get("access") == "restricted":
            raise LoadError(f"covariate {covariate.name!r}: dataset {dataset['qid']} is restricted; "
                            "benchmarks are always open")
        components = dataset.get("components") or []
        if not components:
            raise LoadError(f"covariate {covariate.name!r}: the dataset has no downloadable component")
        try:
            out[covariate.name] = lakefs_client.read_processed_component(
                commit, covariate.dataset_qid, components[0]["name"], MAX_DOWNLOAD_BYTES)
            if sources is not None:
                sources.append({"role": covariate.name, "qid": covariate.dataset_qid,
                                "component": components[0]["name"]})
        except NotFoundException as exc:
            raise LoadError(f"covariate {covariate.name!r}: the dataset file does not exist at the pinned commit") from exc
        except ValueError as exc:
            raise LoadError(f"covariate {covariate.name!r}: {exc}") from exc
    return out


def _check_definition(definition_bytes: bytes) -> None:
    """Refuse to store a definition its spec (benchmark-definition) rejects; raises ``LoadError`` with the errors."""
    errors = descriptor.spec_errors(json.loads(definition_bytes))
    if errors:
        raise LoadError("The benchmark definition does not meet its spec: " + "; ".join(errors))


def _free_qid(attempts: int = 10) -> str:
    """A new QID (seconds plus 3 random digits) with no object under it in the benchmarks repository.

    Two benchmarks created in the same second could otherwise get the same QID and the second would overwrite
    the first one's files. A repository that cannot be asked does not block: the commit that follows needs it anyway.

    Raises:
        LoadError: Every one of ``attempts`` QIDs is taken.
    """
    for _ in range(attempts):
        qid = fdo.mint_qid()
        try:
            if not lakefs_client.benchmark_qid_taken(qid):
                return qid
        except Exception as e:      # noqa: BLE001
            log.warning("Could not check whether %s is taken: %s", qid, e)
            return qid
    raise LoadError("Could not find a free QID for the generated files; try again.")


def _manifest(benchmark_id: int, name: str, benchmark: Benchmark, built: "materialize.Built",
              sources: list | None, view: dict) -> dict:
    """Store data, a portable definition, and FDO metadata in one lakeFS commit.

    Args:
        benchmark_id: Benchmark receiving the generated object.
        name: Display name recorded in the object's metadata.
        benchmark: Definition pinned to its source data commit.
        built: Exact input and reference tables produced during finalization.
        sources: Source object identifiers and component names.
        view: Resolved benchmark row used to freeze the generation recipe.

    Returns:
        Manifest containing file checksums, provenance, recipe, and descriptor pointer.
    """
    input_bytes, input_sha = materialize.to_parquet(built.input)
    reference_bytes, reference_sha = materialize.to_parquet(built.reference)
    qid = _free_qid()
    source_qids = sorted({benchmark.dataset_qid, *(c.dataset_qid for c in benchmark.covariates)})
    parts = {
        "input": ("input.parquet", input_bytes, input_sha, built.input),
        "reference": ("reference.parquet", reference_bytes, reference_sha, built.reference),
    }
    manifest = {"version": 3, "repo": settings.lakefs_benchmarks_repo, "branch": settings.lakefs_branch,
                "qid": qid, "sources": sources or []}
    files = {}
    for role, (component, data, sha, frame) in parts.items():
        files[fdo.component_path(qid, component)] = data
        manifest[role] = {"qid": qid, "component": component, "sha256": sha, "rows": len(frame),
                          "columns": list(frame.columns)}
    manifest["input"].update(first_date=str(built.input[benchmark.date_column].min()),
                             last_date=str(built.input[benchmark.date_column].max()))
    manifest["recipe"] = recipe.describe(view, manifest)
    definition_bytes = descriptor.build(view, manifest)
    _check_definition(definition_bytes)
    manifest["definition"] = descriptor.file_metadata(qid, definition_bytes)
    files[fdo.component_path(qid, descriptor.COMPONENT)] = definition_bytes
    files[fdo.fdo_path(qid)] = fdo.build_fdo(
        qid=qid, benchmark_id=benchmark_id, benchmark_name=name,
        files={role: {k: v for k, v in manifest[role].items() if k != "qid"}
               for role in (*parts, "definition")},
        benchmark=benchmark, source_qids=source_qids, sources=sources,
        description=f"{name}. Generated model input (history window, target series and covariates) and "
                    "reference data (the test window the forecasts are scored against).")
    branch, commit = lakefs_client.write_benchmark_objects(
        files, f"benchmark {benchmark_id}: generated files and frozen definition")
    manifest.update(branch=branch, commit=commit)
    return manifest


def store_target_preview(benchmark_id: int) -> dict:
    """Fill the dedicated preview column using an existing benchmark's frozen files.

    Args:
        benchmark_id: Final benchmark whose preview column should be populated.

    Returns:
        The stored target preview, including an existing image when present.

    Raises:
        NotFound: The benchmark is not final or has no generated files.
        Conflict: The manifest changed while its preview was being generated.
        LoadError: Generated file contents do not match their recorded hashes.
    """
    import hashlib

    row = _row(benchmark_id)
    manifest = materialized_from_row(row)
    if store.state(row) != "final" or not manifest:
        raise NotFound(f"Benchmark {benchmark_id} has no finalized generated files")
    existing = target_preview_from_row(row)
    if existing:
        return existing
    frames = {}
    for kind in ("input", "reference"):
        info = manifest[kind]
        if not info.get("qid"):
            raise NotFound(f"Benchmark {benchmark_id} needs its generated object migrated first")
        data = lakefs_client.read_benchmark_component(
            manifest["commit"], info["qid"], info["component"], MAX_DOWNLOAD_BYTES)
        if hashlib.sha256(data).hexdigest() != info["sha256"]:
            raise LoadError(f"The {kind} file does not match its frozen checksum")
        frames[kind] = pd.read_parquet(BytesIO(data))
    result = preview.build(store.benchmark_from_row(row), materialize.Built(**frames))
    if not store.set_target_preview(benchmark_id, result, expected_commit=manifest["commit"]):
        current_row = _row(benchmark_id)
        current = materialized_from_row(current_row) or {}
        existing = target_preview_from_row(current_row)
        if current.get("commit") == manifest["commit"] and existing:
            return existing
        raise Conflict("The benchmark manifest changed while its preview was generated")
    return result


def check(benchmark_id: int) -> CheckReport:
    """Check a draft against the current data (lakeFS head); nothing is stored.

    Raises:
        NotFound / NotDraft: Unknown benchmark or not a draft.
    """
    row = _draft_row(benchmark_id)
    benchmark = store.benchmark_from_row(row)
    return _evaluate(benchmark, _dataset(benchmark.dataset_qid), lakefs_client.processed_head_commit())


def may_finalize(row: dict, user: User) -> bool:
    """Only the creator finalizes a draft; one without a recorded creator (made before creators were kept)
    can be finalized by an admin."""
    creator = row.get("created_by")
    return user.can("admin") if creator is None else user.id == creator


def finalize(benchmark_id: int, expected_commit: str | None = None, *, by: User) -> None:
    """Freeze a draft and pin the lakeFS head commit; only its creator (``by``) may do this.

    With ``expected_commit`` (the commit of the last check) the finalization is refused when
    the head moved since.

    Args:
        benchmark_id: Draft whose data and preview should be frozen.
        expected_commit: Optional source commit observed by the previous check.
        by: Authenticated user requesting finalization.

    Raises:
        Forbidden: ``by`` is not the creator of the draft.
        Conflict: ``expected_commit`` differs from the current head commit.
        NotFound / NotDraft: Unknown benchmark or not a draft.
        LoadError: The check found problems (all of them in the message).
    """
    row = _draft_row(benchmark_id)
    if not may_finalize(row, by):
        raise Forbidden("Only the creator of this draft can finalize it." if row.get("created_by") is not None
                        else "This draft has no recorded creator; only an admin can finalize it.")
    benchmark = store.benchmark_from_row(row)
    dataset = _dataset(benchmark.dataset_qid)
    commit = lakefs_client.processed_head_commit()
    if expected_commit is not None and expected_commit.lower() != commit.lower():
        raise Conflict(
            f"The data changed since the check (checked {expected_commit[:12]}, now {commit[:12]}); check again."
        )
    report = _evaluate(benchmark, dataset, commit)
    if not report.ok:
        raise LoadError("; ".join(report.problems))
    again = _row(benchmark_id)
    if (again["name"], store.benchmark_from_row(again)) != (row["name"], benchmark):
        raise Conflict("The draft changed while it was being finalized; check it again.")
    finalized_at = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    view = {**row, "history_end": report.history_end, "data_commit": commit, "component_name": report.component_name,
            "truth_points": report.truth_points, "prediction_length": report.prediction_length,
            "finalized_at": finalized_at}
    manifest = _manifest(benchmark_id, row["name"], replace(benchmark, data_commit=commit), report.built,
                         report.sources, view)
    target_preview = preview.build(benchmark, report.built)
    done = store.finalize(
        benchmark_id, data_commit=commit, component_name=report.component_name, truth_points=report.truth_points,
        prediction_length=report.prediction_length, history_end=report.history_end, materialized=manifest,
        target_preview=target_preview, finalized_at=finalized_at,
    )
    if not done:
        raise NotFound(f"Benchmark {benchmark_id} not found")


def materialize_final(benchmark_id: int) -> dict:
    """Generate and store the files of a final benchmark that has none or only an older layout (files below the benchmark id, or one object per file).

    The data is read at the benchmark's own pinned commit, so the result is what finalizing would have produced.

    Raises:
        NotFound / Conflict: Unknown, not final, or already has generated files.
        LoadError: The data at the pinned commit cannot be turned into the files.
    """
    row = _row(benchmark_id)
    if store.state(row) != "final":
        raise NotFound(f"Benchmark {benchmark_id} is not final")
    if (materialized_from_row(row) or {}).get("version", 1) >= 3:
        raise Conflict(f"Benchmark {benchmark_id} already has its generated object.")
    benchmark = store.benchmark_from_row(row)
    report = _evaluate(benchmark, _dataset(benchmark.dataset_qid), benchmark.data_commit, row["component_name"])
    if not report.ok:
        raise LoadError("; ".join(report.problems))
    manifest = _manifest(benchmark_id, row["name"], benchmark, report.built, report.sources, row)
    store.set_materialized(benchmark_id, manifest)
    return manifest


def store_recipe(benchmark_id: int) -> dict:
    """Keep (or replace) the description of how a final benchmark's files were generated with its manifest, in the
    current format; the sources default to the benchmark's target dataset.

    Raises:
        NotFound: Unknown, not final or without generated files.
    """
    row = _row(benchmark_id)
    manifest = materialized_from_row(row)
    if store.state(row) != "final" or not manifest:
        raise NotFound(f"Benchmark {benchmark_id} has no generated files")
    if not manifest.get("sources"):
        manifest["sources"] = [{"role": "target", "qid": row["dataset_qid"], "component": row["component_name"]}]
    manifest["recipe"] = recipe.describe(row, manifest)
    store.set_materialized(benchmark_id, manifest)
    return manifest


def set_description(benchmark_id: int, description: str | None) -> None:
    """Change the description, also of a final benchmark (empty clears it).

    Raises:
        NotFound: Unknown benchmark.
    """
    _row(benchmark_id)
    store.set_description(benchmark_id, (description or "").strip() or None)


def retire(benchmark_id: int, *, by: User) -> None:
    """Hide a benchmark from the lists; only its creator (``by``) or an admin may do this.

    A published draft (one with an object in lakeFS) is deleted (:func:`delete_draft`), so it leaves the catalog.

    Raises:
        Forbidden: ``by`` is neither the creator nor an admin.
        NotFound: Unknown or already retired.
    """
    row = _row(benchmark_id)
    _require_owner(row, by)
    if store.state(row) == "draft" and draft_qid_from_row(row):
        delete_draft(benchmark_id, by=by)
        return
    if not store.retire(benchmark_id):
        raise NotFound(f"Benchmark {benchmark_id} is already retired")


def publish_draft(benchmark_id: int, *, by: User) -> str:
    """Make a private draft (one made before drafts were objects) an object in lakeFS, which the catalog then
    shows; only its creator may do this (an admin, for a draft without a recorded creator). Publishing is
    permanent: the object's history stays retrievable after the draft is deleted.

    Returns:
        The QID of the new object.

    Raises:
        Forbidden: ``by`` may not publish this draft.
        NotFound: Unknown benchmark.
        Conflict: Already published, final or retired.
    """
    with objects.lock:
        row = _row(benchmark_id)
        if store.state(row) != "draft":
            raise NotDraft(f"Benchmark {benchmark_id} is final or retired; only a draft is published.")
        if draft_qid_from_row(row):
            raise Conflict(f"Benchmark {benchmark_id} is published already as {draft_qid_from_row(row)}.")
        if not may_finalize(row, by):
            raise Forbidden("Only the creator of this draft can publish it." if row.get("created_by") is not None
                            else "This draft has no recorded creator; only an admin can publish it.")
        creatorless = row.get("created_by") is None      # an admin publishes it and becomes its owner
        owner = objects.pseudonym(by.id) if creatorless else objects.owner_of(row)
        qid = _free_qid()
        files = objects.draft_files(qid, row, owner=owner)
        objects.commit(qid, files, f"{qid}: publish draft", metadata=_commit_metadata(by.id, "publish"))
        try:
            recorded = store.set_draft_qid(benchmark_id, qid, owner=owner if creatorless else None)
        except Exception:
            _undo(qid, files, "publish", by.id)
            raise
        if not recorded:
            _undo(qid, files, "publish", by.id)
            raise Conflict(f"Benchmark {benchmark_id} changed meanwhile; try again.")
    _start_sync()
    return qid


def delete_draft(benchmark_id: int, *, by: User) -> None:
    """Delete a draft: its object leaves the head of the lakeFS branch (its history stays retrievable), then the
    row is retired. Only the creator or an admin may do this; a benchmark that was ever finalized is never deleted.

    Raises:
        Forbidden: ``by`` is neither the creator nor an admin.
        NotFound: Unknown, or a draft that is retired already.
        Conflict: The benchmark was finalized.
    """
    with objects.lock:
        row = _row(benchmark_id)
        if row.get("finalized_at"):
            raise Conflict(f"Benchmark {benchmark_id} was finalized; a final benchmark is retired, not deleted.")
        _require_owner(row, by)
        if row.get("retired_at"):
            raise NotFound(f"Benchmark {benchmark_id} is already deleted")
        qid = draft_qid_from_row(row)
        if qid:     # lakeFS first: a failed retire leaves a draft without files, which a retry deletes
            objects.commit(qid, {}, f"{qid}: delete draft", delete=list(objects.paths(qid)),
                           metadata=_commit_metadata(by.id, "delete"))
        if not store.retire(benchmark_id):
            raise NotFound(f"Benchmark {benchmark_id} is already deleted")
    if qid:
        _start_sync()


def resolve_id(ref: str) -> int:
    """The id of the benchmark a caller named by its number or by its QID.

    Args:
        ref: The id (``3``) or the QID of the benchmark's object (``Q1792274309877``); a private draft has no QID.

    Raises:
        NotFound: No benchmark has this QID.
        DefinitionError: ``ref`` is neither a number nor a QID.
    """
    if re.fullmatch(r"-?[0-9]+", ref):
        return int(ref)
    if not re.fullmatch(r"[Qq][0-9]+", ref):
        raise DefinitionError(f"{ref!r} is neither a benchmark id (like 3) nor a QID (like Q1792274309877).")
    qid = ref.upper()
    for row in store.list_materialized():
        if (materialized_from_row(row) or {}).get("qid") == qid or draft_qid_from_row(row) == qid:
            return row["id"]
    raise NotFound(f"No benchmark has the QID {qid}.")


def get(benchmark_id: int, *, include_draft: bool = False) -> dict:
    """One benchmark row; never-finalized ones (drafts, retired drafts) only with ``include_draft``.

    Raises:
        NotFound: Unknown, or never finalized without ``include_draft``.
    """
    row = _row(benchmark_id)
    if not store.is_public(row) and not include_draft:
        raise NotFound(f"Benchmark {benchmark_id} not found")
    return row


def list_final() -> list[dict]:
    """Final, not retired benchmarks (public)."""
    return store.list_final()


def list_drafts() -> list[dict]:
    """Draft benchmarks (for logged-in users)."""
    return store.list_drafts()


def run_spec(benchmark_id: int) -> dict:
    """Everything the run workflow prefills for a final benchmark (no external call).

    Raises:
        NotFound: Unknown, draft or retired.
    """
    row = _row(benchmark_id)
    if store.state(row) != "final":
        raise NotFound(f"Benchmark {benchmark_id} is not final")
    benchmark = store.benchmark_from_row(row)
    manifest = materialized_from_row(row)
    if not manifest:
        raise NotFound(f"Benchmark {benchmark_id} has no generated input file yet")
    return {
        "benchmark_id": row["id"],
        "dataset_qid": benchmark.dataset_qid,
        "data_commit": benchmark.data_commit,
        "input_data_files": [[input_uri(manifest), benchmark.input_filename]],
        "data_transformation_sql": [""],          # the file is used as it is
        "config": {"prediction_length": benchmark.prediction_length, "prediction_offset": 0},
        "test_start": benchmark.test_start.isoformat(),
        "test_end": benchmark.test_end.isoformat(),
        "input_columns": manifest["input"]["columns"],
        "date_column": benchmark.date_column,
        "target_column": benchmark.target_column,
        "covariate_columns": [c for covariate in benchmark.covariates for c in covariate.output_columns()],
    }


def copy_as_draft(benchmark_id: int, created_by: int | None = None) -> int:
    """New draft with the same definition (the way to change a final benchmark); the copy is made by ``created_by``
    and is a new object with its own QID.

    A private draft (never finalized, no object in lakeFS; also a retired one) is not copied: the copy would
    publish its content. Its creator publishes it first.

    Raises:
        NotFound: Unknown benchmark.
        Conflict: The benchmark is a private draft.
        DefinitionError: No ``created_by``.
    """
    row = _row(benchmark_id)
    if not row.get("finalized_at") and draft_qid_from_row(row) is None:
        raise Conflict(f"Benchmark {benchmark_id} is a private draft; its creator must publish it first "
                       "before it can be copied.")
    benchmark = replace(store.benchmark_from_row(row), prediction_length=None, data_commit=None)
    suffix = " (copy)"
    name = row["name"][: 200 - len(suffix)] + suffix
    return _create_object(name, row.get("description"), benchmark, created_by)
