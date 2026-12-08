"""The frozen definition follows the benchmark-definition spec, and recovery checks it against the spec."""

import json

import pytest
from episerve_specs import validate

from app.benchmarks import actions, descriptor
from app.benchmarks.definition import DefinitionError
from tests.test_benchmarks_actions import COVARIATES, CREATOR, _row, world  # noqa: F401  (fixture)

FILES_COMMIT = "ee" * 32          # the commit the world fixture's finalize writes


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


def _without_conforms_to(data: bytes) -> bytes:
    """The same definition as older versions in lakeFS history have it: no conformsTo."""
    document = json.loads(data)
    del document["conformsTo"]
    return descriptor._serialize(document)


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
    old = _without_conforms_to(data)
    assert descriptor.rebuild_row(old, object_commit=FILES_COMMIT)["id"] == 3
    damaged = json.loads(data)
    damaged["benchmark"]["typo"] = 1
    damaged["recipe"]["commit"] = "a" * 64
    with pytest.raises(DefinitionError) as error:
        descriptor.rebuild_row(json.dumps(damaged).encode(), object_commit=FILES_COMMIT)
    assert "typo" in str(error.value) and "recipe/commit" in str(error.value)


def test_only_a_missing_conforms_to_is_accepted_for_older_files(world):
    _, data, _ = _finalized(world)
    old = json.loads(_without_conforms_to(data))
    assert descriptor.spec_errors(old, allow_missing_conforms_to=True) == []
    assert any("conformsTo" in e for e in descriptor.spec_errors(old))
    wrong = dict(old, conformsTo="https://example.org/other.json")
    assert descriptor.spec_errors(wrong, allow_missing_conforms_to=True)   # a wrong one is still an error
