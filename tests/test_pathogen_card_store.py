"""The lakeFS side of pathogen cards (app.pathogen_cards.store) with a fake lakeFS."""

import json
from types import SimpleNamespace

import pytest
from lakefs.exceptions import NotFoundException

from app.pathogen_cards import store

QID = "Q0591625990785"
HEAD = "c" * 64


class _Object:
    def __init__(self, repo, path):
        self.repo, self.path = repo, path

    def reader(self):
        if self.path not in self.repo.files:
            raise NotFoundException(404, "not found")
        return SimpleNamespace(read=lambda n=None: self.repo.files[self.path])

    def upload(self, data, mode, pre_sign):
        self.repo.files[self.path] = data


class _Repo:
    last = None

    pending: list = []          # paths staged by someone else
    fail_commit = False

    def __init__(self, name, client=None):
        self.name, self.files, self.commits, self.reset = name, {}, [], []
        _Repo.last = self

    def branch(self, name):
        repo = self

        def commit(message, metadata):
            if repo.fail_commit:
                raise RuntimeError("lakeFS is down")
            repo.commits.append((name, message, metadata))
            return SimpleNamespace(id=HEAD)

        def reset_changes(path_type, path):
            repo.reset.append((path_type, path))
            repo.files.pop(path, None)

        return SimpleNamespace(head=SimpleNamespace(id="stale"), object=lambda p: _Object(repo, p), commit=commit,
                               uncommitted=lambda max_amount=None: iter(SimpleNamespace(path=p) for p in repo.pending),
                               reset_changes=reset_changes)

    def ref(self, ref):
        repo = self
        return SimpleNamespace(object=lambda p: _Object(repo, p), log=repo.log)

    def log(self, max_amount=None, objects=None):
        self.logged = objects
        yield SimpleNamespace(id="d" * 64, creation_date=5, message="m", committer="lakefs-user",
                              metadata={"episerve_user": "Ada", "operation": "add", "records": "ev-0001,ev-0002"})
        yield SimpleNamespace(id="e" * 64, creation_date=4, message="by hand", committer="tim", metadata={})


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    monkeypatch.setattr(_Repo, "pending", [])
    monkeypatch.setattr(_Repo, "fail_commit", False)
    monkeypatch.setattr(store.lakefs_client, "_client", lambda: None)
    monkeypatch.setattr(store.lakefs, "Repository", _Repo)
    monkeypatch.setattr(store.settings, "lakefs_pathogen_cards_repo", "pathogen-cards")


def test_paths_follow_the_sharding():
    assert store.paths("q0591625990785") == ("05/91/62/Q0591625990785/Q0591625990785.fdo.json",
                                             "05/91/62/Q0591625990785/components/pathogen-card.json")


def test_write_then_read_and_missing_files():
    commit = store.write(QID, {"a": "ä"}, {"b": 1}, "msg", {"operation": "add"})
    repo = _Repo.last
    assert commit == HEAD and repo.name == "pathogen-cards"
    assert repo.commits == [("main", "msg", {"operation": "add"})]
    fdo_path, card_path = store.paths(QID)
    assert repo.files[card_path] == '{\n "a": "ä"\n}\n'.encode()
    assert json.loads(repo.files[fdo_path]) == {"b": 1}
    assert _Repo("x").ref(HEAD).object(card_path) and store.read_raw(QID, HEAD) == (None, None)


def test_write_refuses_changes_nobody_committed():
    _Repo.pending = ["05/91/62/Q0591625990785/notes.txt"]
    with pytest.raises(store.Pending, match="notes.txt"):
        store.write(QID, {"a": 1}, {"b": 1}, "msg", {})
    assert _Repo.last.files == {} and _Repo.last.commits == []


def test_a_failed_write_is_undone():
    _Repo.fail_commit = True
    with pytest.raises(RuntimeError, match="down"):
        store.write(QID, {"a": 1}, {"b": 1}, "msg", {})
    repo = _Repo.last
    fdo_path, card_path = store.paths(QID)
    assert repo.files == {} and repo.reset == [("object", card_path), ("object", fdo_path)]


def test_history_reads_the_commit_metadata():
    entries = store.history(QID)
    assert _Repo.last.logged == list(store.paths(QID))
    assert entries[0] == {"version": "d" * 64, "at": 5, "message": "m", "user": "Ada", "operation": "add",
                          "records": ["ev-0001", "ev-0002"]}
    assert entries[1]["user"] == "tim" and entries[1]["operation"] == "" and entries[1]["records"] == []


def test_indentation_is_kept():
    assert store.indent_of(b'{\n  "a": 1\n}\n') == 2
    assert store.indent_of(b'{\n "a": 1\n}\n') == 1
    assert store.indent_of(None) == 1 and store.indent_of(b"{}") == 1
    assert store.dump_card({"a": 1}, 2) == b'{\n  "a": 1\n}\n'
