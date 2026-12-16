"""Which runs are on a leaderboard is recorded in ``leaderboard.json`` of the benchmark's object (lakeFS faked)."""

import json
import threading
import time
from datetime import date

import pytest

from app.benchmarks import objects
from app.benchmarks.fdo import shard
from app.clients import lakefs as lakefs_client
from app.leaderboard import actions, membership
from app.leaderboard.scoring import NotScorable
from app.leaderboard.service import Entry
from tests.conftest import ADMIN
from tests.test_benchmark_objects import FakeBranch

QID = "Q1792300000123"
PATH = f"{shard(QID)}/leaderboard.json"
ROW = {"id": 3, "name": "Flu", "dataset_qid": "Q1", "target_column": "v", "date_column": "datum", "filters": None,
       "test_start": date(2022, 1, 1), "test_end": date(2022, 1, 31), "truth_points": 2, "retired_at": None,
       "finalized_at": "2026-10-16 11:00:00", "data_commit": "0123abcd" * 8,
       "materialized": json.dumps({"version": 3, "qid": QID, "commit": "ee" * 32})}


@pytest.fixture
def branch(monkeypatch):
    fake = FakeBranch()
    monkeypatch.setattr(objects, "_branch", lambda: fake)

    def read(commit, qid):
        assert commit == fake.head.id           # read at the head commit: staged files are not the record
        return fake.files.get(f"{shard(qid)}/leaderboard.json")

    monkeypatch.setattr(lakefs_client, "read_benchmark_leaderboard", read)
    return fake


def record(branch) -> dict:
    return json.loads(branch.files[PATH])


def runs(branch) -> list[str]:
    return [r["run_qid"] for r in record(branch)["runs"]]


@pytest.fixture
def rows(monkeypatch, branch):
    """The entries table as a dict; scoring is faked."""
    stored = {}
    monkeypatch.setattr(actions.bstore, "get", lambda bid: dict(ROW) if bid == 3 else None)
    monkeypatch.setattr(actions.ckan_client, "list_model_runs", lambda: [{"qid": "Q10"}, {"qid": "Q11"}])
    monkeypatch.setattr(actions.loaders, "truth_from_reference", lambda manifest, bench: None)
    monkeypatch.setattr(actions.scoring, "score_run", lambda bench, run, truth, **kw: Entry(
        run["qid"], "timesfm", "", {}, None, date(2021, 12, 31), "", 2, 2, {}, []))
    monkeypatch.setattr(actions.store, "list_entries", lambda bid: list(stored.values()))

    def add(bid, entry):
        entry.entry_id = len(stored) + 7
        stored[entry.entry_id] = entry
        return entry.entry_id

    monkeypatch.setattr(actions.store, "add_entry", add)
    monkeypatch.setattr(actions.store, "remove_entry", lambda bid, eid: stored.pop(eid, None) is not None)
    return stored


# --- the file ---

def test_add_writes_file_outside_components(branch):
    head = membership.add(QID, "Q10", 16)
    assert head == branch.head.id and list(branch.files) == [PATH] and "components" not in PATH
    content = record(branch)
    (run,) = content.pop("runs")
    assert content == {"schema_version": 1, "benchmark": QID}
    assert set(run) == {"run_qid", "added_at", "added_by"}
    assert run["run_qid"] == "Q10" and run["added_by"] == "episerve_user_16"
    assert run["added_at"].endswith("Z") and "T" in run["added_at"]
    message, metadata = branch.commits[0]
    assert QID in message and "Q10" in message
    assert metadata == {"operation": "leaderboard-add", "episerve_user": "episerve_user_16", "episerve_user_id": "16"}


def test_add_without_a_user(branch):
    membership.add(QID, "Q10", None)
    assert record(branch)["runs"][0]["added_by"] is None
    assert branch.commits[0][1] == {"operation": "leaderboard-add"}


def test_runs_are_sorted_by_qid(branch):
    for run in ("Q30", "Q10", "Q20"):
        membership.add(QID, run, None)
    assert runs(branch) == ["Q10", "Q20", "Q30"]


def test_add_twice_is_one_entry_and_one_commit(branch):
    first = membership.add(QID, "Q10", 16)
    before = branch.files[PATH]
    assert membership.add(QID, "Q10", 17) == first
    assert len(branch.commits) == 1 and branch.files[PATH] == before


def test_remove_takes_the_run_out(branch):
    membership.add(QID, "Q10", None)
    membership.add(QID, "Q11", None)
    assert membership.remove(QID, "Q10") == branch.head.id
    assert runs(branch) == ["Q11"]
    membership.remove(QID, "Q11")
    assert record(branch)["runs"] == []


def test_remove_absent_is_noop(branch):
    assert membership.remove(QID, "Q10") == branch.head.id      # no file at all
    assert branch.commits == [] and branch.files == {}
    membership.add(QID, "Q11", None)
    membership.remove(QID, "Q10")                               # a file without the run
    assert len(branch.commits) == 1


@pytest.mark.parametrize("content", [b"not json", b"[]", b'{"schema_version": 2, "runs": []}',
                                     b'{"schema_version": 1, "runs": "x"}',
                                     b'{"schema_version": 1, "benchmark": "Q1", "runs": []}'])
def test_an_unexpected_file_is_not_overwritten(branch, content):
    branch.files[PATH] = content
    with pytest.raises(ValueError):
        membership.add(QID, "Q10", None)
    assert branch.files[PATH] == content and branch.commits == []


def test_two_adds_at_once_keep_both_runs(branch, monkeypatch):
    read = lakefs_client.read_benchmark_leaderboard

    def slow(commit, qid):
        data = read(commit, qid)
        time.sleep(0.05)
        return data

    monkeypatch.setattr(lakefs_client, "read_benchmark_leaderboard", slow)
    threads = [threading.Thread(target=membership.add, args=(QID, run, None)) for run in ("Q10", "Q11")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert runs(branch) == ["Q10", "Q11"]


class _Object:
    def __init__(self, result):
        self.result = result

    def reader(self):
        import io
        if isinstance(self.result, Exception):
            raise self.result
        return io.BytesIO(self.result)


def test_the_client_reads_the_file_at_the_commit(monkeypatch):
    from lakefs.exceptions import NotFoundException
    seen = []
    answers = [b"{}", NotFoundException(404, "not found")]

    class Ref:
        def object(self, path):
            seen.append(path)
            return _Object(answers.pop(0))

    class Repo:
        def ref(self, commit):
            seen.append(commit)
            return Ref()

    monkeypatch.setattr(lakefs_client.lakefs, "Repository", lambda *a, **kw: Repo())
    monkeypatch.setattr(lakefs_client, "_client", lambda: None)
    commit = "ab" * 32
    assert lakefs_client.read_benchmark_leaderboard(commit, QID) == b"{}"
    assert lakefs_client.read_benchmark_leaderboard(commit, QID) is None
    assert seen == [commit, PATH] * 2
    with pytest.raises(ValueError):
        lakefs_client.read_benchmark_leaderboard("main", QID)


# --- adding and removing entries ---

def test_adding_a_run_records_it_with_the_admins_pseudonym(branch, rows):
    entry_id = actions.add_run(3, "Q10", by=ADMIN)
    assert rows[entry_id].run_qid == "Q10"
    assert record(branch)["runs"][0]["added_by"] == f"episerve_user_{ADMIN.id}"
    published = json.dumps([branch.files[PATH].decode(), branch.commits])
    assert ADMIN.email not in published and "Ada" not in published


def test_unscorable_run_writes_nothing(branch, rows, monkeypatch):
    def refuse(*args, **kwargs):
        raise NotScorable("forecast covers 1 of 2 dates")

    monkeypatch.setattr(actions.scoring, "score_run", refuse)
    with pytest.raises(NotScorable):
        actions.add_run(3, "Q10", by=ADMIN)
    assert branch.files == {} and branch.commits == [] and rows == {}


@pytest.mark.parametrize("failure", ["fail_upload", "fail_commit"])
def test_lakefs_failure_stores_no_entry(branch, rows, failure):
    setattr(branch, failure, True)
    with pytest.raises(RuntimeError):
        actions.add_run(3, "Q10", by=ADMIN)
    assert rows == {} and branch.files == {} and branch.staged == {}


def test_a_dirty_branch_stores_no_entry(branch, rows):
    branch.pending = ["some/other/file"]
    with pytest.raises(objects.Pending):
        actions.add_run(3, "Q10", by=ADMIN)
    assert rows == {}


def test_db_failure_after_commit_retry_succeeds(branch, rows, monkeypatch):
    add = actions.store.add_entry

    def down(bid, entry):
        raise RuntimeError("database down")

    monkeypatch.setattr(actions.store, "add_entry", down)
    with pytest.raises(RuntimeError, match="database down"):
        actions.add_run(3, "Q10", by=ADMIN)
    assert runs(branch) == ["Q10"] and rows == {}
    monkeypatch.setattr(actions.store, "add_entry", add)
    entry_id = actions.add_run(3, "Q10", by=ADMIN)
    assert rows[entry_id].run_qid == "Q10" and runs(branch) == ["Q10"] and len(branch.commits) == 1


def test_a_run_added_by_someone_else_while_this_one_was_scored_is_a_conflict(branch, rows, monkeypatch):
    score = actions.scoring.score_run

    def slow(bench, run, truth, **kw):
        entry = score(bench, run, truth, **kw)
        rows[99] = entry
        return entry

    monkeypatch.setattr(actions.scoring, "score_run", slow)
    with pytest.raises(actions.Conflict):
        actions.add_run(3, "Q10", by=ADMIN)
    assert branch.commits == []


def test_a_benchmark_retired_while_the_run_was_scored_takes_no_entry(branch, rows, monkeypatch):
    score = actions.scoring.score_run

    def slow(bench, run, truth, **kw):
        monkeypatch.setattr(actions.bstore, "get", lambda bid: {**ROW, "retired_at": "t"})
        return score(bench, run, truth, **kw)

    monkeypatch.setattr(actions.scoring, "score_run", slow)
    with pytest.raises(actions.NotFound):
        actions.add_run(3, "Q10", by=ADMIN)
    assert branch.commits == [] and rows == {}


def test_the_file_and_the_row_are_written_under_the_lock(branch, rows, monkeypatch):
    held = []
    for name in ("add_entry", "remove_entry"):
        inner = getattr(actions.store, name)

        def spy(*args, inner=inner):
            held.append(objects.lock._is_owned())
            return inner(*args)

        monkeypatch.setattr(actions.store, name, spy)
    entry_id = actions.add_run(3, "Q10", by=ADMIN)
    actions.remove_entry(3, entry_id, by=ADMIN)
    assert held == [True, True]


def test_a_benchmark_without_an_object_of_its_own_takes_no_entry(branch, rows, monkeypatch):
    monkeypatch.setattr(actions.bstore, "get", lambda bid: {**ROW, "materialized": json.dumps({"version": 1})})
    monkeypatch.setattr(actions.ckan_client, "list_model_runs", lambda: pytest.fail("refused before scoring"))
    with pytest.raises(actions.Conflict, match="no object"):
        actions.add_run(3, "Q10", by=ADMIN)


def test_removing_an_entry_takes_the_run_out_of_the_file(branch, rows):
    first = actions.add_run(3, "Q10", by=ADMIN)
    actions.add_run(3, "Q11", by=ADMIN)
    actions.remove_entry(3, first, by=ADMIN)
    assert runs(branch) == ["Q11"] and [e.run_qid for e in rows.values()] == ["Q11"]
    assert branch.commits[-1][1]["operation"] == "leaderboard-remove"


def test_removing_an_unknown_entry_writes_nothing(branch, rows):
    actions.add_run(3, "Q10", by=ADMIN)
    with pytest.raises(actions.NotFound):
        actions.remove_entry(3, 12345, by=ADMIN)
    with pytest.raises(actions.NotFound):
        actions.remove_entry(99, 7, by=ADMIN)
    assert len(branch.commits) == 1 and runs(branch) == ["Q10"]


def test_lakefs_failure_keeps_the_entry_active(branch, rows):
    entry_id = actions.add_run(3, "Q10", by=ADMIN)
    branch.fail_commit = True
    with pytest.raises(RuntimeError):
        actions.remove_entry(3, entry_id, by=ADMIN)
    assert entry_id in rows and runs(branch) == ["Q10"]


def test_db_failure_after_the_removal_commit_retry_succeeds(branch, rows, monkeypatch):
    entry_id = actions.add_run(3, "Q10", by=ADMIN)
    remove = actions.store.remove_entry

    def down(bid, eid):
        raise RuntimeError("database down")

    monkeypatch.setattr(actions.store, "remove_entry", down)
    with pytest.raises(RuntimeError, match="database down"):
        actions.remove_entry(3, entry_id, by=ADMIN)
    assert runs(branch) == [] and entry_id in rows
    monkeypatch.setattr(actions.store, "remove_entry", remove)
    actions.remove_entry(3, entry_id, by=ADMIN)
    assert rows == {} and len(branch.commits) == 2


def test_an_entry_of_a_retired_benchmark_can_be_removed(branch, rows, monkeypatch):
    entry_id = actions.add_run(3, "Q10", by=ADMIN)
    monkeypatch.setattr(actions.bstore, "get", lambda bid: {**ROW, "retired_at": "t"})
    actions.remove_entry(3, entry_id, by=ADMIN)
    assert rows == {} and runs(branch) == []
