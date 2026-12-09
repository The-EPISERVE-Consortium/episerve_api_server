"""A new benchmark object never reuses a QID that is stored already."""

import pytest

from app.benchmarks import actions
from app.leaderboard.loaders import LoadError


def test_a_free_qid_is_used_as_minted(monkeypatch):
    monkeypatch.setattr(actions.fdo, "mint_qid", lambda: "Q1792000000001")
    assert actions._free_qid() == "Q1792000000001"


def test_a_taken_qid_is_minted_again(monkeypatch):
    minted = iter(["Q1792000000001", "Q1792000000001", "Q1792000000002"])
    monkeypatch.setattr(actions.fdo, "mint_qid", lambda: next(minted))
    monkeypatch.setattr(actions.lakefs_client, "benchmark_qid_taken", lambda qid: qid == "Q1792000000001")
    assert actions._free_qid() == "Q1792000000002"


def test_every_qid_taken_is_an_error(monkeypatch):
    monkeypatch.setattr(actions.lakefs_client, "benchmark_qid_taken", lambda qid: True)
    with pytest.raises(LoadError, match="free QID"):
        actions._free_qid(attempts=3)


def test_a_repository_that_cannot_be_asked_does_not_block(monkeypatch):
    def down(qid):
        raise OSError("lakeFS is down")
    monkeypatch.setattr(actions.fdo, "mint_qid", lambda: "Q1792000000003")
    monkeypatch.setattr(actions.lakefs_client, "benchmark_qid_taken", down)
    assert actions._free_qid() == "Q1792000000003"


def test_the_check_looks_for_the_fdo_of_the_object(monkeypatch):
    from app.clients import lakefs
    seen = []

    class Obj:
        def exists(self):
            return True

    class Branch:
        def object(self, path):
            seen.append(path)
            return Obj()

    class Repo:
        def __init__(self, name, client=None):
            seen.append(name)

        def branch(self, name):
            return Branch()
    monkeypatch.undo()
    monkeypatch.setattr(lakefs.lakefs, "Repository", Repo)
    monkeypatch.setattr(lakefs, "_client", lambda: None)
    assert lakefs.benchmark_qid_taken("q1792000000001") is True
    assert seen[1] == "17/92/00/Q1792000000001/Q1792000000001.fdo.json"
