"""Tests for the leaderboard write path with every external system faked."""

import json
from datetime import date

import pandas as pd
import pytest

from app.leaderboard import actions
from app.leaderboard.scoring import NotScorable
from app.leaderboard.service import Entry
from tests.conftest import ADMIN

COMMIT = "0123abcd" * 8
DATES = pd.to_datetime(["2022-01-05", "2022-01-12"])
MANIFEST = {"version": 1, "qid": "Q1791000000001", "repo": "benchmarks", "branch": "main", "commit": "ee" * 32,
            "input": {"qid": "Q1791000000001", "component": "input.parquet", "columns": ["datum", "v"], "first_date": "2021-01-06",
                      "last_date": "2021-12-29"},
            "reference": {"qid": "Q1791000000002", "component": "reference.parquet", "sha256": "ab" * 32, "rows": 2}}
SOURCE = "https://doip.example/doip/retrieve/Q1791000000001/input.parquet?version=" + "ee" * 32
ROW = {"id": 3, "name": "Flu", "dataset_qid": "Q1", "target_column": "v", "date_column": "datum",
       "filters": None, "test_start": date(2022, 1, 1),
       "test_end": date(2022, 1, 31), "truth_points": 2, "created_at": "t", "retired_at": None,
       "entry_count": 0}
FINAL_ROW = {**ROW, "finalized_at": "2026-10-16 11:00:00", "data_commit": COMMIT, "component_name": "d.parquet",
             "history_start": None, "history_end": date(2021, 12, 31), "input_filename": "input.parquet",
             "prediction_length": 2, "description": None, "materialized": json.dumps(MANIFEST)}
RUN = {"qid": "Q10", "model_name": "timesfm", "docker_tag": "latest", "status": "success",
       "input_sources": [SOURCE], "run_timestamp": "2026-01-01T00:00:00Z", "predictions_resource_id": "res"}


@pytest.fixture
def world(monkeypatch):
    """Fake CKAN, loaders and store; record what is written."""
    log = {"stored": [], "removed": [], "truth_calls": []}
    monkeypatch.setattr(actions.ckan_client, "list_model_runs", lambda: [RUN])
    monkeypatch.setattr(actions.ckan_client, "get_datastore_records",
                        lambda rid: [{"datum": "2022-01-05", "v": "11"}, {"datum": "2022-01-12", "v": "21"}])
    monkeypatch.setattr(actions.bstore, "get", lambda bid: dict(FINAL_ROW) if bid == 3 else None)

    def truth_from_reference(manifest, bench):
        log["truth_calls"].append(manifest)
        return pd.DataFrame({"date": DATES, "truth": [10.0, 20.0]})

    monkeypatch.setattr(actions.loaders, "truth_from_reference", truth_from_reference)
    monkeypatch.setattr(actions.loaders, "fetch_run_params", lambda qid, base: {"history_length": 91})
    monkeypatch.setattr(actions.store, "list_entries", lambda bid: list(log["stored"]))

    def add(bid, entry):
        log["stored"].append(entry)
        return 42

    monkeypatch.setattr(actions.store, "add_entry", add)
    monkeypatch.setattr(actions.membership, "add", lambda qid, run_qid, by: "head")           # tested in
    monkeypatch.setattr(actions.membership, "remove", lambda qid, run_qid, by=None: "head")   # test_leaderboard_membership
    monkeypatch.setattr(actions.store, "remove_entry", lambda bid, eid: log["removed"].append(eid) or eid == 9)
    return log


def test_add_run_scores_against_the_reference_file_and_stores(world):
    assert actions.add_run(3, "Q10", by=ADMIN) == 42
    entry = world["stored"][0]
    assert world["truth_calls"] == [MANIFEST]
    assert entry.run_qid == "Q10" and entry.truth_commit == "ee" * 32           # the benchmarks repo commit
    assert entry.truth_as_of == "2026-10-16 11:00:00"
    assert entry.params == {"history_length": 91} and entry.metrics["mae"] == pytest.approx(1.0)
    assert (entry.history_start, entry.history_end) == (date(2021, 1, 6), date(2021, 12, 29))


def test_add_run_unknown_benchmark_retired_benchmark_and_unknown_run(world, monkeypatch):
    with pytest.raises(actions.NotFound):
        actions.add_run(99, "Q10", by=ADMIN)
    monkeypatch.setattr(actions.bstore, "get", lambda bid: {**FINAL_ROW, "retired_at": "2026-10-01 00:00:00"})
    with pytest.raises(actions.NotFound):
        actions.add_run(3, "Q10", by=ADMIN)
    monkeypatch.setattr(actions.bstore, "get", lambda bid: dict(FINAL_ROW))
    with pytest.raises(actions.NotFound):
        actions.add_run(3, "Q404", by=ADMIN)


def test_add_run_duplicate_is_a_conflict_before_any_heavy_work(world, monkeypatch):
    world["stored"].append(Entry("Q10", "timesfm", "", {}, None, date(2021, 12, 31), "", 2, 2, {}, []))

    def must_not_run(*args, **kwargs):
        raise AssertionError("no external call expected before the duplicate check")

    monkeypatch.setattr(actions.ckan_client, "list_model_runs", must_not_run)
    monkeypatch.setattr(actions.loaders, "truth_from_reference", must_not_run)
    with pytest.raises(actions.Conflict):
        actions.add_run(3, "Q10", by=ADMIN)


def test_add_run_stores_nothing_when_the_truth_cannot_be_read(world, monkeypatch):
    def boom(manifest, bench):
        raise RuntimeError("lakeFS down")

    monkeypatch.setattr(actions.loaders, "truth_from_reference", boom)
    with pytest.raises(RuntimeError):
        actions.add_run(3, "Q10", by=ADMIN)
    assert world["stored"] == []


def test_add_run_cannot_be_scored_propagates_and_stores_nothing(world, monkeypatch):
    monkeypatch.setattr(actions.ckan_client, "list_model_runs", lambda: [{**RUN, "status": "failed"}])
    with pytest.raises(NotScorable, match="failed"):
        actions.add_run(3, "Q10", by=ADMIN)
    assert world["stored"] == []


def test_a_run_that_read_another_input_besides_the_file_is_refused(world, monkeypatch):
    other = {**RUN, "input_sources": [SOURCE, "https://doip.example/doip/retrieve/Q1/d.parquet"]}
    monkeypatch.setattr(actions.ckan_client, "list_model_runs", lambda: [other])
    with pytest.raises(NotScorable, match="exactly that file"):
        actions.add_run(3, "Q10", by=ADMIN)
    assert world["stored"] == []


def test_a_benchmark_without_generated_files_cannot_take_entries(world, monkeypatch):
    monkeypatch.setattr(actions.bstore, "get", lambda bid: {**FINAL_ROW, "materialized": None})
    with pytest.raises(actions.NotFound, match="generated input file"):
        actions.add_run(3, "Q10", by=ADMIN)


def test_remove_entry(world):
    for entry_id in (9, 10):   # 10 is gone by the time the row is written
        world["stored"].append(Entry(f"Q{entry_id}", "timesfm", "", {}, None, date(2021, 12, 31), "", 2, 2, {}, [],
                                     entry_id=entry_id))
    actions.remove_entry(3, 9, by=ADMIN)
    with pytest.raises(actions.NotFound):
        actions.remove_entry(3, 10, by=ADMIN)
    assert world["removed"] == [9, 10]


def test_read_leaderboard_uses_only_the_database(world, monkeypatch):
    def external(*args, **kwargs):
        raise AssertionError("reads must not call CKAN, DOIP or lakeFS")

    monkeypatch.setattr(actions.ckan_client, "list_model_runs", external)
    monkeypatch.setattr(actions.ckan_client, "list_processed_datasets", external)
    low = Entry("Q10", "a", "", {}, None, date(2021, 12, 31), "", 2, 2,
                {"mae": 1.0, "rmse": None, "coverage": None, "interval_score": None}, [],
                truth_as_of="2026-10-14", truth_commit=COMMIT)
    high = Entry("Q11", "b", "", {}, None, date(2021, 12, 31), "", 2, 2,
                 {"mae": 3.0, "rmse": None, "coverage": None, "interval_score": None}, [], truth_as_of="2026-10-10")
    world["stored"].extend([high, low])
    board = actions.read_leaderboard(3, "mae")
    assert [e.run_qid for e in board.entries] == ["Q10", "Q11"]
    assert (board.name, board.benchmark_id, board.truth_points, board.truth_as_of) == ("Flu", 3, 2, "2026-10-14")


def test_a_removed_run_can_be_added_again(world, monkeypatch):
    stored = {}

    def add(bid, entry):
        entry.entry_id = 7
        stored[7] = entry
        return 7

    monkeypatch.setattr(actions.store, "add_entry", add)
    monkeypatch.setattr(actions.store, "list_entries", lambda bid: list(stored.values()))

    def remove(bid, eid):
        return stored.pop(eid, None) is not None

    monkeypatch.setattr(actions.store, "remove_entry", remove)
    assert actions.add_run(3, "Q10", by=ADMIN) == 7
    with pytest.raises(actions.Conflict):
        actions.add_run(3, "Q10", by=ADMIN)
    actions.remove_entry(3, 7, by=ADMIN)
    assert stored == {}
    assert actions.add_run(3, "Q10", by=ADMIN) == 7
    assert stored[7].run_qid == "Q10"


def test_add_run_requires_a_final_benchmark(world, monkeypatch):
    monkeypatch.setattr(actions.bstore, "get", lambda bid: {**FINAL_ROW, "finalized_at": None, "data_commit": None})
    with pytest.raises(actions.NotFound):
        actions.add_run(3, "Q10", by=ADMIN)                                    # draft
    monkeypatch.setattr(actions.bstore, "get", lambda bid: {**FINAL_ROW, "retired_at": "t"})
    with pytest.raises(actions.NotFound):
        actions.add_run(3, "Q10", by=ADMIN)                                    # retired


def test_read_leaderboard_hides_drafts_but_shows_retired_boards(world, monkeypatch):
    monkeypatch.setattr(actions.bstore, "get", lambda bid: {**FINAL_ROW, "finalized_at": None, "data_commit": None})
    with pytest.raises(actions.NotFound):
        actions.read_leaderboard(3)
    monkeypatch.setattr(actions.bstore, "get", lambda bid: {**FINAL_ROW, "retired_at": "t"})
    assert actions.read_leaderboard(3).name == FINAL_ROW["name"]


def test_best_entries_ranks_by_mae_and_falls_back_to_interval_score(monkeypatch):
    from app.leaderboard import actions, store
    from app.leaderboard.service import Entry

    def entry(model, **metrics):
        return Entry(run_qid="", model_name=model, docker_tag="", params={}, history_start=None,
                     history_end=None, run_timestamp="", n_scored=0, n_expected=0,
                     metrics={"mae": None, "rmse": None, "coverage": None, "interval_score": None, **metrics})

    monkeypatch.setattr(store, "list_scores", lambda ids: {
        1: [entry("a", mae=1.0, interval_score=5.0), entry("b", mae=9.0, interval_score=3.0)],
        2: [entry("c", mae=2.0), entry("d", mae=1.5)],
        3: [entry("e")],
        4: [entry("f", interval_score=4.0), entry("g", interval_score=2.0)],
    })
    best = actions.best_entries([1, 2, 3, 4])
    assert best[1] == {"model_name": "a", "metric": "mae", "value": 1.0}
    assert best[2] == {"model_name": "d", "metric": "mae", "value": 1.5}
    assert 3 not in best
    assert best[4] == {"model_name": "g", "metric": "interval_score", "value": 2.0}


def test_candidates_list_runs_that_read_the_input_file(world):
    assert [(c["qid"], c["reason"]) for c in actions.candidates(3)] == [("Q10", None)]
    world["stored"].append(Entry("Q10", "timesfm", "", {}, None, date(2021, 12, 31), "", 2, 2, {}, []))
    assert [(c["qid"], c["reason"]) for c in actions.candidates(3)] == [("Q10", "already on this leaderboard")]


def test_read_input_history_requires_the_same_pin_as_the_stored_run(monkeypatch, world):
    """Reject mismatched run versions before accessing any input file.

    Args:
        monkeypatch: Fixture replacing stored entries and the input loader.
        world: Existing public benchmark fixture.
    """
    entry = Entry("Q10", "timesfm", "latest", {}, None, date(2021, 12, 31), "", 2, 2, {},
                  truth_commit=MANIFEST["commit"])
    monkeypatch.setattr(actions.store, "list_entries", lambda bid: [entry])
    calls = []
    monkeypatch.setattr(actions.loaders, "run_input_history", lambda *args: calls.append(args) or [{"date": "2021-12-31", "value": 2.0}])
    assert actions.read_input_history(3, "Q10") == [{"date": "2021-12-31", "value": 2.0}]
    assert calls[0][0] == MANIFEST and calls[0][2] is entry
    calls.clear()
    entry.truth_commit = "ff" * 32
    with pytest.raises(actions.LoadError, match="version"):
        actions.read_input_history(3, "Q10")
    assert not calls
    with pytest.raises(actions.NotFound):
        actions.read_input_history(3, "Q999")


@pytest.mark.parametrize("manifest", [MANIFEST, None])
def test_legacy_run_history_uses_the_original_source_commit(monkeypatch, world, manifest):
    """Dispatch a pre-generated-input run to its verified saved input recipe.

    Args:
        monkeypatch: Fixture replacing stored entries and history readers.
        world: Public finalized benchmark fixture.
        manifest: Generated files present after migration, or absent on older rows.
    """
    monkeypatch.setattr(actions.bstore, "get", lambda bid: {**FINAL_ROW, "materialized": manifest})
    entry = Entry("Q10", "timesfm", "latest", {}, None, date(2021, 12, 31), "", 2, 2, {}, truth_commit=COMMIT)
    monkeypatch.setattr(actions.store, "list_entries", lambda bid: [entry])
    calls = []
    monkeypatch.setattr(actions.loaders, "legacy_input_history", lambda *args: calls.append(args) or [{"date": "2021-12-31", "value": 2.0}])
    assert actions.read_input_history(3, "Q10") == [{"date": "2021-12-31", "value": 2.0}]
    assert calls[0][0] is entry and calls[0][2] == "d.parquet"
