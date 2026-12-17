"""The background job: download, then commit next to the publication."""

import json
import logging
import threading
from concurrent.futures import Future

import pytest

from app.publications import store
from app.publications.fulltext import job, sources
from app.publications.fulltext.fetch import Fetched
from tests.fakes import make_user

QID = "Q8468264104633"
USER = make_user(2, rights=("publications",), email="e@example.org")
FOUND = {"pdf": Fetched("https://a/p.pdf", "application/pdf", b"%PDF-1"), "html": Fetched("https://a/h", "text/html", b"<p>")}


@pytest.fixture
def lake(monkeypatch):
    state = {"fdo": json.dumps({"kernel": {"fdo:hasComponent": []}}).encode(), "writes": []}
    monkeypatch.setattr(store, "head", lambda: "a" * 64)
    monkeypatch.setattr(store, "read_raw", lambda qid, commit: state["fdo"])

    def write(qid, files, message, metadata):
        state["writes"].append((qid, files, message, metadata))
        return "b" * 64
    monkeypatch.setattr(store, "write_fulltext", write)
    monkeypatch.setattr(sources, "find", lambda doi, title: FOUND)
    return state


def run():
    return job.run(QID, "10.1234/abc", "A title", USER)


def test_stores_what_was_found(lake):
    assert run() == "b" * 64
    [(qid, files, message, meta)] = lake["writes"]
    assert qid == QID and files == {"pdf": b"%PDF-1", "html": b"<p>"}
    assert message == f"{QID}: fulltext ({USER.name})"
    assert meta == {"episerve_user": USER.name, "episerve_user_id": str(USER.id), "operation": "fulltext",
                    "source_pdf": "https://a/p.pdf", "source_html": "https://a/h"}


def test_the_fdo_is_untouched(lake, monkeypatch):
    before = lake["fdo"]
    monkeypatch.setattr(store, "write", lambda *a: pytest.fail("the fdo.json must not be written"))
    run()
    assert lake["fdo"] == before


def test_nothing_found(lake, monkeypatch):
    monkeypatch.setattr(sources, "find", lambda doi, title: {})
    assert run() is None and lake["writes"] == []


def test_deleted_while_downloading(lake, monkeypatch):
    def find(doi, title):
        lake["fdo"] = None
        return FOUND
    monkeypatch.setattr(sources, "find", find)
    assert run() is None and lake["writes"] == []


@pytest.mark.parametrize("error", [store.Pending("dirty"), OSError("down")])
def test_a_failing_commit_is_logged(lake, monkeypatch, caplog, error):
    def write(*args):
        raise error
    monkeypatch.setattr(store, "write_fulltext", write)
    with caplog.at_level(logging.WARNING):
        assert run() is None
    assert QID in caplog.text


@pytest.mark.real_enqueue
def test_enqueue_hands_the_job_to_the_executor(monkeypatch):
    calls = []

    class Executor:
        def submit(self, fn, *args):
            calls.append((fn, args))
            return Future()
    monkeypatch.setattr(job, "_executor", Executor())
    job.enqueue(QID, "10.1234/abc", "A title", USER)
    assert calls == [(job.run, (QID, "10.1234/abc", "A title", USER))]


@pytest.mark.real_enqueue
def test_enqueue_never_raises(monkeypatch):
    class Broken:
        def submit(self, *args):
            raise RuntimeError("shutting down")
    monkeypatch.setattr(job, "_executor", Broken())
    job.enqueue(QID, "10.1234/abc", "A title", USER)


def test_one_job_at_a_time():
    assert job._executor._max_workers == 1


# ── shutdown ──────────────────────────────────────────────────────────────────

def test_no_commit_is_started_once_the_server_is_stopping(lake, monkeypatch):
    monkeypatch.setattr(job, "_stopping", threading.Event())

    def find(doi, title):
        job._stopping.set()
        return FOUND
    monkeypatch.setattr(sources, "find", find)
    assert run() is None and lake["writes"] == []


def test_shutdown_drops_the_queued_jobs(monkeypatch):
    calls = []

    class Executor:
        def shutdown(self, wait, cancel_futures):
            calls.append((wait, cancel_futures))
    monkeypatch.setattr(job, "_stopping", threading.Event())
    monkeypatch.setattr(job, "_executor", Executor())
    job.shutdown()
    assert job._stopping.is_set() and calls == [(False, True)]


def test_the_app_calls_it_when_it_stops():
    from app.main import app
    assert job.shutdown in app.router.on_shutdown
