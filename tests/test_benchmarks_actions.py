"""Tests for designing, checking and finalizing benchmarks with every external system faked."""

import json
from datetime import date, timedelta
from io import BytesIO

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.benchmarks import actions
from app.benchmarks.definition import DefinitionError, input_uri
from app.leaderboard.loaders import LoadError
from tests.fakes import make_user

COMMIT = "0123abcd" * 8
CREATOR = make_user(7, ("benchmarks",), email="creator@example.org")
OTHER = make_user(8, ("benchmarks",), email="other@example.org")
ADMIN_USER = make_user(9, ("admin",), email="admin@example.org")
DATASET = {"qid": "Q1", "name": "Wastewater", "last_modified": "2026-10-14",
           "components": [{"name": "d.parquet", "url": "https://doip.example/doip/retrieve/Q1/d.parquet"}]}


def _parquet(typ="Influenza A+B"):
    dates = [date(2025, 10, 1) + timedelta(days=7 * i) for i in range(53)]         # weekly Wednesdays
    frame = pd.DataFrame({"datum": [d.isoformat() for d in dates], "v": [float(i) for i in range(53)], "typ": typ})
    buffer = BytesIO()
    pq.write_table(pa.Table.from_pandas(frame), buffer)
    return buffer.getvalue()


WEATHER_DATASET = {"qid": "Q2", "name": "Weather", "last_modified": "2026-10-14",
                   "components": [{"name": "w.parquet", "url": "https://doip.example/doip/retrieve/Q2/w.parquet"}]}


def _weather():
    days = [date(2025, 10, 1) + timedelta(days=i) for i in range(400)]
    frame = pd.DataFrame({"day": [d.isoformat() for d in days], "temp": [float(i) for i in range(400)]})
    buffer = BytesIO()
    pq.write_table(pa.Table.from_pandas(frame), buffer)
    return buffer.getvalue()


COVARIATES = [{"name": "wetter", "dataset_qid": "Q2", "date_column": "day", "columns": ["temp"],
               "aggregation": "mean"}]


def _row(**overrides):
    base = {"id": 3, "name": "Flu", "description": None, "dataset_qid": "Q1", "target_column": "v",
            "date_column": "datum", "filters": '[["typ", "Influenza A+B"]]',
            "test_start": date(2026, 4, 1), "test_end": date(2026, 9, 30), "history_start": None,
            "history_end": None, "input_filename": "input.parquet", "component_name": None,
            "prediction_length": None, "truth_points": None, "data_commit": None, "created_by": 7,
            "created_at": "2026-10-16 10:00:00", "finalized_at": None, "retired_at": None, "entry_count": 0}
    return {**base, **overrides}


@pytest.fixture
def world(monkeypatch):
    log = {"created": [], "updated": [], "finalized": [], "retired": [], "reads": []}
    state = {"row": _row(), "data": _parquet(), "weather": _weather()}
    monkeypatch.setattr(actions.ckan_client, "list_processed_datasets", lambda: [DATASET, WEATHER_DATASET])
    monkeypatch.setattr(actions.lakefs_client, "processed_head_commit", lambda: COMMIT)

    def read(commit, qid, filename, max_bytes):
        log["reads"].append((commit, qid, filename))
        return state["weather"] if qid == "Q2" else state["data"]

    monkeypatch.setattr(actions.lakefs_client, "read_processed_component", read)
    log["written"] = []
    monkeypatch.setattr(actions.store, "get", lambda bid: dict(state["row"]) if bid == 3 else None)
    log["qids"], log["commits"], log["syncs"], log["draft_qids"] = [], [], [], []

    def create(name, desc, b, created_by=None, qid=None):
        if state.get("insert_fails"):
            raise RuntimeError("database down")
        log["created"].append((name, desc, b, created_by))
        log["qids"].append(qid)
        return 8

    monkeypatch.setattr(actions.store, "create_draft", create)
    minted = iter(f"Q1792300000{n:03d}" for n in range(1, 100))
    monkeypatch.setattr(actions.fdo, "mint_qid", lambda: next(minted))
    monkeypatch.setattr(actions.lakefs_client, "benchmark_qid_taken", lambda qid: False)

    state["repo"], state["head"] = {}, "00" * 32     # the benchmarks branch: path -> bytes, and its head commit

    def commit(qid, files, message, *, delete=(), metadata=None):
        if state.get("commit_fails"):
            raise RuntimeError("lakeFS down")
        log["commits"].append({"qid": qid, "files": dict(files), "message": message, "delete": list(delete),
                               "metadata": dict(metadata or {})})
        if files:
            log["written"].append((dict(files), message))
        state["repo"].update(files)
        for path in delete:
            state["repo"].pop(path, None)
        state["head"] = f"{len(log['commits']):02d}" * 32
        return state["head"]

    def read_head(qid):
        record = state["repo"].get(actions.fdo.fdo_path(qid))
        return (state["head"], json.loads(record) if record is not None else None,
                state["repo"].get(actions.fdo.component_path(qid, "benchmark-definition.json")))

    monkeypatch.setattr(actions.objects, "commit", commit)
    monkeypatch.setattr(actions.objects, "read_head", read_head)
    monkeypatch.setattr(actions.lakefs_client, "read_benchmark_component",
                        lambda commit, qid, name, max_bytes: state["repo"][actions.fdo.component_path(qid, name)])
    monkeypatch.setattr(actions.prefect_client, "trigger_benchmark_sync", lambda: log["syncs"].append(1) or {})
    monkeypatch.setattr(actions.settings, "prefect_api_url", "http://prefect.test/api")

    def set_draft_qid(bid, qid, owner=None):
        if state.get("set_qid_fails"):
            raise RuntimeError("database down")
        log["draft_qids"].append((bid, qid))
        return True

    monkeypatch.setattr(actions.store, "set_draft_qid", set_draft_qid)
    monkeypatch.setattr(actions.store, "list_materialized",
                        lambda: [{"id": 3, "materialized": state["row"].get("materialized")}])

    def update(bid, name, desc, b):
        if state.get("update_fails"):
            raise RuntimeError("database down")
        log["updated"].append((bid, name, desc, b))
        return True

    monkeypatch.setattr(actions.store, "update_draft", update)
    monkeypatch.setattr(actions.store, "finalize", lambda bid, **kw: log["finalized"].append((bid, kw)) or True)
    monkeypatch.setattr(actions.store, "retire", lambda bid: log["retired"].append(bid) or True)
    return {"log": log, "state": state}


def _create(**kw):
    args = dict(name=" Flu 2026 ", description=None, dataset_qid="Q1", target_column="v", date_column="datum",
                test_start=date(2026, 4, 1), test_end=date(2026, 9, 30), filters=[("typ", "Influenza A+B")])
    return actions.create_draft(**{**args, **kw})


def test_create_draft_validates_and_stores_a_trimmed_name_and_the_creator(world):
    assert _create(created_by=CREATOR.id) == 8
    name, _, benchmark, creator = world["log"]["created"][0]
    assert name == "Flu 2026" and benchmark.dataset_qid == "Q1" and benchmark.history_end is None
    assert creator == CREATOR.id


def test_create_draft_rejects_invalid_definitions_and_unknown_datasets(world):
    with pytest.raises(DefinitionError, match="test start"):
        _create(test_start=date(2026, 10, 1))
    with pytest.raises(actions.NotFound):
        _create(dataset_qid="Q404")
    assert world["log"]["created"] == []


def test_update_draft_merges_only_the_given_fields(world):
    actions.update_draft(3, by=CREATOR, name="Renamed", history_start=date(2025, 12, 3), filters=None)
    bid, name, desc, b = world["log"]["updated"][0]
    assert (bid, name) == (3, "Renamed") and b.history_start == date(2025, 12, 3)
    assert b.filters == () and b.target_column == "v" and b.test_end == date(2026, 9, 30)


def test_update_draft_refuses_final_unknown_and_invalid(world):
    with pytest.raises(actions.NotFound):
        actions.update_draft(99, by=CREATOR, name="x")
    with pytest.raises(DefinitionError):
        actions.update_draft(3, by=CREATOR, history_end=date(2026, 4, 5))
    assert world["log"]["updated"] == []
    world["state"]["row"] = _row(finalized_at="2026-10-16 11:00:00", data_commit=COMMIT)
    with pytest.raises(actions.NotDraft):
        actions.update_draft(3, by=CREATOR, name="x")


def test_check_resolves_the_defaults_and_builds_the_run_inputs(world):
    report = actions.check(3)
    assert report.ok and report.problems == []
    assert (report.data_commit, report.component_name, report.truth_points) == (COMMIT, "d.parquet", 27)
    assert report.history_end == date(2026, 3, 25) and report.last_history_date == date(2026, 3, 25)
    assert (report.prediction_length, report.frequency_days) == (27, 7)
    assert report.columns == ["datum", "v"] and report.input_rows == 26     # history only, the target series
    assert world["log"]["reads"] == [(COMMIT, "Q1", "d.parquet")]


def test_check_reports_data_problems_instead_of_raising(world):
    world["state"]["row"] = _row(test_start=date(2030, 1, 1), test_end=date(2030, 2, 1))
    report = actions.check(3)
    assert not report.ok and any("no observations" in p for p in report.problems)


def test_check_only_works_on_drafts(world):
    with pytest.raises(actions.NotFound):
        actions.check(99)
    world["state"]["row"] = _row(finalized_at="t", data_commit=COMMIT)
    with pytest.raises(actions.NotDraft):
        actions.check(3)


def test_finalize_pins_the_commit_read_during_the_check(world):
    """Freeze generated files and their target preview against the checked commit.

    Args:
        world: Fixture recording storage calls and the source data snapshot.
    """
    actions.finalize(3, by=CREATOR)
    bid, kw = world["log"]["finalized"][0]
    assert bid == 3 and kw == {"data_commit": COMMIT, "component_name": "d.parquet", "truth_points": 27,
                               "prediction_length": 27, "history_end": date(2026, 3, 25),
                               "materialized": kw["materialized"], "target_preview": kw["target_preview"],
                               "finalized_at": kw["finalized_at"]}
    manifest = kw["materialized"]
    assert manifest["input"]["columns"] == ["datum", "v"] and manifest["reference"]["rows"] == 27
    assert manifest["commit"] == world["state"]["head"]
    assert "target_preview" not in manifest
    assert kw["target_preview"]["input_points"] == 26
    assert kw["target_preview"]["reference_points"] == 27
    assert kw["target_preview"]["image"].startswith("data:image/png;base64,")


def test_existing_preview_uses_only_checksum_verified_frozen_files(world, monkeypatch):
    """Backfill an older manifest without reevaluating sources or rewriting data.

    Args:
        world: Fixture recording database and storage calls.
        monkeypatch: Fixture replacing generated-file reads and metadata writes.
    """
    actions.finalize(3, by=CREATOR)
    manifest = world["log"]["finalized"][0][1]["materialized"]
    original_preview = world["log"]["finalized"][0][1]["target_preview"]
    world["state"]["row"] = _final(materialized=json.dumps(manifest))
    files = world["log"]["written"][0][0]
    reads, saved = [], []

    def read(commit, qid, filename, max_bytes):
        """Read the exact generated bytes recorded during finalization.

        Args:
            commit: Frozen generated-file commit.
            qid: Generated object's identifier.
            filename: Input or reference component name.
            max_bytes: Download limit passed by the action.

        Returns:
            Recorded Parquet bytes.
        """
        reads.append((commit, qid, filename))
        return files[actions.fdo.component_path(qid, filename)]

    def attach(benchmark_id, result, *, expected_commit):
        """Record a metadata-only image attachment.

        Args:
            benchmark_id: Benchmark being updated.
            result: Generated target image metadata.
            expected_commit: Frozen commit used to guard the update.

        Returns:
            True to represent a successful guarded update.
        """
        saved.append((benchmark_id, expected_commit))
        world["state"]["row"]["target_preview"] = json.dumps(result)
        return True

    monkeypatch.setattr(actions.lakefs_client, "read_benchmark_component", read)
    monkeypatch.setattr(actions.store, "set_target_preview", attach)
    before = list(world["log"]["reads"])
    result = actions.store_target_preview(3)
    assert result == original_preview
    assert saved == [(3, manifest["commit"])] and len(reads) == 2
    assert all(commit == manifest["commit"] for commit, _, _ in reads)
    assert world["log"]["reads"] == before and len(world["log"]["written"]) == 1
    assert world["state"]["row"]["materialized"] == json.dumps(manifest)
    assert actions.store_target_preview(3) == result and len(reads) == 2
    world["state"]["row"]["target_preview"] = None
    monkeypatch.setattr(actions.lakefs_client, "read_benchmark_component", lambda *args: b"changed file")
    with pytest.raises(LoadError, match="checksum"):
        actions.store_target_preview(3)
    assert len(saved) == 1


def test_finalize_with_a_different_expected_commit_conflicts_and_stores_nothing(world):
    with pytest.raises(actions.Conflict, match="checked deadbeefdead, now 0123abcd0123"):
        actions.finalize(3, expected_commit="deadbeef" * 8, by=CREATOR)
    assert world["log"]["finalized"] == [] and world["log"]["reads"] == []


def test_finalize_stores_nothing_when_the_check_finds_problems_or_lakefs_fails(world, monkeypatch):
    world["state"]["row"] = _row(test_start=date(2030, 1, 1), test_end=date(2030, 2, 1))
    with pytest.raises(LoadError, match="no observations"):
        actions.finalize(3, by=CREATOR)
    world["state"]["row"] = _row()

    def boom():
        raise RuntimeError("lakeFS down")

    monkeypatch.setattr(actions.lakefs_client, "processed_head_commit", boom)
    with pytest.raises(RuntimeError):
        actions.finalize(3, by=CREATOR)
    assert world["log"]["finalized"] == []


def test_finalize_writes_and_stores_nothing_when_the_definition_does_not_meet_its_spec(world, monkeypatch):
    """The frozen definition is checked against its spec before anything is committed to lakeFS."""
    def invalid(view, manifest):
        return json.dumps({"conformsTo": "https://api.episerve.zib.de/schemas/benchmark-definition/v1.json"}).encode()

    monkeypatch.setattr(actions.descriptor, "build", invalid)
    with pytest.raises(LoadError, match="does not meet its spec"):
        actions.finalize(3, by=CREATOR)
    assert world["log"]["written"] == [] and world["log"]["finalized"] == []


def test_finalize_refuses_a_final_benchmark(world):
    world["state"]["row"] = _row(finalized_at="t", data_commit=COMMIT)
    with pytest.raises(actions.NotDraft):
        actions.finalize(3, by=CREATOR)


def _final(**kw):
    return _row(finalized_at="2026-10-16 11:00:00", data_commit=COMMIT, component_name="d.parquet",
                history_end=date(2026, 3, 25), prediction_length=27, truth_points=27, **kw)


MANIFEST = {"version": 2, "repo": "benchmarks", "branch": "main", "commit": "ee" * 32,
            "input": {"qid": "Q1791000000001", "component": "input.parquet", "columns": ["datum", "v"],
                      "first_date": "2025-10-01", "last_date": "2026-03-25"},
            "reference": {"qid": "Q1791000000002", "component": "reference.parquet", "sha256": "ab" * 32, "rows": 27}}


def test_run_spec_for_a_final_benchmark_names_the_generated_input_file(world, monkeypatch):
    world["state"]["row"] = _final(materialized=json.dumps(MANIFEST))
    monkeypatch.setattr(actions.ckan_client, "list_processed_datasets", lambda: (_ for _ in ()).throw(AssertionError("no CKAN call")))
    spec = actions.run_spec(3)
    assert spec["input_data_files"] == [[input_uri(MANIFEST), "input.parquet"]]
    assert "/doip/retrieve/Q1791000000001/input.parquet?version=" + "ee" * 32 in spec["input_data_files"][0][0]
    assert spec["data_transformation_sql"] == [""] and spec["input_columns"] == ["datum", "v"]
    assert spec["config"] == {"prediction_length": 27, "prediction_offset": 0}
    assert (spec["data_commit"], spec["test_start"], spec["test_end"]) == (COMMIT, "2026-04-01", "2026-09-30")


def test_run_spec_needs_the_generated_files(world):
    world["state"]["row"] = _final()
    with pytest.raises(actions.NotFound, match="generated input file"):
        actions.run_spec(3)


def test_a_final_benchmark_without_files_gets_them_at_its_pinned_commit(world, monkeypatch):
    world["state"]["row"] = _final()
    saved = {}
    monkeypatch.setattr(actions.store, "set_materialized", lambda bid, m: saved.update(id=bid, manifest=m))
    manifest = actions.materialize_final(3)
    assert saved == {"id": 3, "manifest": manifest} and manifest["reference"]["rows"] == 27
    assert world["log"]["reads"] == [(COMMIT, "Q1", "d.parquet")] and world["log"]["finalized"] == []
    world["state"]["row"] = _final(materialized=json.dumps({**MANIFEST, "version": 2}))
    assert actions.materialize_final(3)["version"] == 3                         # an older layout is replaced
    world["state"]["row"] = _final(materialized=json.dumps({**MANIFEST, "version": 3}))
    with pytest.raises(actions.Conflict):
        actions.materialize_final(3)


def test_run_spec_only_for_final_benchmarks(world):
    with pytest.raises(actions.NotFound):
        actions.run_spec(3)                                  # draft
    world["state"]["row"] = _final(retired_at="t")
    with pytest.raises(actions.NotFound):
        actions.run_spec(3)                                  # retired
    with pytest.raises(actions.NotFound):
        actions.run_spec(99)


def test_get_hides_drafts_unless_asked(world):
    with pytest.raises(actions.NotFound):
        actions.get(3)
    assert actions.get(3, include_draft=True)["id"] == 3
    world["state"]["row"] = _final()
    assert actions.get(3)["id"] == 3


def test_copy_as_draft_keeps_the_definition_with_a_new_name(world):
    world["state"]["row"] = _final(name="N" * 195, history_start=date(2025, 12, 3))
    assert actions.copy_as_draft(3, created_by=OTHER.id) == 8
    name, _, b, creator = world["log"]["created"][0]
    assert creator == OTHER.id                              # the copy belongs to whoever copied it
    assert name.endswith("(copy)") and len(name) <= 200
    assert b.history_start == date(2025, 12, 3) and b.data_commit is None and b.prediction_length is None
    with pytest.raises(actions.NotFound):
        actions.copy_as_draft(99)


def test_finalize_conflicts_when_the_draft_changes_meanwhile(world, monkeypatch):
    rows = iter([_row(), _row(name="Other")])
    monkeypatch.setattr(actions.store, "get", lambda bid: next(rows))
    with pytest.raises(actions.Conflict):
        actions.finalize(3, by=CREATOR)
    assert world["log"]["finalized"] == []


def test_get_hides_a_retired_draft_from_anonymous_readers(world):
    world["state"]["row"] = _row(retired_at="2026-10-17 00:00:00")        # finalized_at stays NULL
    with pytest.raises(actions.NotFound):
        actions.get(3)
    assert actions.get(3, include_draft=True)["id"] == 3
    world["state"]["row"] = _final(retired_at="2026-10-17 00:00:00")
    assert actions.get(3)["id"] == 3                                      # retired finals stay readable


def test_check_rejects_a_history_start_after_the_last_observation(world):
    world["state"]["row"] = _row(history_end=date(2026, 3, 25), history_start=date(2026, 3, 30))
    report = actions.check(3)
    assert not report.ok and any("no observations in the input range" in p for p in report.problems)
    world["state"]["row"] = _row(history_start=date(2026, 3, 30))
    report = actions.check(3)
    assert not report.ok and any("no observations in the input range" in p for p in report.problems)


def test_only_the_creator_may_finalize_a_draft(world):
    with pytest.raises(actions.Forbidden, match="Only the creator"):
        actions.finalize(3, by=OTHER)
    with pytest.raises(actions.Forbidden):
        actions.finalize(3, by=ADMIN_USER)                    # not even an admin, if the draft has a creator
    assert world["log"]["finalized"] == [] and world["log"]["reads"] == []
    actions.finalize(3, by=CREATOR)
    assert len(world["log"]["finalized"]) == 1


def test_a_draft_without_a_recorded_creator_can_only_be_finalized_by_an_admin(world):
    world["state"]["row"] = _row(created_by=None)
    with pytest.raises(actions.Forbidden, match="no recorded creator"):
        actions.finalize(3, by=CREATOR)
    actions.finalize(3, by=ADMIN_USER)
    assert len(world["log"]["finalized"]) == 1


def test_create_and_update_a_draft_with_several_filters(world):
    _create(filters=[("typ", "Influenza A+B"), ("age", "35-59")], created_by=CREATOR.id)
    assert world["log"]["created"][0][2].filters == (("typ", "Influenza A+B"), ("age", "35-59"))
    actions.update_draft(3, by=CREATOR, filters=[{"column": "typ", "value": "x"}, {"column": "age", "value": "1"}])
    assert world["log"]["updated"][0][3].filters == (("typ", "x"), ("age", "1"))
    actions.update_draft(3, by=CREATOR, filters=[])
    assert world["log"]["updated"][1][3].filters == ()
    actions.update_draft(3, by=CREATOR, filters=None)                                  # null removes them as well
    assert world["log"]["updated"][2][3].filters == ()


def test_check_builds_the_input_of_a_benchmark_with_covariates_and_reports_the_columns(world):
    world["state"]["row"] = _row(covariates=json.dumps(COVARIATES))
    report = actions.check(3)
    assert report.ok and report.columns == ["datum", "v", "wetter__temp"]
    assert report.input_rows == 26 and report.missing == {"wetter__temp": 0.0}
    assert ("0123abcd" * 8, "Q2", "w.parquet") in world["log"]["reads"]    # the covariate is read at the same commit


def test_check_reports_a_covariate_that_cannot_be_used(world):
    bad = [{**COVARIATES[0], "columns": ["nope"]}]
    world["state"]["row"] = _row(covariates=json.dumps(bad))
    report = actions.check(3)
    assert not report.ok and any("no column 'nope'" in p for p in report.problems)
    world["state"]["row"] = _row(covariates=json.dumps([{**COVARIATES[0], "dataset_qid": "Q404"}]))
    assert any("Q404" in p for p in actions.check(3).problems)


def test_finalize_stores_data_and_definition_in_one_fdo_commit(world):
    """Register both data files and the portable definition in the same object.

    Args:
        world: Fixture capturing writes to lakeFS and the database.
    """
    world["state"]["row"] = _row(covariates=json.dumps(COVARIATES))
    actions.finalize(3, by=CREATOR)
    files, _ = world["log"]["written"][0]
    _, kw = world["log"]["finalized"][0]
    manifest = kw["materialized"]
    assert manifest["version"] == 3 and manifest["repo"] == "benchmarks" and manifest["commit"] == world["state"]["head"]
    qid = manifest["qid"]
    assert manifest["input"]["qid"] == manifest["reference"]["qid"] == qid       # one object, two components
    assert manifest["input"]["columns"] == ["datum", "v", "wetter__temp"]
    assert sorted(f.rsplit("/", 1)[-1] for f in files) == sorted(
        [f"{qid}.fdo.json", "input.parquet", "reference.parquet", "benchmark-definition.json"])
    assert len(manifest["input"]["sha256"]) == 64 and manifest["reference"]["rows"] == 27
    description = json.loads(files[f"{actions.fdo.shard(qid)}/{qid}.fdo.json"])
    assert description["@id"] == qid and description["profile"]["accessRights"] == "open"
    assert sorted(description["profile"]["episerveBenchmark"]["files"]) == ["definition", "input", "reference"]
    components = {item["componentId"]: item["mediaType"] for item in description["kernel"]["fdo:hasComponent"]}
    assert components["benchmark-definition.json"] == "application/json"
    assert description["profile"]["episerveBenchmark"]["source_qids"] == ["Q1", "Q2"]
    assert description["profile"]["episerveBenchmark"]["data_commit"] == COMMIT
    info = manifest["recipe"]                                             # kept with the benchmark, as it ran
    assert info["commit"] == COMMIT and [s["role"] for s in info["sources"]] == ["target", "wetter"]
    assert len(info["rules"]) == 4 and "series(" in info["code"] and [m["covariate"] for m in info["merge"]] == ["wetter"]


def test_a_restricted_source_dataset_blocks_the_benchmark(world, monkeypatch):
    monkeypatch.setattr(actions.ckan_client, "list_processed_datasets",
                        lambda: [{**DATASET, "access": "restricted"}, WEATHER_DATASET])
    report = actions.check(3)
    assert not report.ok and "restricted" in report.problems[0]
    world["state"]["row"] = _row(covariates=json.dumps(COVARIATES))
    monkeypatch.setattr(actions.ckan_client, "list_processed_datasets",
                        lambda: [DATASET, {**WEATHER_DATASET, "access": "restricted"}])
    report = actions.check(3)
    assert not report.ok and any("restricted" in p for p in report.problems)


def test_nothing_is_stored_when_the_covariates_cannot_be_built(world, monkeypatch):
    world["state"]["row"] = _row(covariates=json.dumps([{**COVARIATES[0], "columns": ["nope"]}]))
    with pytest.raises(LoadError, match="no column 'nope'"):
        actions.finalize(3, by=CREATOR)
    assert world["log"]["finalized"] == [] and world["log"]["commits"] == []


def test_run_spec_of_a_benchmark_with_covariates_points_at_the_generated_file_and_needs_no_sql(world):
    manifest = {**MANIFEST, "input": {**MANIFEST["input"], "columns": ["datum", "v", "wetter__temp"]}}
    world["state"]["row"] = {**_final(covariates=json.dumps(COVARIATES)), "materialized": json.dumps(manifest)}
    spec = actions.run_spec(3)
    assert spec["input_data_files"] == [[input_uri(manifest), "input.parquet"]]
    assert spec["data_transformation_sql"] == [""]
    assert spec["input_columns"] == ["datum", "v", "wetter__temp"] and spec["covariate_columns"] == ["wetter__temp"]
    assert spec["target_column"] == "v" and spec["config"]["prediction_length"] == 27


def test_create_and_update_a_draft_with_covariates(world):
    _create(covariates=COVARIATES, created_by=CREATOR.id)
    cov = world["log"]["created"][0][2].covariates
    assert [(c.name, c.dataset_qid, c.columns, c.aggregation) for c in cov] == [("wetter", "Q2", ("temp",), "mean")]
    actions.update_draft(3, by=CREATOR, covariates=[{**COVARIATES[0], "name": "w2", "columns": "temp, rain"}])
    assert world["log"]["updated"][0][3].covariates[0].columns == ("temp", "rain")
    world["state"]["row"] = _row(covariates=json.dumps(COVARIATES))      # as the update left it
    actions.update_draft(3, by=CREATOR, covariates=None)
    assert world["log"]["updated"][1][3].covariates == ()
    with pytest.raises(actions.NotFound):
        _create(covariates=[{**COVARIATES[0], "dataset_qid": "Q404"}])
    with pytest.raises(DefinitionError, match="aggregation"):
        _create(covariates=[{**COVARIATES[0], "aggregation": "median"}])


def test_the_recipe_can_be_stored_for_a_benchmark_finalized_earlier(world, monkeypatch):
    world["state"]["row"] = _final(materialized=json.dumps({**MANIFEST, "qid": "Q1791000000001"}))
    saved = {}
    monkeypatch.setattr(actions.store, "set_materialized", lambda bid, m: saved.update(id=bid, manifest=m))
    manifest = actions.store_recipe(3)
    assert saved["id"] == 3 and manifest["sources"] == [{"role": "target", "qid": "Q1", "component": "d.parquet"}]
    assert len(manifest["recipe"]["rules"]) == 4 and manifest["recipe"]["merge"] == []
    world["state"]["row"] = _final()
    with pytest.raises(actions.NotFound):
        actions.store_recipe(3)


def test_descriptor_reconstructs_a_final_benchmark_without_database_or_catalog(world, monkeypatch):
    """Recover the scientific definition and exact file versions from the exported JSON.

    Args:
        world: Fixture holding a benchmark with pinned target and covariate data.
        monkeypatch: Fixture making any recovery-time database or catalog access fail.
    """
    import hashlib
    from datetime import datetime

    world['state']['row'] = _row(description='A portable definition with weather.',
                                  input_filename='forecast-input.parquet',
                                  covariates=json.dumps([{**COVARIATES[0], 'aggregation': 'sum'}]))
    actions.finalize(3, by=CREATOR)
    saved = world['log']['finalized'][0][1]
    manifest = saved['materialized']
    files = world['log']['written'][0][0]
    data = files[actions.fdo.component_path(manifest['qid'], actions.descriptor.COMPONENT)]
    document = json.loads(data)
    assert len(world['log']['written']) == 1
    assert 'commit' not in document['generated_files']
    assert 'definition' not in document['generated_files']
    assert document['benchmark']['prediction_length'] == 27
    assert datetime.fromisoformat(document['benchmark']['finalized_at']) == saved['finalized_at']
    assert hashlib.sha256(data).hexdigest() == manifest['definition']['sha256']

    def unavailable(*args, **kwargs):
        """Reject attempts to consult systems assumed lost during recovery.

        Args:
            *args: Positional arguments of the forbidden call.
            **kwargs: Keyword arguments of the forbidden call.
        """
        raise AssertionError('Recovery must use the descriptor alone')

    monkeypatch.setattr(actions.store, '_connect', unavailable)
    monkeypatch.setattr(actions.ckan_client, 'list_processed_datasets', unavailable)
    restored = actions.descriptor.rebuild_row(data, object_commit=manifest['commit'])
    recovered_manifest = json.loads(restored['materialized'])
    assert restored['id'] == 3 and restored['description'] == world['state']['row']['description']
    assert restored['prediction_length'] == 27 and restored['truth_points'] == 27
    assert restored['history_end'] == date(2026, 3, 25)
    assert restored['component_name'] == 'd.parquet'
    assert restored['created_by'] is None and restored['target_preview'] is None
    assert json.loads(restored['filters']) == [['typ', 'Influenza A+B']]
    assert json.loads(restored['covariates'])[0]['aggregation'] == 'sum'
    assert recovered_manifest['recipe'] == manifest['recipe']
    assert input_uri(recovered_manifest) == input_uri(manifest)
    assert recovered_manifest['input'] == manifest['input']
    assert recovered_manifest['reference'] == manifest['reference']
    for section, key, value in [('root', 'schema_version', 99), ('benchmark', 'data_commit', 'main'),
                                ('input', 'sha256', 'invalid')]:
        damaged = json.loads(data)
        target = damaged if section == 'root' else damaged['generated_files']['input'] if section == 'input' else damaged[section]
        target[key] = value
        with pytest.raises(DefinitionError):
            actions.descriptor.rebuild_row(json.dumps(damaged).encode(), object_commit=manifest['commit'])


# --- drafts as objects in lakeFS ---

from app.benchmarks import descriptor  # noqa: E402
from app.benchmarks.fdo import component_path, fdo_path  # noqa: E402

DEFINITION = "benchmark-definition.json"
OWNER = make_user(16, ("benchmarks",), email="owner.person@example.org")


def _published(**kw):
    return _row(created_by=16, materialized=json.dumps({"draft_qid": "Q1792200000555"}), **kw)


def test_create_commits_fdo_and_definition_with_one_qid(world):
    assert _create(created_by=CREATOR.id) == 8
    (commit,) = world["log"]["commits"]
    qid = commit["qid"]
    assert world["log"]["qids"] == [qid]                               # the row names the committed object
    assert set(commit["files"]) == {fdo_path(qid), component_path(qid, DEFINITION)} and commit["delete"] == []
    record = json.loads(commit["files"][fdo_path(qid)])
    assert record["@id"] == qid and record["kernel"]["immutable"] is False
    assert record["profile"]["episerveBenchmark"]["name"] == "Flu 2026"
    definition = json.loads(commit["files"][component_path(qid, DEFINITION)])
    assert descriptor.spec_errors(definition) == [] and definition["state"] == "draft"
    assert world["log"]["syncs"] == [1]


def test_owner_is_pseudonym(world):
    _create(created_by=OWNER.id)
    commit = world["log"]["commits"][0]
    record = json.loads(commit["files"][fdo_path(commit["qid"])])
    assert record["profile"]["episerveBenchmark"]["owner"] == "episerve_user_16"
    committed = b"".join(commit["files"].values()) + commit["message"].encode() + \
        json.dumps(commit["metadata"]).encode()
    for secret in (OWNER.name, OWNER.email, "owner.person"):
        assert secret.encode() not in committed
    assert commit["metadata"].get("episerve_user") == "episerve_user_16"


def test_create_without_a_creator_is_refused(world):
    with pytest.raises(DefinitionError, match="creator"):
        _create()
    assert world["log"]["commits"] == [] and world["log"]["created"] == []


def test_create_lakefs_failure_leaves_no_row(world):
    world["state"]["commit_fails"] = True
    with pytest.raises(RuntimeError, match="lakeFS"):
        _create(created_by=CREATOR.id)
    assert world["log"]["created"] == [] and world["log"]["syncs"] == []


def test_create_row_failure_removes_object(world):
    world["state"]["insert_fails"] = True
    with pytest.raises(RuntimeError, match="database"):
        _create(created_by=CREATOR.id)
    first, undo = world["log"]["commits"]
    assert undo["qid"] == first["qid"] and undo["files"] == {}
    assert sorted(undo["delete"]) == sorted(first["files"])


def test_edit_of_published_draft_commits_then_updates_the_row(world):
    world["state"]["row"] = _published()
    actions.update_draft(3, by=OWNER, name="Renamed", description="better")
    (commit,) = world["log"]["commits"]
    assert commit["qid"] == "Q1792200000555"
    record = json.loads(commit["files"][fdo_path("Q1792200000555")])
    assert record["profile"]["episerveBenchmark"] == {"status": "draft", "name": "Renamed", "description": "better",
                                                       "owner": "episerve_user_16"}
    assert record["profile"]["display_name"] == "Benchmark: Renamed"
    assert world["log"]["updated"][0][1] == "Renamed" and world["log"]["syncs"] == [1]


def test_edit_lakefs_failure_leaves_row_unchanged(world):
    world["state"]["row"] = _published()
    world["state"]["commit_fails"] = True
    with pytest.raises(RuntimeError):
        actions.update_draft(3, by=OWNER, name="Renamed")
    assert world["log"]["updated"] == []


def test_edit_row_failure_restores_the_object(world):
    world["state"]["row"] = _published()
    world["state"]["update_fails"] = True
    with pytest.raises(RuntimeError, match="database"):
        actions.update_draft(3, by=OWNER, name="Renamed")
    edit, undo = world["log"]["commits"]
    restored = json.loads(undo["files"][fdo_path("Q1792200000555")])
    assert restored["profile"]["episerveBenchmark"]["name"] == "Flu"


def test_edit_of_private_draft_writes_nothing_to_lakefs(world):
    world["state"]["row"] = _row(materialized=None)
    actions.update_draft(3, by=CREATOR, name="Renamed")
    assert world["log"]["commits"] == [] and world["log"]["syncs"] == []
    assert world["log"]["updated"][0][1] == "Renamed"


def test_publish_private_draft(world):
    world["state"]["row"] = _row(materialized=None)
    qid = actions.publish_draft(3, by=CREATOR)
    (commit,) = world["log"]["commits"]
    assert commit["qid"] == qid and set(commit["files"]) == {fdo_path(qid), component_path(qid, DEFINITION)}
    assert world["log"]["draft_qids"] == [(3, qid)] and world["log"]["syncs"] == [1]
    record = json.loads(commit["files"][fdo_path(qid)])
    assert record["profile"]["episerveBenchmark"]["owner"] == "episerve_user_7"


def test_publish_by_other_user_is_403(world):
    world["state"]["row"] = _row(materialized=None)
    with pytest.raises(actions.Forbidden):
        actions.publish_draft(3, by=OTHER)
    with pytest.raises(actions.Forbidden):
        actions.publish_draft(3, by=ADMIN_USER)
    assert world["log"]["commits"] == []


def test_publish_twice_is_409(world):
    world["state"]["row"] = _published()
    with pytest.raises(actions.Conflict):
        actions.publish_draft(3, by=OWNER)
    world["state"]["row"] = _final()
    with pytest.raises(actions.Conflict):
        actions.publish_draft(3, by=CREATOR)
    assert world["log"]["commits"] == []


def test_publish_row_failure_removes_object(world):
    world["state"]["row"] = _row(materialized=None)
    world["state"]["set_qid_fails"] = True
    with pytest.raises(RuntimeError):
        actions.publish_draft(3, by=CREATOR)
    first, undo = world["log"]["commits"]
    assert undo["qid"] == first["qid"] and sorted(undo["delete"]) == sorted(first["files"])


def test_copy_gets_new_qid(world):
    world["state"]["row"] = _published()
    assert actions.copy_as_draft(3, created_by=OTHER.id) == 8
    (commit,) = world["log"]["commits"]
    assert commit["qid"] != "Q1792200000555" and world["log"]["qids"] == [commit["qid"]]
    record = json.loads(commit["files"][fdo_path(commit["qid"])])
    assert record["profile"]["episerveBenchmark"]["owner"] == "episerve_user_8"
    assert record["profile"]["episerveBenchmark"]["name"] == "Flu (copy)"


def test_delete_draft_removes_files_and_retires_row(world):
    world["state"]["row"] = _published()
    actions.delete_draft(3, by=OWNER)
    (commit,) = world["log"]["commits"]
    assert commit["files"] == {} and sorted(commit["delete"]) == sorted(
        [fdo_path("Q1792200000555"), component_path("Q1792200000555", DEFINITION)])
    assert world["log"]["retired"] == [3] and world["log"]["syncs"] == [1]


def test_delete_draft_by_admin_and_not_by_others(world):
    world["state"]["row"] = _published()
    with pytest.raises(actions.Forbidden):
        actions.delete_draft(3, by=OTHER)
    actions.delete_draft(3, by=ADMIN_USER)
    assert world["log"]["retired"] == [3]


def test_delete_private_draft_only_retires_the_row(world):
    actions.delete_draft(3, by=CREATOR)
    assert world["log"]["commits"] == [] and world["log"]["retired"] == [3]


def test_delete_final_is_409(world):
    for row in (_final(), _final(retired_at="t")):
        world["state"]["row"] = row
        with pytest.raises(actions.Conflict):
            actions.delete_draft(3, by=CREATOR)
    assert world["log"]["commits"] == [] and world["log"]["retired"] == []


def test_delete_lakefs_failure_keeps_the_row(world):
    world["state"]["row"] = _published()
    world["state"]["commit_fails"] = True
    with pytest.raises(RuntimeError):
        actions.delete_draft(3, by=OWNER)
    assert world["log"]["retired"] == []


def test_retire_of_a_published_draft_deletes_it(world):
    world["state"]["row"] = _published()
    actions.retire(3, by=OWNER)
    assert world["log"]["commits"][0]["delete"] and world["log"]["retired"] == [3]


def test_retire_of_a_private_draft_stays_database_only(world):
    actions.retire(3, by=CREATOR)
    assert world["log"]["commits"] == [] and world["log"]["retired"] == [3]


def test_resolve_id_finds_draft_qid(world):
    world["state"]["row"] = _published()
    assert actions.resolve_id("Q1792200000555") == 3
    assert actions.resolve_id("q1792200000555") == 3
    with pytest.raises(actions.NotFound):
        actions.resolve_id("Q1792200000556")


def test_a_draft_qid_is_no_manifest(world):
    from app.benchmarks.definition import draft_qid_from_row, materialized_from_row
    row = _published()
    assert draft_qid_from_row(row) == "Q1792200000555" and materialized_from_row(row) is None
    assert draft_qid_from_row(_final(materialized=json.dumps(MANIFEST))) is None
    assert draft_qid_from_row(_row(materialized=None)) is None
    world["state"]["row"] = _published()
    with pytest.raises(actions.NotFound):
        actions.run_spec(3)


def test_a_failed_sync_trigger_is_only_logged(world, monkeypatch, caplog):
    monkeypatch.setattr(actions.prefect_client, "trigger_benchmark_sync",
                        lambda: (_ for _ in ()).throw(RuntimeError("prefect down")))
    assert _create(created_by=CREATOR.id) == 8
    assert "benchmark sync" in caplog.text


def test_copy_of_a_private_draft_is_refused(world):
    for row in (_row(materialized=None), _row(materialized=None, retired_at="2026-10-17 00:00:00")):
        world["state"]["row"] = row
        for user in (CREATOR, OTHER):
            with pytest.raises(actions.Conflict, match="publish"):
                actions.copy_as_draft(3, created_by=user.id)
    assert world["log"]["commits"] == [] and world["log"]["created"] == []


def test_copy_of_a_final_or_published_draft_is_allowed(world):
    for row in (_final(), _published(), _final(retired_at="t")):
        world["state"]["row"] = row
        assert actions.copy_as_draft(3, created_by=OTHER.id) == 8


def test_admin_publishes_and_edits_a_creatorless_draft(world, monkeypatch):
    world["state"]["row"] = _row(created_by=None, materialized=None)
    recorded = []
    monkeypatch.setattr(actions.store, "set_draft_qid",
                        lambda bid, qid, owner=None: recorded.append((bid, qid, owner)) or True)
    qid = actions.publish_draft(3, by=ADMIN_USER)
    assert recorded == [(3, qid, "episerve_user_9")]
    owner = json.loads(world["log"]["commits"][0]["files"][fdo_path(qid)])["profile"]["episerveBenchmark"]["owner"]
    assert owner == "episerve_user_9"
    world["state"]["row"] = _row(created_by=None, materialized=json.dumps({"draft_qid": qid, "owner": owner}))
    actions.update_draft(3, by=ADMIN_USER, name="Renamed")
    edit = json.loads(world["log"]["commits"][1]["files"][fdo_path(qid)])
    assert edit["profile"]["episerveBenchmark"]["owner"] == "episerve_user_9"
    assert world["log"]["updated"][0][1] == "Renamed"


def test_restore_of_a_creatorless_draft_keeps_its_owner(world):
    world["state"]["row"] = _row(created_by=None,
                                 materialized=json.dumps({"draft_qid": "Q1792200000555", "owner": "episerve_user_9"}))
    world["state"]["update_fails"] = True
    with pytest.raises(RuntimeError, match="database"):
        actions.update_draft(3, by=ADMIN_USER, name="Renamed")
    restored = json.loads(world["log"]["commits"][1]["files"][fdo_path("Q1792200000555")])
    assert restored["profile"]["episerveBenchmark"]["owner"] == "episerve_user_9"


# --- Task 5: finalize, retire and describe on the benchmark's own object ---------------------------------------

DRAFT_QID = "Q1792200000555"


def _seed_draft_object(world, row):
    """Put the draft object of ``row`` at the head of the fake branch, as creating or editing it left it."""
    world["state"]["repo"].update(actions.objects.draft_files(DRAFT_QID, row))


def _finalize_published(world, **kw):
    world["state"]["row"] = _published(**kw)
    _seed_draft_object(world, world["state"]["row"])
    actions.finalize(3, by=OWNER)
    return world["log"]["finalized"][-1][1]["materialized"]


def test_finalize_keeps_draft_qid(world, monkeypatch):
    monkeypatch.setattr(actions, "_free_qid", lambda *a: (_ for _ in ()).throw(AssertionError("no new QID")))
    manifest = _finalize_published(world)
    assert manifest["qid"] == manifest["input"]["qid"] == manifest["reference"]["qid"] == DRAFT_QID
    (commit,) = world["log"]["commits"]
    assert commit["qid"] == DRAFT_QID and commit["delete"] == []
    assert set(commit["files"]) == {fdo_path(DRAFT_QID), *(component_path(DRAFT_QID, c) for c in (
        "input.parquet", "reference.parquet", DEFINITION))}
    assert json.loads(world["state"]["repo"][component_path(DRAFT_QID, DEFINITION)]).get("state") != "draft"
    assert manifest["commit"] == world["state"]["head"] and world["log"]["syncs"] == [1]
    assert commit["metadata"] == {"operation": "finalize", "episerve_user": "episerve_user_16",
                                  "episerve_user_id": "16"}


def test_finalize_private_draft_mints_qid(world):
    world["state"]["row"] = _row(materialized=None)
    actions.finalize(3, by=CREATOR)
    manifest = world["log"]["finalized"][0][1]["materialized"]
    assert manifest["qid"] == "Q1792300000001"                    # the first QID the fixture mints
    assert world["log"]["commits"][0]["qid"] == "Q1792300000001"


def test_finalized_fdo(world):
    from episerve_specs import validate

    manifest = _finalize_published(world, description="weekly flu")
    record = json.loads(world["state"]["repo"][fdo_path(DRAFT_QID)])
    assert record["@id"] == DRAFT_QID and record["kernel"]["immutable"] is True
    info = record["profile"]["episerveBenchmark"]
    assert info["status"] == "final" and info["owner"] == "episerve_user_16"
    assert info["name"] == "Flu" and info["description"] == "weekly flu" and info["id"] == 3
    assert info["files"]["definition"]["sha256"] == manifest["definition"]["sha256"]
    result = validate(record, spec="fdo")
    assert result.valid and not result.warnings, [str(i) for i in result.issues]
    commit = world["log"]["commits"][0]
    committed = b"".join(commit["files"].values()) + commit["message"].encode() + \
        json.dumps(commit["metadata"]).encode()
    for secret in (OWNER.name, OWNER.email, "owner.person"):
        assert secret.encode() not in committed


def test_finalize_refused_if_object_changed_since_check(world):
    world["state"]["row"] = _published()
    _seed_draft_object(world, _published(test_end=date(2026, 8, 31)))       # the object has another definition
    before = dict(world["state"]["repo"])
    with pytest.raises(actions.Conflict, match="definition"):
        actions.finalize(3, by=OWNER)
    assert world["log"]["commits"] == [] and world["log"]["finalized"] == []
    assert world["state"]["repo"] == before


def test_finalize_holds_the_object_lock_for_the_commit_and_the_database_write(world, monkeypatch):
    held = []
    commit = actions.objects.commit
    monkeypatch.setattr(actions.objects, "commit",
                        lambda *a, **kw: held.append(actions.objects.lock._is_owned()) or commit(*a, **kw))
    monkeypatch.setattr(actions.store, "finalize",
                        lambda bid, **kw: held.append(actions.objects.lock._is_owned()) or True)
    world["state"]["row"] = _published()
    _seed_draft_object(world, world["state"]["row"])
    actions.finalize(3, by=OWNER)
    assert held == [True, True] and not actions.objects.lock._is_owned()


def test_finalize_retry_after_db_failure(world, monkeypatch):
    world["state"]["row"] = _published()
    _seed_draft_object(world, world["state"]["row"])
    calls = []

    def finalize(bid, **kw):
        calls.append(kw)
        if len(calls) == 1:
            raise RuntimeError("database down")
        return True

    monkeypatch.setattr(actions.store, "finalize", finalize)
    with pytest.raises(RuntimeError, match="database"):
        actions.finalize(3, by=OWNER)
    assert len(world["log"]["commits"]) == 1                     # committed; the object stays final
    first = calls[0]
    reads = len(world["log"]["reads"])
    monkeypatch.setattr(actions.lakefs_client, "processed_head_commit", lambda: "ff" * 32)   # the data moved on
    actions.finalize(3, by=OWNER)
    second = calls[1]
    assert len(world["log"]["commits"]) == 1 and len(world["log"]["reads"]) == reads     # nothing evaluated again
    assert second["materialized"]["qid"] == first["materialized"]["qid"] == DRAFT_QID
    for key in ("data_commit", "component_name", "truth_points", "prediction_length", "history_end", "finalized_at"):
        assert second[key] == first[key], key
    for key in ("input", "reference", "recipe", "sources"):
        assert second["materialized"][key] == first["materialized"][key], key
    assert second["materialized"]["definition"]["sha256"] == first["materialized"]["definition"]["sha256"]
    assert second["materialized"]["commit"] == world["state"]["head"]
    assert second["target_preview"] == first["target_preview"]
    assert world["log"]["syncs"] == [1]


def test_finalize_retry_refused_when_the_row_has_another_task(world, monkeypatch):
    world["state"]["row"] = _published()
    _seed_draft_object(world, world["state"]["row"])
    monkeypatch.setattr(actions.store, "finalize", lambda bid, **kw: (_ for _ in ()).throw(RuntimeError("db")))
    with pytest.raises(RuntimeError):
        actions.finalize(3, by=OWNER)
    world["state"]["row"] = _published(test_end=date(2026, 8, 31))
    with pytest.raises(actions.Conflict):
        actions.finalize(3, by=OWNER)
    assert len(world["log"]["commits"]) == 1


def test_finalize_of_a_private_draft_removes_its_new_object_when_the_row_fails(world, monkeypatch):
    world["state"]["row"] = _row(materialized=None)
    monkeypatch.setattr(actions.store, "finalize", lambda bid, **kw: (_ for _ in ()).throw(RuntimeError("db")))
    with pytest.raises(RuntimeError):
        actions.finalize(3, by=CREATOR)
    write, undo = world["log"]["commits"]
    assert undo["qid"] == write["qid"] and sorted(undo["delete"]) == sorted(write["files"])
    assert world["state"]["repo"] == {}


def _old_final_record():
    """The FDO of a benchmark finalized before drafts were objects: no status, name or owner."""
    import episerve_specs
    from pathlib import Path

    path = Path(episerve_specs.__file__).parent / "specs" / "fdo" / "examples" / "benchmark.json"
    return json.loads(path.read_text().replace("Q1792271371429", "Q1791000000009"))


def _seed_old_final(world):
    qid = "Q1791000000009"
    world["state"]["repo"][fdo_path(qid)] = json.dumps(_old_final_record()).encode()
    world["state"]["repo"][component_path(qid, DEFINITION)] = b"frozen definition bytes"
    manifest = {**MANIFEST, "version": 3, "qid": qid}
    world["state"]["row"] = _final(materialized=json.dumps(manifest))
    return qid


def test_retire_records_status(world):
    qid = _seed_old_final(world)
    before = _old_final_record()
    actions.retire(3, by=CREATOR)
    (commit,) = world["log"]["commits"]
    assert list(commit["files"]) == [fdo_path(qid)] and commit["delete"] == []      # no component path
    after = json.loads(world["state"]["repo"][fdo_path(qid)])
    assert after["profile"]["episerveBenchmark"] == {**before["profile"]["episerveBenchmark"], "status": "retired"}
    assert {k: v for k, v in after.items() if k != "profile"} == {k: v for k, v in before.items() if k != "profile"}
    assert world["state"]["repo"][component_path(qid, DEFINITION)] == b"frozen definition bytes"
    assert world["log"]["retired"] == [3] and world["log"]["syncs"] == [1]
    assert commit["metadata"]["operation"] == "retire"


def test_retire_writes_lakefs_first_and_a_retry_completes_it(world, monkeypatch):
    qid = _seed_old_final(world)
    world["state"]["commit_fails"] = True
    with pytest.raises(RuntimeError, match="lakeFS"):
        actions.retire(3, by=CREATOR)
    assert world["log"]["retired"] == []
    world["state"]["commit_fails"] = False
    monkeypatch.setattr(actions.store, "retire", lambda bid: (_ for _ in ()).throw(RuntimeError("database down")))
    with pytest.raises(RuntimeError, match="database"):
        actions.retire(3, by=CREATOR)
    assert len(world["log"]["commits"]) == 1
    monkeypatch.setattr(actions.store, "retire", lambda bid: world["log"]["retired"].append(bid) or True)
    actions.retire(3, by=CREATOR)
    assert len(world["log"]["commits"]) == 1 and world["log"]["retired"] == [3]       # no second commit
    status = json.loads(world["state"]["repo"][fdo_path(qid)])["profile"]["episerveBenchmark"]["status"]
    assert status == "retired"


def test_retire_of_a_final_benchmark_without_an_object_stays_database_only(world):
    world["state"]["row"] = _final(materialized=json.dumps(MANIFEST))        # version 2: one object per file
    actions.retire(3, by=CREATOR)
    assert world["log"]["commits"] == [] and world["log"]["retired"] == [3]


@pytest.fixture
def described(world, monkeypatch):
    saved = []
    monkeypatch.setattr(actions.store, "set_description", lambda bid, text: saved.append((bid, text)))
    return saved


def test_description_written_to_profile_only(world, described):
    qid = _seed_old_final(world)
    before = dict(world["state"]["repo"])
    actions.set_description(3, "  New text ")
    (commit,) = world["log"]["commits"]
    assert list(commit["files"]) == [fdo_path(qid)]
    assert world["state"]["repo"][component_path(qid, DEFINITION)] == before[component_path(qid, DEFINITION)]
    record, old = json.loads(world["state"]["repo"][fdo_path(qid)]), _old_final_record()
    assert record["profile"]["episerveBenchmark"] == {**old["profile"]["episerveBenchmark"], "description": "New text"}
    assert {k: v for k, v in record["profile"].items() if k != "episerveBenchmark"} == \
        {k: v for k, v in old["profile"].items() if k != "episerveBenchmark"}
    assert described == [(3, "New text")] and world["log"]["syncs"] == [1]


def test_description_of_a_finalized_draft_keeps_its_files(world, described):
    _finalize_published(world)
    manifest = world["log"]["finalized"][0][1]["materialized"]
    files = dict(world["state"]["repo"])
    world["state"]["row"] = _final(created_by=16, materialized=json.dumps(manifest))
    actions.set_description(3, "")
    record = json.loads(world["state"]["repo"][fdo_path(DRAFT_QID)])
    assert record["profile"]["episerveBenchmark"]["description"] is None
    assert record["profile"]["episerveBenchmark"]["status"] == "final"
    assert all(world["state"]["repo"][p] == data for p, data in files.items() if p != fdo_path(DRAFT_QID))
    assert described == [(3, None)]


def test_description_of_a_published_draft_updates_its_object(world, described):
    world["state"]["row"] = _published()
    actions.set_description(3, "by an admin")
    (commit,) = world["log"]["commits"]
    record = json.loads(commit["files"][fdo_path(DRAFT_QID)])
    assert record["profile"]["episerveBenchmark"]["description"] == "by an admin"
    assert record["profile"]["episerveBenchmark"]["owner"] == "episerve_user_16"
    assert json.loads(commit["files"][component_path(DRAFT_QID, DEFINITION)])["benchmark"]["description"] == \
        "by an admin"
    assert described == [(3, "by an admin")]


def test_description_of_a_private_draft_stays_in_the_database(world, described):
    world["state"]["row"] = _row(materialized=None)
    actions.set_description(3, "text")
    assert world["log"]["commits"] == [] and described == [(3, "text")] and world["log"]["syncs"] == []


def test_description_lakefs_failure_leaves_the_database(world, described):
    _seed_old_final(world)
    world["state"]["commit_fails"] = True
    with pytest.raises(RuntimeError):
        actions.set_description(3, "text")
    assert described == []


def _half_finalized(world, monkeypatch):
    """A published draft whose finalization committed its object but could not write the row."""
    world["state"]["row"] = _published()
    _seed_draft_object(world, world["state"]["row"])
    monkeypatch.setattr(actions.store, "finalize", lambda bid, **kw: (_ for _ in ()).throw(RuntimeError("db")))
    with pytest.raises(RuntimeError):
        actions.finalize(3, by=OWNER)
    return dict(world["state"]["repo"])


@pytest.mark.parametrize("change", [
    lambda: actions.update_draft(3, by=OWNER, name="Renamed"),
    lambda: actions.delete_draft(3, by=OWNER),
    lambda: actions.retire(3, by=OWNER),
    lambda: actions.set_description(3, "text"),
])
def test_a_half_finalized_object_is_not_overwritten_by_draft_writes(world, monkeypatch, described, change):
    final = _half_finalized(world, monkeypatch)
    with pytest.raises(actions.Conflict, match=r"finalize it again with POST /benchmarks/3/finalize"):
        change()
    assert world["state"]["repo"] == final and len(world["log"]["commits"]) == 1
    assert world["log"]["updated"] == [] and world["log"]["retired"] == [] and described == []


# --- saving a draft without changing anything ---

def _stored():
    return _published(description="weekly", covariates=json.dumps(COVARIATES),
                      history_start=date(2025, 10, 8), history_end=date(2026, 3, 25))


def _form(**changes):
    """What the designer sends on Save or Check: every field, as ``_stored`` has it."""
    fields = dict(name="Flu", description="weekly", dataset_qid="Q1", target_column="v", date_column="datum",
                  test_start=date(2026, 4, 1), test_end=date(2026, 9, 30), filters=(("typ", "Influenza A+B"),),
                  covariates=[dict(c) for c in COVARIATES], history_start=date(2025, 10, 8),
                  history_end=date(2026, 3, 25), input_filename="input.parquet")
    return {**fields, **changes}


@pytest.mark.parametrize("fields", [_form(), {}, {"name": " Flu "}], ids=["whole form", "no fields", "padded name"])
def test_unchanged_save_of_a_published_draft_writes_nothing(world, fields):
    world["state"]["row"] = _stored()
    actions.update_draft(3, by=OWNER, **fields)
    assert world["log"]["commits"] == [] and world["log"]["updated"] == [] and world["log"]["syncs"] == []


def test_unchanged_save_of_a_private_draft_writes_nothing(world):
    actions.update_draft(3, by=CREATOR, name="Flu")
    assert world["log"]["updated"] == []


@pytest.mark.parametrize("change", [
    {"name": "Other"}, {"description": "daily"}, {"description": None},
    {"filters": (("typ", "RSV"),)}, {"filters": ()},
    {"covariates": []}, {"covariates": [{**COVARIATES[0], "aggregation": "sum"}]},
    {"covariates": [{**COVARIATES[0], "filters": [("day", "x")]}]},
    {"test_start": date(2026, 4, 2)}, {"test_end": date(2026, 9, 29)},
    {"history_start": date(2025, 10, 15)}, {"history_start": None},
    {"history_end": date(2026, 3, 18)}, {"history_end": None},
    {"input_filename": "other.parquet"}, {"dataset_qid": "Q2"},
    {"target_column": "w"}, {"date_column": "day2"},
], ids=str)
def test_every_kind_of_change_to_a_published_draft_is_committed(world, change):
    world["state"]["row"] = _stored()
    actions.update_draft(3, by=OWNER, **_form(**change))
    assert len(world["log"]["commits"]) == 1 and len(world["log"]["updated"]) == 1 and world["log"]["syncs"] == [1]


def test_unchanged_save_still_checks_permission_and_state(world):
    world["state"]["row"] = _stored()
    with pytest.raises(actions.Forbidden):
        actions.update_draft(3, by=OTHER, **_form())
    world["state"]["row"] = _final()
    with pytest.raises(actions.NotDraft):
        actions.update_draft(3, by=CREATOR, name="Flu")


@pytest.mark.parametrize("change", [
    lambda: actions.update_draft(3, by=OWNER, name="Flu"),
    lambda: actions.set_description(3, None),
], ids=["save", "description"])
def test_unchanged_writes_to_a_half_finalized_draft_are_still_refused(world, monkeypatch, described, change):
    final = _half_finalized(world, monkeypatch)
    with pytest.raises(actions.Conflict, match=r"finalize it again"):
        change()
    assert world["state"]["repo"] == final and len(world["log"]["commits"]) == 1 and described == []


@pytest.mark.parametrize("stored,given", [("weekly", "  weekly "), (None, ""), (None, None)])
def test_unchanged_description_of_a_published_draft_writes_nothing(world, described, stored, given):
    world["state"]["row"] = _published(description=stored)
    actions.set_description(3, given)
    assert world["log"]["commits"] == [] and world["log"]["syncs"] == [] and described == []


# --- retiring while the draft is being published ---

def test_retire_reads_the_row_under_the_lock_so_a_draft_published_meanwhile_is_deleted(world, monkeypatch):
    inner = actions.objects.lock

    class PublishedWhileWaiting:
        """The object lock; a concurrent publish holds it first and has finished when it is acquired."""

        def __enter__(self):
            inner.acquire()
            world["state"]["row"] = _published()

        def __exit__(self, *exc):
            inner.release()

    world["state"]["row"] = _row(created_by=16, materialized=None)
    monkeypatch.setattr(actions.objects, "lock", PublishedWhileWaiting())
    actions.retire(3, by=OWNER)
    (commit,) = world["log"]["commits"]
    assert sorted(commit["delete"]) == sorted([fdo_path(DRAFT_QID), component_path(DRAFT_QID, DEFINITION)])
    assert world["log"]["retired"] == [3] and world["log"]["syncs"] == [1]
