import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response

from app.auth import optional_user, require_right
from app.users import User
from app.benchmarks import actions as bactions, objects as bobjects, store as bstore
from app.benchmarks.errors import InvalidDraft
from app.benchmarks.definition import (
    DefinitionError, covariates_from_row, draft_qid_from_row, filters_from_row, materialized_from_row, object_url,
)
from app.leaderboard import actions as lactions
from app.leaderboard.loaders import LoadError
from app.leaderboard.scoring import NotScorable
from app.schemas import (
    BenchmarkCreate, BenchmarkEntryOut, BenchmarkLeaderboardOut, BenchmarkOut, BenchmarkPatch, CheckReportOut, DescriptionIn,
    EntryCreate, EntryCreated, RunSpecOut,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/benchmarks", tags=["benchmarks"])


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, (bactions.NotFound, lactions.NotFound)):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, bactions.Forbidden):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (bactions.Conflict, lactions.Conflict, bobjects.Pending)):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, (LoadError, NotScorable, DefinitionError, InvalidDraft)):
        return HTTPException(status_code=422, detail=str(exc))
    logger.exception("benchmarks request failed")
    return HTTPException(status_code=502, detail="The benchmarks database or data storage is unavailable.")


def benchmark_ref(
    benchmark_id: str = Path(description="The benchmark's id (`3`) or its QID (`Q1792274309877`); a private draft has no QID"),
) -> int:
    """The id of the benchmark named in the path, which may be its id or its QID."""
    try:
        return bactions.resolve_id(benchmark_id)
    except Exception as e:
        raise _http(e)


BenchmarkId = Annotated[int, Depends(benchmark_ref)]


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def _single_filter(column: str | None, value: str | None) -> list[dict]:
    """The older ``filter_column`` / ``filter_value`` pair as a list of filters."""
    return [{"column": column, "value": value or ""}] if column else []


def _patch_fields(request: BenchmarkPatch) -> dict:
    """The fields sent in a PATCH; the older filter pair is turned into ``filters`` unless ``filters`` is sent."""
    fields = request.model_dump(exclude_unset=True)
    if "filters" not in fields and ("filter_column" in fields or "filter_value" in fields):
        fields["filters"] = _single_filter(fields.get("filter_column"), fields.get("filter_value"))
    fields.pop("filter_column", None)
    fields.pop("filter_value", None)
    return fields


def _generated_files(row: dict) -> dict | None:
    """Add pinned download URLs to data and definition component metadata.

    Args:
        row: Stored benchmark with an optional generated-file manifest.

    Returns:
        Component metadata with download URLs, or None when no files exist.
    """
    manifest = materialized_from_row(row)
    if not manifest or manifest.get("version", 1) < 2:
        return manifest
    return {**manifest, **{kind: {**manifest[kind], "url": object_url(manifest, kind)}
                          for kind in ("input", "reference", "definition") if kind in manifest}}


def _benchmark_out(row: dict) -> BenchmarkOut:
    return BenchmarkOut(
        id=row["id"], qid=draft_qid_from_row(row) or (materialized_from_row(row) or {}).get("qid"),
        name=row["name"], state=bstore.state(row), description=row.get("description"),
        created_by=row.get("created_by_name"),
        dataset_qid=row["dataset_qid"], target_column=row["target_column"],
        date_column=row["date_column"], filter_column=(filters_from_row(row) or [(None, None)])[0][0],
        filter_value=(filters_from_row(row) or [(None, None)])[0][1],
        filters=[{"column": c, "value": v} for c, v in filters_from_row(row)],
        covariates=[
            {"name": c.name, "dataset_qid": c.dataset_qid, "date_column": c.date_column, "columns": list(c.columns),
             "filters": [{"column": col, "value": val} for col, val in c.filters], "aggregation": c.aggregation}
            for c in covariates_from_row(row)
        ],
        generated_files=_generated_files(row),
        test_start=row["test_start"].isoformat(),
        test_end=row["test_end"].isoformat(), history_start=_iso(row.get("history_start")),
        history_end=_iso(row.get("history_end")), input_filename=row.get("input_filename") or "input.parquet",
        prediction_length=row.get("prediction_length"), truth_points=row.get("truth_points"),
        data_commit=row.get("data_commit"), entry_count=row.get("entry_count"), created_at=str(row["created_at"]),
        finalized_at=str(row["finalized_at"]) if row.get("finalized_at") else None,
        retired_at=str(row["retired_at"]) if row.get("retired_at") else None,
    )


@router.get("", response_model=list[BenchmarkOut])
def list_benchmarks():
    """Final benchmarks with their entry counts (database only)."""
    try:
        return [_benchmark_out(row) for row in bactions.list_final()]
    except Exception as e:
        raise _http(e)


@router.get("/drafts", response_model=list[BenchmarkOut], dependencies=[Depends(require_right("benchmarks"))])
def list_drafts():
    """Draft benchmarks (logged-in users only)."""
    try:
        return [_benchmark_out(row) for row in bactions.list_drafts()]
    except Exception as e:
        raise _http(e)


@router.get("/{benchmark_id}", response_model=BenchmarkOut)
def get_benchmark(benchmark_id: BenchmarkId, user=Depends(optional_user)):
    """One benchmark; a draft is visible only to users with the benchmarks right."""
    try:
        return _benchmark_out(bactions.get(benchmark_id, include_draft=bool(user and user.can("benchmarks"))))
    except Exception as e:
        raise _http(e)


@router.get("/{benchmark_id}/run-spec", response_model=RunSpecOut, response_model_exclude_none=True)
def get_run_spec(benchmark_id: BenchmarkId):
    """Everything needed to run a model on a final benchmark."""
    try:
        return bactions.run_spec(benchmark_id)
    except Exception as e:
        raise _http(e)


@router.get("/{benchmark_id}/leaderboard", response_model=BenchmarkLeaderboardOut)
def get_leaderboard(
    benchmark_id: BenchmarkId,
    rank_by: Literal["mae", "rmse", "coverage", "interval_score"] = "mae",
    all_runs: bool = Query(False, description="Show every entry instead of the best entry per model"),
):
    """The stored, ranked leaderboard of a benchmark (database only)."""
    try:
        row = bactions.get(benchmark_id, include_draft=False)
        board = lactions.read_leaderboard(benchmark_id, rank_by, not all_runs)
    except Exception as e:
        raise _http(e)
    entries = [
        BenchmarkEntryOut(
            rank=i, entry_id=e.entry_id, run_qid=e.run_qid, model_name=e.model_name, docker_tag=e.docker_tag,
            params=e.params, used_columns=e.used_columns, history_start=e.history_start.isoformat() if e.history_start else None,
            history_end=e.history_end.isoformat(), run_timestamp=e.run_timestamp, n_scored=e.n_scored,
            n_expected=e.n_expected, metrics=e.metrics, points=e.points, truth_commit=e.truth_commit,
            truth_as_of=e.truth_as_of, scored_at=e.scored_at,
        )
        for i, e in enumerate(board.entries, start=1)
    ]
    return BenchmarkLeaderboardOut(
        benchmark=_benchmark_out(row), rank_by=rank_by,
        best=entries[0].model_name if entries else None, entries=entries,
    )


@router.post("", response_model=BenchmarkOut, status_code=201)
def create_benchmark(request: BenchmarkCreate, user: User = Depends(require_right("benchmarks"))):
    """Create a draft benchmark; any number of equality filters (`filters`) select its series."""
    try:
        filters = request.filters if request.filters is not None else _single_filter(
            request.filter_column, request.filter_value)
        benchmark_id = bactions.create_draft(
            name=request.name, description=request.description, dataset_qid=request.dataset_qid,
            target_column=request.target_column, date_column=request.date_column,
            test_start=request.test_start, test_end=request.test_end, filters=filters,
            history_start=request.history_start,
            history_end=request.history_end, input_filename=request.input_filename, created_by=user.id,
            covariates=request.covariates,
        )
        return _benchmark_out(bactions.get(benchmark_id, include_draft=True))
    except Exception as e:
        raise _http(e)


@router.patch("/{benchmark_id}", response_model=BenchmarkOut)
def update_benchmark(benchmark_id: BenchmarkId, request: BenchmarkPatch, user: User = Depends(require_right("benchmarks"))):
    """Change fields of a draft (only the fields sent; null clears an optional field); only its creator or an admin."""
    try:
        bactions.update_draft(benchmark_id, by=user, **_patch_fields(request))
        return _benchmark_out(bactions.get(benchmark_id, include_draft=True))
    except Exception as e:
        raise _http(e)


@router.put("/{benchmark_id}/description", response_model=BenchmarkOut, dependencies=[Depends(require_right("admin"))])
def set_description(benchmark_id: BenchmarkId, request: DescriptionIn):
    """Change the description of a benchmark in any state (admins only; empty clears it)."""
    try:
        bactions.set_description(benchmark_id, request.description)
        return _benchmark_out(bactions.get(benchmark_id, include_draft=True))
    except Exception as e:
        raise _http(e)


@router.post("/{benchmark_id}/check", response_model=CheckReportOut, dependencies=[Depends(require_right("benchmarks"))])
def check_benchmark(benchmark_id: BenchmarkId):
    """Check a draft against the current data without changing it."""
    try:
        report = bactions.check(benchmark_id)
    except Exception as e:
        raise _http(e)
    return CheckReportOut(
        ok=report.ok, problems=report.problems, warnings=report.warnings, data_commit=report.data_commit,
        component_name=report.component_name, truth_points=report.truth_points,
        history_end=_iso(report.history_end), last_history_date=_iso(report.last_history_date),
        prediction_length=report.prediction_length, frequency_days=report.frequency_days,
        columns=report.columns, missing=report.missing, input_rows=report.input_rows,
    )


@router.post("/{benchmark_id}/finalize", response_model=BenchmarkOut)
def finalize_benchmark(benchmark_id: BenchmarkId, user: User = Depends(require_right("benchmarks"))):
    """Pin a draft to the current data and make it final (only its creator may)."""
    try:
        bactions.finalize(benchmark_id, by=user)
        return _benchmark_out(bactions.get(benchmark_id, include_draft=True))
    except Exception as e:
        raise _http(e)


@router.post("/{benchmark_id}/copy", response_model=BenchmarkOut, status_code=201)
def copy_benchmark(benchmark_id: BenchmarkId, user: User = Depends(require_right("benchmarks"))):
    """Copy a benchmark as a new draft (the copy belongs to the user who made it)."""
    try:
        return _benchmark_out(bactions.get(bactions.copy_as_draft(benchmark_id, user.id), include_draft=True))
    except Exception as e:
        raise _http(e)


@router.post("/{benchmark_id}/entries", response_model=EntryCreated, status_code=201)
def add_entry(benchmark_id: BenchmarkId, request: EntryCreate, user: User = Depends(require_right("admin"))):
    """Score a model run against the benchmark and store the result (admins only)."""
    try:
        return EntryCreated(entry_id=lactions.add_run(benchmark_id, request.run_qid, by=user))
    except Exception as e:
        raise _http(e)


@router.delete("/{benchmark_id}/entries/{entry_id}", status_code=204)
def remove_entry(benchmark_id: BenchmarkId, entry_id: int, user: User = Depends(require_right("admin"))):
    """Remove an entry (soft); add the run again to recompute it (admins only)."""
    try:
        lactions.remove_entry(benchmark_id, entry_id, by=user)
    except Exception as e:
        raise _http(e)
    return Response(status_code=204)


@router.post("/{benchmark_id}/publish", response_model=BenchmarkOut)
def publish_benchmark(benchmark_id: BenchmarkId, user: User = Depends(require_right("benchmarks"))):
    """Publish a private draft (made before drafts were objects): it becomes an object with a QID in lakeFS and
    appears in the catalog marked as a draft. Only its creator may; publishing is permanent."""
    try:
        bactions.publish_draft(benchmark_id, by=user)
        return _benchmark_out(bactions.get(benchmark_id, include_draft=True))
    except Exception as e:
        raise _http(e)


@router.delete("/{benchmark_id}", status_code=204)
def delete_benchmark(benchmark_id: BenchmarkId, user: User = Depends(require_right("benchmarks"))):
    """Delete a draft (its creator or an admin): it leaves lakeFS and the catalog; its history stays retrievable.
    A benchmark that was ever finalized is not deleted (409); retire it instead."""
    try:
        bactions.delete_draft(benchmark_id, by=user)
    except Exception as e:
        raise _http(e)
    return Response(status_code=204)


@router.post("/{benchmark_id}/retire", status_code=204)
def retire_benchmark(benchmark_id: BenchmarkId, user: User = Depends(require_right("benchmarks"))):
    """Hide a benchmark from the list (only its creator or an admin); a published draft is deleted."""
    try:
        bactions.retire(benchmark_id, by=user)
    except Exception as e:
        raise _http(e)
    return Response(status_code=204)
