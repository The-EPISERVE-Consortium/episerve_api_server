"""The full-text files in lakeFS: paths and commit rules, against a fake branch."""

from types import SimpleNamespace

import pytest

from app.publications import store

QID = "Q8468264104633"
FDO = store.path(QID)
BASE = FDO.rsplit("/", 1)[0]
PDF = f"{BASE}/fulltext/{QID}_fulltext.pdf"
HTML = f"{BASE}/fulltext/{QID}_fulltext.html"


class Branch:
    def __init__(self, files=(), dirty=(), fail_commit=False):
        self.files = {p: b"old" for p in files}
        self.dirty, self.fail_commit = list(dirty), fail_commit
        self.commits, self.resets, self.touched = [], [], []

    def uncommitted(self, max_amount=None):
        return [SimpleNamespace(path=p) for p in self.dirty]

    def objects(self, prefix=""):
        return [SimpleNamespace(path=p) for p in sorted(self.files) if p.startswith(prefix)]

    def object(self, path):
        def upload(data, mode, pre_sign):
            self.touched.append(path)
            self.files[path] = data

        def delete():
            self.touched.append(path)
            del self.files[path]
        return SimpleNamespace(upload=upload, delete=delete)

    def commit(self, message, metadata):
        if self.fail_commit:
            raise OSError("lakeFS is down")
        self.commits.append((message, metadata))
        return SimpleNamespace(id="c" * 64)

    def reset_changes(self, path_type, path):
        self.resets.append(path)


@pytest.fixture
def use(monkeypatch):
    def _use(branch):
        monkeypatch.setattr(store, "_repo", lambda: SimpleNamespace(branch=lambda name: branch))
        return branch
    return _use


def test_paths():
    assert store.fulltext_path(QID, "pdf") == PDF
    assert store.fulltext_path(QID, "html") == HTML


def test_both_files_in_one_commit(use):
    b = use(Branch([FDO]))
    assert store.write_fulltext(QID, {"pdf": b"%PDF-", "html": b"<p>"}, "m", {"k": "v"}) == "c" * 64
    assert b.files == {FDO: b"old", PDF: b"%PDF-", HTML: b"<p>"}
    assert b.commits == [("m", {"k": "v"})]


def test_a_dirty_branch_is_left_alone(use):
    b = use(Branch([FDO], dirty=["someone/else.json"]))
    with pytest.raises(store.Pending):
        store.write_fulltext(QID, {"pdf": b"%PDF-"}, "m", {})
    assert b.touched == [] and b.resets == []


def test_a_failed_commit_resets_only_its_own_paths(use):
    b = use(Branch([FDO], fail_commit=True))
    with pytest.raises(OSError):
        store.write_fulltext(QID, {"pdf": b"%PDF-", "html": b"<p>"}, "m", {})
    assert sorted(b.resets) == sorted([PDF, HTML])
