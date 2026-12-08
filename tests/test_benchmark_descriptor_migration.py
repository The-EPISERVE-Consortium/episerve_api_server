"""The frozen definition follows the benchmark-definition spec, and older definitions are migrated to it."""

import hashlib
import json
from copy import deepcopy

import pytest
from episerve_specs import validate

from app.benchmarks import actions, descriptor
from app.benchmarks.definition import DefinitionError
from tests.test_benchmarks_actions import COVARIATES, CREATOR, _final, _row, world  # noqa: F401  (fixture)

FILES_COMMIT = "ee" * 32          # the commit the world fixture's finalize writes
EXPORT_COMMIT = "dd" * 32
MIGRATION_COMMIT = "ff" * 32


def _finalized(world, covariates=True):
    """Finalize benchmark 3 and return (manifest, definition bytes, FDO record) as finalize wrote them."""
    if covariates:
        world["state"]["row"] = _row(covariates=json.dumps(COVARIATES))
    actions.finalize(3, by=CREATOR)
    manifest = world["log"]["finalized"][0][1]["materialized"]
    files = world["log"]["written"][0][0]
    data = files[actions.fdo.component_path(manifest["qid"], descriptor.COMPONENT)]
    record = json.loads(files[actions.fdo.fdo_path(manifest["qid"])])
    return manifest, data, record


def _before_the_spec(data: bytes) -> bytes:
    """The same definition as written before the spec existed: no conformsTo."""
    document = json.loads(data)
    del document["conformsTo"]
    return descriptor._serialize(document)


class Lake:
    """The benchmarks repository and the database pointer, faked for one benchmark."""

    def __init__(self, world, monkeypatch, manifest, data, record, *, pointer_commit=None):
        self.world, self.manifest, self.writes, self.replaced = world, deepcopy(manifest), [], []
        sha = hashlib.sha256(data).hexdigest()
        self.manifest["definition"] = {**descriptor.file_metadata(manifest["qid"], data)}
        if pointer_commit:
            self.manifest["definition"]["commit"] = pointer_commit
        self.record = deepcopy(record)
        self.record["profile"]["episerveBenchmark"]["files"]["definition"] = {
            "component": descriptor.COMPONENT, "media_type": "application/json", "sha256": sha}
        self.objects = {pointer_commit or manifest["commit"]: (data, self.record)}
        self.replace_answer = True
        world["state"]["row"] = _final(covariates=world["state"]["row"].get("covariates"),
                                       materialized=json.dumps(self.manifest))
        monkeypatch.setattr(actions.lakefs_client, "read_benchmark_component", self.read_component)
        monkeypatch.setattr(actions.lakefs_client, "read_benchmark_fdo", self.read_fdo)
        monkeypatch.setattr(actions.lakefs_client, "write_benchmark_objects", self.write)
        monkeypatch.setattr(actions.store, "replace_definition", self.replace)

    def read_component(self, commit, qid, filename, max_bytes):
        assert qid == self.manifest["qid"] and filename == descriptor.COMPONENT
        return self.objects[commit][0]

    def read_fdo(self, commit, qid, max_bytes):
        return deepcopy(self.objects[commit][1])

    def write(self, files, message):
        self.writes.append((files, message))
        qid = self.manifest["qid"]
        previous = self.objects[self.manifest["definition"].get("commit") or self.manifest["commit"]][0]
        self.objects[MIGRATION_COMMIT] = (files.get(actions.fdo.component_path(qid, descriptor.COMPONENT), previous),
                                          json.loads(files[actions.fdo.fdo_path(qid)]))   # unchanged files carry over
        return "main", MIGRATION_COMMIT

    def replace(self, benchmark_id, pointer, *, expected_commit, expected_sha256):
        self.replaced.append((benchmark_id, pointer, expected_commit, expected_sha256))
        if self.replace_answer:
            self.manifest["definition"] = pointer
            self.world["state"]["row"]["materialized"] = json.dumps(self.manifest)
        return self.replace_answer


@pytest.mark.parametrize("covariates", [True, False])
def test_a_new_definition_conforms_to_the_spec(world, covariates):
    _, data, _ = _finalized(world, covariates)
    document = json.loads(data)
    assert document["conformsTo"] == "https://api.episerve.zib.de/schemas/benchmark-definition/v1.json"
    assert "commit" not in document["generated_files"]          # written before its own commit exists
    result = validate(document)
    assert result.spec == "benchmark-definition" and result.issues == [], [str(i) for i in result.issues]


def test_a_new_definition_with_its_commit_also_conforms(world):
    _, data, _ = _finalized(world)
    document = json.loads(data)
    document["generated_files"]["commit"] = FILES_COMMIT
    assert validate(document).issues == []


def test_recovery_reports_every_spec_error_and_accepts_files_without_conforms_to(world):
    manifest, data, _ = _finalized(world)
    old = _before_the_spec(data)
    assert descriptor.rebuild_row(old, object_commit=FILES_COMMIT)["id"] == 3
    damaged = json.loads(data)
    damaged["benchmark"]["typo"] = 1
    damaged["recipe"]["commit"] = "a" * 64
    with pytest.raises(DefinitionError) as error:
        descriptor.rebuild_row(json.dumps(damaged).encode(), object_commit=FILES_COMMIT)
    assert "typo" in str(error.value) and "recipe/commit" in str(error.value)


def test_a_definition_written_at_finalization_is_migrated(world, monkeypatch):
    manifest, data, record = _finalized(world)
    old = _before_the_spec(data)
    lake = Lake(world, monkeypatch, manifest, old, record)
    old_sha = hashlib.sha256(old).hexdigest()

    dry = actions.migrate_definition(3)
    assert dry["status"] == "would migrate" and dry["old_sha256"] == old_sha
    assert lake.writes == [] and lake.replaced == []

    report = actions.migrate_definition(3, dry_run=False)
    assert report["status"] == "migrated" and report["commit"] == MIGRATION_COMMIT
    files, message = lake.writes[0]
    qid = manifest["qid"]
    assert sorted(files) == sorted([actions.fdo.component_path(qid, descriptor.COMPONENT), actions.fdo.fdo_path(qid)])
    assert message == "benchmark 3: definition conforms to benchmark-definition v1"
    new = files[actions.fdo.component_path(qid, descriptor.COMPONENT)]
    before, after = json.loads(old), json.loads(new)
    assert after["conformsTo"] == descriptor.CONFORMS_TO
    assert after["generated_files"]["commit"] == FILES_COMMIT               # the data files' commit, made explicit
    assert after["exported_at"] != before["exported_at"]
    assert after["benchmark"]["finalized_at"] == before["benchmark"]["finalized_at"]
    for key in ("conformsTo", "exported_at"):
        after.pop(key), before.pop(key, None)
    after["generated_files"].pop("commit")
    assert after == before                                                   # nothing else changed
    assert validate(json.loads(new)).issues == []

    sha = hashlib.sha256(new).hexdigest()
    fdo_record = json.loads(files[actions.fdo.fdo_path(qid)])
    assert fdo_record["profile"]["episerveBenchmark"]["files"]["definition"]["sha256"] == sha
    assert fdo_record["profile"]["episerveBenchmark"]["files"]["input"] == \
        record["profile"]["episerveBenchmark"]["files"]["input"]
    checked = validate(fdo_record, spec="fdo", version="1")
    assert checked.valid and not checked.warnings, checked.issues
    (bid, pointer, expected_commit, expected_sha), = lake.replaced
    assert (bid, expected_commit, expected_sha) == (3, FILES_COMMIT, old_sha)
    assert pointer == {"qid": qid, "component": descriptor.COMPONENT, "media_type": "application/json",
                       "sha256": sha, "commit": MIGRATION_COMMIT}

    restored = descriptor.rebuild_row(new, object_commit=MIGRATION_COMMIT)
    assert json.loads(restored["materialized"])["commit"] == FILES_COMMIT     # pin did not move

    again = actions.migrate_definition(3, dry_run=False)
    assert again["status"] == "current" and len(lake.writes) == 1


def test_an_exported_definition_keeps_its_explicit_commit(world, monkeypatch):
    manifest, data, record = _finalized(world)
    document = json.loads(_before_the_spec(data))
    document["generated_files"]["commit"] = FILES_COMMIT
    old = descriptor._serialize(document)
    lake = Lake(world, monkeypatch, manifest, old, record, pointer_commit=EXPORT_COMMIT)
    report = actions.migrate_definition(3, dry_run=False)
    assert report["status"] == "migrated"
    new = json.loads(lake.writes[0][0][actions.fdo.component_path(manifest["qid"], descriptor.COMPONENT)])
    assert new["generated_files"]["commit"] == FILES_COMMIT


def test_a_changed_pointer_is_a_conflict(world, monkeypatch):
    manifest, data, record = _finalized(world)
    lake = Lake(world, monkeypatch, manifest, _before_the_spec(data), record)
    lake.replace_answer = False
    with pytest.raises(actions.Conflict, match="changed while"):
        actions.migrate_definition(3, dry_run=False)


def test_a_file_that_does_not_match_its_checksum_is_not_touched(world, monkeypatch):
    manifest, data, record = _finalized(world)
    lake = Lake(world, monkeypatch, manifest, _before_the_spec(data), record)
    lake.objects[FILES_COMMIT] = (data, lake.record)                       # other bytes than the pointer names
    with pytest.raises(actions.Conflict, match="checksum"):
        actions.migrate_definition(3, dry_run=False)
    assert lake.writes == []


def test_a_definition_that_would_not_conform_is_not_written(world, monkeypatch):
    manifest, data, record = _finalized(world)
    document = json.loads(_before_the_spec(data))
    document["benchmark"]["typo"] = 1
    lake = Lake(world, monkeypatch, manifest, descriptor._serialize(document), record)
    with pytest.raises(DefinitionError, match="typo"):
        actions.migrate_definition(3, dry_run=False)
    assert lake.writes == []


def test_migrate_all_reports_each_benchmark(world, monkeypatch):
    manifest, data, record = _finalized(world)
    Lake(world, monkeypatch, manifest, _before_the_spec(data), record)
    rows = [{"id": 3, "materialized": world["state"]["row"]["materialized"]},
            {"id": 2, "materialized": json.dumps({"qid": "Q1", "commit": FILES_COMMIT})},
            {"id": 5, "materialized": world["state"]["row"]["materialized"]}]
    monkeypatch.setattr(actions.store, "list_finalized", lambda: rows)
    reports = actions.migrate_definitions()
    assert [(r["id"], r["status"]) for r in reports] == [(2, "no definition"), (3, "would migrate"), (5, "error")]
    assert "Benchmark 5 not found" in reports[2]["reason"]


def _without_fdo_conforms_to(record: dict) -> dict:
    """The FDO record as the platform wrote it before it named the FDO spec."""
    return {key: value for key, value in record.items() if key != "conformsTo"}


def test_a_pre_spec_definition_and_its_fdo_record_are_migrated_together(world, monkeypatch):
    manifest, data, record = _finalized(world)
    lake = Lake(world, monkeypatch, manifest, _before_the_spec(data), _without_fdo_conforms_to(record))
    assert actions.migrate_definition(3)["changes"] == ["definition", "fdo"]
    report = actions.migrate_definition(3, dry_run=False)
    assert report["status"] == "migrated" and report["changes"] == ["definition", "fdo"]
    written = json.loads(lake.writes[0][0][actions.fdo.fdo_path(manifest["qid"])])
    assert written["conformsTo"] == "https://api.episerve.zib.de/schemas/fdo/v1.json"
    assert list(written)[:4] == ["@context", "@id", "@type", "conformsTo"]
    result = validate(written)
    assert result.spec == "fdo" and result.issues == [], [str(i) for i in result.issues]
    assert actions.migrate_definition(3, dry_run=False)["status"] == "current"


def test_a_conforming_definition_only_gets_its_fdo_record_updated(world, monkeypatch):
    manifest, data, record = _finalized(world)
    lake = Lake(world, monkeypatch, manifest, data, _without_fdo_conforms_to(record))   # definition already conforms
    dry = actions.migrate_definition(3)
    assert dry["status"] == "would migrate" and dry["changes"] == ["fdo"] and lake.writes == []
    report = actions.migrate_definition(3, dry_run=False)
    assert report["status"] == "migrated" and report["changes"] == ["fdo"]
    assert report["sha256"] == report["old_sha256"] == hashlib.sha256(data).hexdigest()
    (files, message), = lake.writes
    qid = manifest["qid"]
    assert list(files) == [actions.fdo.fdo_path(qid)]                         # the definition file is not rewritten
    assert message == "benchmark 3: FDO record names the fdo v1 spec"
    written = json.loads(files[actions.fdo.fdo_path(qid)])
    assert written["conformsTo"] == actions.fdo.FDO_CONFORMS_TO
    assert written["profile"] == record["profile"]                            # same checksums, same files
    (bid, pointer, expected_commit, expected_sha), = lake.replaced            # same file, now at the new commit
    assert (bid, expected_commit, expected_sha) == (3, FILES_COMMIT, report["old_sha256"])
    assert pointer["sha256"] == report["old_sha256"] and pointer["commit"] == MIGRATION_COMMIT
    assert validate(written).issues == []
    again = actions.migrate_definition(3, dry_run=False)                      # reads the record at the new commit
    assert again["status"] == "current" and len(lake.writes) == 1


def test_an_fdo_record_that_would_not_conform_is_not_written(world, monkeypatch):
    manifest, data, record = _finalized(world)
    broken = _without_fdo_conforms_to(record)
    broken["profile"]["accessRights"] = 5
    lake = Lake(world, monkeypatch, manifest, data, broken)
    with pytest.raises(DefinitionError, match="FDO record would not conform"):
        actions.migrate_definition(3, dry_run=False)
    assert lake.writes == []
