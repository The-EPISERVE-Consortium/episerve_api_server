"""Tests for the benchmark-definition store against a fake connection (no database)."""

from datetime import date

import pytest

from app.benchmarks import store
from app.benchmarks.definition import Benchmark
from app.benchmarks.errors import NotDraft
from tests.fakes import FakeConn

BENCH = Benchmark("Q1", "v", "datum", date(2026, 4, 1), date(2026, 9, 30), (("typ", "a"),),
                  history_start=date(2024, 1, 3), history_end=date(2026, 3, 25), input_filename="input.parquet")


def _use(monkeypatch, *results):
    conn = FakeConn(results)
    monkeypatch.setattr(store, "_connect", lambda: conn)
    return conn


def test_update_draft_reports_unknown_ids_and_refuses_final_or_retired(monkeypatch):
    _use(monkeypatch, ([], 0, None))
    assert store.update_draft(99, "x", None, BENCH) is False
    for state in ({"finalized_at": "2026-10-16 10:00:00", "retired_at": None},
                  {"finalized_at": None, "retired_at": "2026-10-16 10:00:00"}):
        conn = _use(monkeypatch, ([state], 1, None))
        with pytest.raises(NotDraft):
            store.update_draft(3, "x", None, BENCH)
        assert len(conn.executed) == 1 and conn.rolled and conn.commits == 0 and conn.closed


def test_finalize_sets_the_pin_once(monkeypatch):
    """Persist the data pin, manifest, and preview in the finalization transaction.

    Args:
        monkeypatch: Fixture replacing the database connection.
    """
    conn = _use(monkeypatch, ([{"finalized_at": None, "retired_at": None}], 1, None), ([], 1, None))
    assert store.finalize(3, data_commit="ab" * 32, component_name="d.parquet", truth_points=27,
                          prediction_length=27, history_end=date(2026, 3, 25)) is True
    update_sql, params = conn.executed[1]
    assert "finalized_at = COALESCE(%s, NOW())" in update_sql and "data_commit" in update_sql
    assert params == ("ab" * 32, "d.parquet", 27, 27, date(2026, 3, 25), None, None, None, 3)


def test_finalize_refuses_a_final_benchmark_and_reports_unknown_ids(monkeypatch):
    conn = _use(monkeypatch, ([{"finalized_at": "2026-10-16 10:00:00", "retired_at": None}], 1, None))
    with pytest.raises(NotDraft):
        store.finalize(3, data_commit="c", component_name="d", truth_points=1, prediction_length=1,
                       history_end=date(2026, 3, 25))
    assert len(conn.executed) == 1
    _use(monkeypatch, ([], 0, None))
    assert store.finalize(9, data_commit="c", component_name="d", truth_points=1, prediction_length=1,
                          history_end=date(2026, 3, 25)) is False


def test_lists_and_get_use_state_filters_and_count_active_entries(monkeypatch):
    conn = _use(monkeypatch, ([{"id": 1}], 1, None), ([{"id": 2}], 1, None), ([], 0, None))
    assert store.list_final() == [{"id": 1}]
    assert store.list_drafts() == [{"id": 2}]
    assert store.get(9) is None
    final_sql, draft_sql, get_sql = (c[0] for c in conn.executed)
    assert "finalized_at IS NOT NULL" in final_sql and "retired_at IS NULL" in final_sql
    assert "finalized_at IS NULL" in draft_sql and "retired_at IS NULL" in draft_sql
    assert "removed_at IS NULL" in final_sql and "WHERE b.id = %s" in get_sql


def test_state_and_benchmark_from_row():
    row = {"dataset_qid": "Q1", "target_column": "v", "date_column": "datum", "filters": None,
           "test_start": date(2026, 4, 1), "test_end": date(2026, 9, 30),
           "history_start": None, "history_end": date(2026, 3, 25), "input_filename": "input.parquet",
           "prediction_length": 27, "data_commit": "c" * 40, "finalized_at": "t", "retired_at": None}
    b = store.benchmark_from_row(row)
    assert (b.history_end, b.prediction_length, b.data_commit) == (date(2026, 3, 25), 27, "c" * 40)
    assert store.state({"finalized_at": None, "retired_at": None}) == "draft"
    assert store.state({"finalized_at": "t", "retired_at": None}) == "final"
    assert store.state({"finalized_at": "t", "retired_at": "t"}) == "retired"
    assert store.state({"finalized_at": None, "retired_at": "t"}) == "retired"


def test_no_function_ever_issues_a_delete(monkeypatch):
    conn = _use(monkeypatch)
    store.create_draft("n", None, BENCH)
    store.list_final()
    store.list_drafts()
    store.get(1)
    store.retire(1)
    assert conn.executed and all("DELETE" not in sql.upper() for sql, _ in conn.executed)


def test_is_public_means_finalized_whatever_retired_at_says():
    assert store.is_public({"finalized_at": "t", "retired_at": None})
    assert store.is_public({"finalized_at": "t", "retired_at": "t"})
    assert not store.is_public({"finalized_at": None, "retired_at": None})
    assert not store.is_public({"finalized_at": None, "retired_at": "t"})


def test_set_description_updates_any_benchmark(monkeypatch):
    conn = _use(monkeypatch, ([], 1, None))
    store.set_description(3, "Text")
    assert conn.executed[0][1] == ("Text", 3)
    assert "UPDATE benchmarks SET description" in conn.executed[0][0] and "finalized" not in conn.executed[0][0]


def test_target_preview_updates_only_a_missing_image_on_the_expected_final_manifest(monkeypatch):
    """Keep an image attachment from replacing concurrent manifest changes.

    Args:
        monkeypatch: Fixture supplying a fake database connection.
    """
    conn = _use(monkeypatch, ([], 1, None))
    assert store.set_target_preview(3, {"image": "png"}, expected_commit="ab" * 32)
    sql, params = conn.executed[0]
    assert "SET target_preview = %s" in sql and "SET materialized" not in sql
    assert "finalized_at IS NOT NULL" in sql and "retired_at IS NULL" in sql
    assert "$.commit" in sql and "AND target_preview IS NULL" in sql
    assert params == ('{"image": "png"}', 3, "ab" * 32)
    assert conn.commits == 1 and conn.closed
    _use(monkeypatch, ([], 0, None))
    assert not store.set_target_preview(3, {"image": "png"}, expected_commit="ab" * 32)


def test_create_draft_stores_the_creator(monkeypatch):
    conn = _use(monkeypatch, ([], 1, 7))
    assert store.create_draft("Flu", None, BENCH, created_by=18) == 7
    sql, params = conn.executed[0]
    assert "created_by" in sql and params[-1] == 18


def test_the_filters_are_stored_as_json_and_read_back():
    row = {"dataset_qid": "Q1", "target_column": "v", "date_column": "datum", "filters": '[["typ", "a"], ["age", "35-59"]]',
           "test_start": date(2026, 4, 1), "test_end": date(2026, 9, 30)}
    assert store.benchmark_from_row(row).filters == (("typ", "a"), ("age", "35-59"))
    assert store.benchmark_from_row({**row, "filters": None}).filters == ()
    bench = Benchmark("Q1", "v", "datum", date(2026, 4, 1), date(2026, 9, 30), (("typ", "a"), ("age", "35-59")))
    assert store._definition_params("n", None, bench)[5] == '[["typ", "a"], ["age", "35-59"]]'
    assert store._definition_params("n", None, Benchmark("Q1", "v", "datum", date(2026, 4, 1), date(2026, 9, 30)))[5] is None


def test_covariates_and_the_manifest_are_stored_as_json_and_read_back():
    """Keep covariates, file manifests, and target images in separate JSON columns."""
    import json
    from app.benchmarks.definition import Covariate, materialized_from_row, target_preview_from_row
    cov = Covariate("wetter", "Q2", "day", ("temp",), (("city", "Berlin"),), "sum")
    bench = Benchmark("Q1", "v", "datum", date(2026, 4, 1), date(2026, 9, 30), covariates=(cov,))
    stored = store._definition_params("n", None, bench)[-1]
    assert json.loads(stored) == [{"name": "wetter", "dataset_qid": "Q2", "date_column": "day", "columns": ["temp"],
                                   "filters": [["city", "Berlin"]], "aggregation": "sum"}]
    row = {"dataset_qid": "Q1", "target_column": "v", "date_column": "datum", "filters": None,
           "test_start": date(2026, 4, 1), "test_end": date(2026, 9, 30), "covariates": stored}
    assert store.benchmark_from_row(row).covariates == (cov,)
    assert store._definition_params("n", None, Benchmark("Q1", "v", "datum", date(2026, 4, 1), date(2026, 9, 30)))[-1] is None
    conn = _use(__import__("pytest").MonkeyPatch(), ([{"finalized_at": None, "retired_at": None}], 1, None), ([], 1, None))
    manifest = {"repo": "benchmarks", "commit": "c"}
    preview = {"image": "data:image/png;base64,preview", "mobile_image": "data:image/png;base64,mobile"}
    store.finalize(3, data_commit="ab" * 32, component_name="d.parquet", truth_points=1, prediction_length=1,
                   history_end=date(2026, 3, 25), materialized=manifest, target_preview=preview)
    assert json.loads(conn.executed[1][1][-4]) == manifest
    assert json.loads(conn.executed[1][1][-3]) == preview
    assert target_preview_from_row({"target_preview": conn.executed[1][1][-3]}) == preview
    assert materialized_from_row({"materialized": json.dumps(manifest)}) == manifest and materialized_from_row({}) is None



def test_create_draft_stores_the_qid_of_its_object(monkeypatch):
    import json
    conn = _use(monkeypatch, ([], 1, 7))
    assert store.create_draft("Flu", None, BENCH, created_by=18, qid="Q1792200000555") == 7
    sql, params = conn.executed[0]
    assert "materialized" in sql and params[-1] == 18
    assert json.loads(params[-2]) == {"draft_qid": "Q1792200000555"}
    conn = _use(monkeypatch, ([], 1, 8))
    store.create_draft("Flu", None, BENCH, created_by=18)
    assert conn.executed[0][1][-2] is None                          # a private draft (no object)


def test_set_draft_qid_only_on_a_private_draft(monkeypatch):
    import json
    conn = _use(monkeypatch, ([], 1, None))
    assert store.set_draft_qid(3, "Q1792200000555") is True
    sql, params = conn.executed[0]
    assert "SET materialized = %s" in sql and "materialized IS NULL" in sql
    assert "finalized_at IS NULL" in sql and "retired_at IS NULL" in sql
    assert json.loads(params[0]) == {"draft_qid": "Q1792200000555"} and params[1] == 3
    assert conn.commits == 1 and conn.closed
    _use(monkeypatch, ([], 0, None))
    assert store.set_draft_qid(3, "Q1792200000555") is False


def test_set_draft_qid_can_record_the_owner(monkeypatch):
    import json
    conn = _use(monkeypatch, ([], 1, None))
    assert store.set_draft_qid(3, "Q1792200000555", owner="episerve_user_9") is True
    assert json.loads(conn.executed[0][1][0]) == {"draft_qid": "Q1792200000555", "owner": "episerve_user_9"}
