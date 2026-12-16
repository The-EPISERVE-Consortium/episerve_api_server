"""Tests for the draft benchmark objects in lakeFS (``app.benchmarks.objects``) with lakeFS faked."""

import json
from datetime import date

import pytest
from episerve_specs import validate
from lakefs.exceptions import NotFoundException

from app.benchmarks import descriptor, objects
from app.benchmarks.fdo import component_path, fdo_path, shard

QID = "Q1792300000123"
ROW = {"name": "Flu", "description": "first idea", "dataset_qid": "Q1", "target_column": "v", "date_column": "datum",
       "filters": '[["typ", "Influenza A+B"]]', "test_start": date(2026, 4, 1), "test_end": date(2026, 9, 30),
       "history_start": None, "history_end": None, "input_filename": "input.parquet", "created_by": 16,
       "created_at": "2026-12-16 09:30:00",
       "covariates": '[{"name": "wetter", "dataset_qid": "Q2", "date_column": "day", "columns": ["temp"], '
                     '"filters": [], "aggregation": "mean"}]'}


class FakeObject:
    def __init__(self, branch, path):
        self.branch, self.path = branch, path

    def upload(self, data, mode="wb", pre_sign=False):
        if self.branch.fail_upload:
            raise RuntimeError("upload failed")
        self.branch.staged[self.path] = data

    def delete(self):
        if self.path not in self.branch.files and self.path not in self.branch.staged:
            raise NotFoundException(404, "not found")
        self.branch.staged[self.path] = None

    def reader(self):
        data = self.branch.files.get(self.path)
        if data is None:
            raise NotFoundException(404, "not found")
        import io
        return io.BytesIO(data)


class FakeChange:
    def __init__(self, path):
        self.path = path


class FakeCommit:
    def __init__(self, id):
        self.id = id


class FakeBranch:
    def __init__(self, files=None, pending=()):
        self.files, self.staged, self.pending = dict(files or {}), {}, list(pending)
        self.commits, self.resets, self.fail_upload, self.fail_commit = [], [], False, False
        self.head = FakeCommit("00" * 32)

    def uncommitted(self, max_amount=None):
        changes = [FakeChange(p) for p in self.pending] + [FakeChange(p) for p in self.staged]
        return iter(changes[:max_amount] if max_amount else changes)

    def object(self, path):
        return FakeObject(self, path)

    def commit(self, message, metadata=None):
        if self.fail_commit:
            raise RuntimeError("commit failed")
        for path, data in self.staged.items():
            if data is None:
                self.files.pop(path, None)
            else:
                self.files[path] = data
        self.staged.clear()
        self.head = FakeCommit(f"{len(self.commits) + 1:02d}" * 32)
        self.commits.append((message, dict(metadata or {})))
        return self.head

    def reset_changes(self, path_type="object", path=None):
        self.resets.append(path)
        self.staged.pop(path, None)


@pytest.fixture
def branch(monkeypatch):
    fake = FakeBranch()
    monkeypatch.setattr(objects, "_branch", lambda: fake)
    return fake


def test_pseudonym():
    assert objects.pseudonym(16) == "episerve_user_16"
    assert objects.pseudonym(None) is None


def test_draft_files_are_a_valid_draft_fdo_and_definition():
    files = objects.draft_files(QID, ROW)
    assert set(files) == {fdo_path(QID), component_path(QID, "benchmark-definition.json")}
    record = json.loads(files[fdo_path(QID)])
    result = validate(record, spec="fdo")
    assert result.valid, result.to_dict()
    assert not [i for i in result.to_dict()["issues"] if i.get("severity") == "warning"]
    assert record["@id"] == QID and record["kernel"]["immutable"] is False
    assert record["profile"]["display_name"] == "Benchmark: Flu" and record["profile"]["accessRights"] == "open"
    assert record["profile"]["episerveBenchmark"] == {"status": "draft", "name": "Flu", "description": "first idea",
                                                       "owner": "episerve_user_16"}
    (component,) = record["kernel"]["fdo:hasComponent"]
    assert component["componentId"] == "benchmark-definition.json" and component["@id"]
    assert component["conformsTo"] == descriptor.CONFORMS_TO
    assert sorted(s["@id"] for s in record["provenance"]["prov:wasDerivedFrom"]) == ["Q1", "Q2"]
    definition = json.loads(files[component_path(QID, "benchmark-definition.json")])
    assert descriptor.spec_errors(definition) == []
    assert definition["state"] == "draft" and definition["benchmark"]["filters"] == [["typ", "Influenza A+B"]]
    assert definition["benchmark"]["covariates"][0]["name"] == "wetter"


def test_draft_files_without_a_description_or_owner():
    record = json.loads(objects.draft_files(QID, {**ROW, "description": None})[fdo_path(QID)])
    assert validate(record, spec="fdo").valid and record["profile"]["episerveBenchmark"]["description"] is None
    with pytest.raises(ValueError, match="owner"):
        objects.draft_files(QID, {**ROW, "created_by": None})


def test_commit_uploads_deletes_and_commits_once(branch):
    branch.files[component_path(QID, "old.json")] = b"x"
    version = objects.commit(QID, {fdo_path(QID): b"{}"}, "msg", delete=[component_path(QID, "old.json")],
                             metadata={"episerve_user": "episerve_user_16"})
    assert version == branch.head.id and len(branch.commits) == 1
    assert branch.files == {fdo_path(QID): b"{}"}
    assert branch.commits[0] == ("msg", {"episerve_user": "episerve_user_16"})


def test_commit_refuses_a_dirty_branch(branch):
    branch.pending = ["some/other/file"]
    with pytest.raises(objects.Pending):
        objects.commit(QID, {fdo_path(QID): b"{}"}, "msg")
    assert branch.staged == {} and branch.commits == []


@pytest.mark.parametrize("failure", ["fail_upload", "fail_commit"])
def test_commit_resets_its_paths_on_failure(branch, failure):
    setattr(branch, failure, True)
    paths = [fdo_path(QID), component_path(QID, "benchmark-definition.json")]
    with pytest.raises(RuntimeError):
        objects.commit(QID, {p: b"{}" for p in paths}, "msg", delete=[component_path(QID, "gone.json")])
    assert set(branch.resets) == {*paths, component_path(QID, "gone.json")} and branch.staged == {}


def test_commit_of_nothing_new_makes_no_commit(branch):
    """Deleting files that are already gone (a retried delete) is no change and no commit."""
    assert objects.commit(QID, {}, "msg", delete=[fdo_path(QID)]) == branch.head.id
    assert branch.commits == []


@pytest.mark.parametrize("path", [
    f"{shard(QID)}/{QID}.fdo.json",
    f"{shard(QID)}/components/benchmark-definition.json",
    f"{shard(QID)}/leaderboard.json",
])
def test_allowed_paths(branch, path):
    objects.commit(QID, {path: b"{}"}, "msg")


@pytest.mark.parametrize("path", [
    f"{shard(QID)}/other.json",                                     # not the FDO, not leaderboard.json
    f"{shard('Q1792300000999')}/Q1792300000999.fdo.json",          # another object
    f"{shard(QID)}/Q1792300000999.fdo.json",                       # the FDO of another QID
    f"{shard(QID)}/components/../x.json",
    f"{shard(QID)}/components/sub/x.json",
    f"00/00/00/{QID}/{QID}.fdo.json",                               # wrong shard
])
def test_refused_paths(branch, path):
    with pytest.raises(ValueError):
        objects.commit(QID, {path: b"{}"}, "msg")
    with pytest.raises(ValueError):
        objects.commit(QID, {}, "msg", delete=[path])
    assert branch.commits == [] and branch.staged == {}


def test_update_profile_changes_only_episerve_benchmark_keys(branch):
    files = objects.draft_files(QID, ROW)
    branch.files.update(files)
    before = json.loads(files[fdo_path(QID)])
    objects.update_profile(QID, name="Flu 2", description="second idea")
    after = json.loads(branch.files[fdo_path(QID)])
    assert after["profile"]["episerveBenchmark"] == {**before["profile"]["episerveBenchmark"],
                                                     "name": "Flu 2", "description": "second idea"}
    assert {k: v for k, v in after.items() if k != "profile"} == {k: v for k, v in before.items() if k != "profile"}
    assert {k: v for k, v in after["profile"].items() if k != "episerveBenchmark"} == \
        {k: v for k, v in before["profile"].items() if k != "episerveBenchmark"}
    assert branch.files[component_path(QID, "benchmark-definition.json")] == \
        files[component_path(QID, "benchmark-definition.json")]
    assert len(branch.commits) == 1


def test_update_profile_of_a_missing_object(branch):
    with pytest.raises(LookupError):
        objects.update_profile(QID, status="final")


def test_draft_files_take_an_explicit_owner():
    record = json.loads(objects.draft_files(QID, {**ROW, "created_by": None}, owner="episerve_user_9")[fdo_path(QID)])
    assert record["profile"]["episerveBenchmark"]["owner"] == "episerve_user_9"


def test_owner_of_a_row():
    assert objects.owner_of(ROW) == "episerve_user_16"
    assert objects.owner_of({"created_by": None, "materialized": '{"draft_qid": "%s", "owner": "episerve_user_9"}' % QID}) \
        == "episerve_user_9"
    assert objects.owner_of({"created_by": None, "materialized": None}) is None


def test_update_profile_with_the_values_it_has_makes_no_commit(branch):
    """A retried retire or description change finds the FDO changed already and commits nothing."""
    branch.files.update(objects.draft_files(QID, ROW))
    first = objects.update_profile(QID, description="second idea")
    assert objects.update_profile(QID, description="second idea") == first == branch.head.id
    assert len(branch.commits) == 1


def test_read_head_gives_the_head_commit_the_fdo_and_the_definition(branch):
    assert objects.read_head(QID) == (branch.head.id, None, None)
    files = objects.draft_files(QID, ROW)
    branch.files.update(files)
    head, record, definition = objects.read_head(QID)
    assert head == branch.head.id and record["@id"] == QID
    assert definition == files[component_path(QID, "benchmark-definition.json")]


def test_same_task_compares_the_definition_not_the_name():
    definition = json.loads(objects.draft_files(QID, ROW)[component_path(QID, "benchmark-definition.json")])
    assert descriptor.same_task({**ROW, "name": "Other", "description": "other"}, definition)
    assert not descriptor.same_task({**ROW, "test_end": date(2026, 8, 31)}, definition)
    assert not descriptor.same_task({**ROW, "filters": None}, definition)
    frozen = {"benchmark": {**definition["benchmark"], "history_end": "2026-03-25"}}       # resolved when frozen
    assert descriptor.same_task(ROW, frozen)
    assert not descriptor.same_task({**ROW, "history_end": date(2026, 3, 18)}, frozen)
    assert not descriptor.same_task(ROW, None)
