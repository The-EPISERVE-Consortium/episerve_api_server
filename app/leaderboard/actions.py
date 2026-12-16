"""Add and remove leaderboard entries on final benchmarks, read stored boards.

This is the only place that writes the leaderboard. Scores are computed here, once,
when a run is added; reading a board only queries the database. Which runs are on a board
is recorded in lakeFS as well (:mod:`app.leaderboard.membership`): that file is written
first and the database row second, both under the lock of the benchmark objects.
"""

import logging

import pandas as pd
import requests

from app.benchmarks import objects, store as bstore
from app.benchmarks.definition import materialized_from_row
from app.benchmarks.errors import Conflict, NotFound
from app.clients import ckan as ckan_client
from app.config import settings
from app.leaderboard import loaders, membership, scoring, store
from app.leaderboard.entries import Benchmark
from app.leaderboard.loaders import LoadError
from app.leaderboard.service import Leaderboard, rank_entries
from app.users import User

logger = logging.getLogger(__name__)


def _final_benchmark(benchmark_id: int) -> dict:
    row = bstore.get(benchmark_id)
    if row is None or bstore.state(row) != "final":
        raise NotFound(f"Benchmark {benchmark_id} not found or not final")
    return row


def _manifest(row: dict) -> dict:
    """The generated files of a final benchmark."""
    manifest = materialized_from_row(row)
    if not manifest:
        raise NotFound(f"Benchmark {row['id']} has no generated input file yet")
    return manifest


def _object_qid(row: dict) -> str:
    """The QID of the object that holds the files of a final benchmark, and with them its leaderboard file."""
    qid = _manifest(row).get("qid")
    if not qid:
        raise Conflict(f"Benchmark {row['id']} has no object of its own to record its leaderboard in.")
    return qid


def _load_predictions(run: dict, benchmark: Benchmark) -> pd.DataFrame:
    resource_id = run.get("predictions_resource_id")
    if not resource_id:
        raise LoadError("run has no predictions.tsv in CKAN")
    try:
        records = ckan_client.get_datastore_records(resource_id)
    except (requests.RequestException, RuntimeError) as exc:
        raise LoadError("predictions could not be read from the CKAN DataStore") from exc
    return loaders.load_predictions(records, benchmark)


def add_run(benchmark_id: int, run_qid: str, *, by: User) -> int:
    """Score a model run against a final benchmark, record it in the leaderboard file and store the entry.

    A run that cannot be scored writes nothing, and a failed commit stores no entry. When the database write
    fails after the commit, adding the run again completes it.

    The truth is read from the benchmark's generated reference file (checked against its stored hash), and the run is
    accepted only if it read exactly the benchmark's generated input file, in the stored version, and nothing else.

    Returns:
        The new entry id.

    Raises:
        NotFound: Benchmark missing, draft or retired, or run unknown.
        Conflict: The run is already on the leaderboard, or the benchmark has no object of its own.
        objects.Pending: The benchmarks branch holds uncommitted changes.
        scoring.NotScorable: The run cannot be scored (reason in the message).
        LoadError: The truth cannot be read.
    """
    row = _final_benchmark(benchmark_id)
    _refuse_duplicate(benchmark_id, run_qid)
    _object_qid(row)
    benchmark = bstore.benchmark_from_row(row)
    run = next((r for r in ckan_client.list_model_runs() if r["qid"] == run_qid), None)
    if run is None:
        raise NotFound(f"Model run {run_qid!r} not found")
    manifest = _manifest(row)
    truth = loaders.truth_from_reference(manifest, benchmark)       # the benchmark's generated reference file
    entry = scoring.score_run(
        benchmark, run, truth, truth_commit=manifest["commit"], truth_as_of=row["finalized_at"],
        load_predictions=_load_predictions,
        load_params=lambda qid: loaders.fetch_run_params(qid, settings.doip_url),
        manifest=manifest,
    )
    with objects.lock:
        qid = _object_qid(_final_benchmark(benchmark_id))     # scoring took a while: it may be retired by now
        _refuse_duplicate(benchmark_id, run_qid)
        membership.add(qid, run_qid, by.id)
        try:
            return store.add_entry(benchmark_id, entry)
        except store.DuplicateEntry as exc:
            raise Conflict(str(exc)) from exc


def _refuse_duplicate(benchmark_id: int, run_qid: str) -> None:
    if run_qid in {e.run_qid for e in store.list_entries(benchmark_id)}:
        raise Conflict(f"Run {run_qid} is already on this leaderboard.")


def remove_entry(benchmark_id: int, entry_id: int, *, by: User) -> None:
    """Take the entry's run out of the leaderboard file, then soft-remove the entry (recompute by adding the run again).

    A failed commit leaves the entry as it is. When the database write fails after the commit, removing the
    entry again completes it.

    Raises:
        NotFound: No active entry with that id on the benchmark.
        Conflict: The benchmark has no object of its own.
        objects.Pending: The benchmarks branch holds uncommitted changes.
    """
    missing = f"Entry {entry_id} not found on benchmark {benchmark_id}"
    with objects.lock:
        row = bstore.get(benchmark_id)
        if row is None:
            raise NotFound(missing)
        entry = next((e for e in store.list_entries(benchmark_id) if e.entry_id == entry_id), None)
        if entry is None:
            raise NotFound(missing)
        membership.remove(_object_qid(row), entry.run_qid, by=by.id)
        if not store.remove_entry(benchmark_id, entry_id):
            raise NotFound(missing)


def read_leaderboard(benchmark_id: int, rank_by: str = "mae", best_per_model: bool = True) -> Leaderboard:
    """The stored, ranked board; database only.

    Raises:
        NotFound: Unknown benchmark or one that was never finalized (retired drafts included).
        ValueError: Unknown ``rank_by``.
    """
    row = bstore.get(benchmark_id)
    if row is None or not bstore.is_public(row):
        raise NotFound(f"Benchmark {benchmark_id} not found")
    entries = store.list_entries(benchmark_id)
    ranked = rank_entries(entries, rank_by, best_per_model)
    return Leaderboard(
        benchmark=bstore.benchmark_from_row(row), rank_by=rank_by, truth_points=row["truth_points"] or 0,
        truth_as_of=max((e.truth_as_of for e in entries), default=""), entries=ranked,
        name=row["name"], benchmark_id=row["id"],
        input_columns=list((materialized_from_row(row) or {}).get("input", {}).get("columns") or []),
    )


def best_entries(benchmark_ids: list[int]) -> dict[int, dict]:
    """The best entry of each benchmark that has entries (database only).

    Ranked by MAE; if no entry has one, by interval score.

    Returns:
        ``{benchmark_id: {"model_name", "metric", "value"}}``; benchmarks without a usable entry are absent.
    """
    best = {}
    for benchmark_id, entries in store.list_scores(benchmark_ids).items():
        for metric in ("mae", "interval_score"):
            ranked = [e for e in rank_entries(entries, metric, False) if e.metrics.get(metric) is not None]
            if ranked:
                best[benchmark_id] = {"model_name": ranked[0].model_name, "metric": metric,
                                      "value": ranked[0].metrics[metric]}
                break
    return best


def candidates(benchmark_id: int) -> list[dict]:
    """Runs that read the benchmark's input file with the reason each cannot be added (None if it can)."""
    row = _final_benchmark(benchmark_id)
    active = {e.run_qid for e in store.list_entries(benchmark_id)}
    return scoring.candidate_runs(
        ckan_client.list_model_runs(), active, _manifest(row),
        load_params=lambda qid: loaders.fetch_run_params(qid, settings.doip_url),
    )


def read_input_history(benchmark_id: int, run_qid: str) -> list[dict]:
    """Read optional target history from a scored run's pinned benchmark input.

    Args:
        benchmark_id: Public benchmark containing the stored run.
        run_qid: Identifier of the scored run whose input should be displayed.

    Returns:
        Target values within the run's recorded input history window. Legacy runs
        replay their saved transformation against their pinned processed source.

    Raises:
        NotFound: Benchmark or scored run does not exist.
        LoadError: Input pins differ from the scored run, or input cannot be read.
    """
    row = bstore.get(benchmark_id)
    if row is None or not bstore.is_public(row):
        raise NotFound(f"Benchmark {benchmark_id} not found")
    entry = next((item for item in store.list_entries(benchmark_id) if item.run_qid == run_qid), None)
    if entry is None:
        raise NotFound("Run not found")
    manifest = materialized_from_row(row)
    if not manifest or manifest["commit"] != entry.truth_commit:
        if entry.truth_commit == row.get("data_commit") and row.get("component_name"):
            return loaders.legacy_input_history(entry, bstore.benchmark_from_row(row), row["component_name"], settings.doip_url)
        raise LoadError("The run's data version differs from the benchmark's frozen input.")
    return loaders.run_input_history(manifest, bstore.benchmark_from_row(row), entry, settings.doip_url)
