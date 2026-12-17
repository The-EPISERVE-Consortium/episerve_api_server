"""Test configuration.

Allow insecure default secrets so importing ``app.main`` (which now fails
closed on a shipped-default SESSION_SECRET) works in the test suite.
"""

import os

os.environ.setdefault("ALLOW_INSECURE_DEFAULT_SECRETS", "1")

import pytest

from tests.fakes import install_users, make_user

ADMIN = make_user()


@pytest.fixture(autouse=True)
def _no_catalog_for_qids(monkeypatch):
    """No catalog entry has the QID of a new card or publication (tests/test_qid.py tests the check)."""
    from app.clients import ckan
    monkeypatch.setattr(ckan, "entry_kind", lambda qid: None)


@pytest.fixture(autouse=True)
def _no_lakefs_for_benchmark_qids(monkeypatch):
    """Without lakeFS: no benchmark object has the QID that was just minted (tests/test_benchmark_free_qid.py tests the check)."""
    from app.clients import lakefs
    monkeypatch.setattr(lakefs, "benchmark_qid_taken", lambda qid: False)


@pytest.fixture(autouse=True)
def _no_pubmed(monkeypatch):
    """No test asks PubMed (tests/test_pubmed_abstract.py tests the lookup with a fake)."""
    from app.publications import doi
    monkeypatch.setattr(doi, "_pubmed_article", lambda doi_, get=None: None)


@pytest.fixture(autouse=True)
def _no_fulltext_download(request, monkeypatch):
    """Adding a publication in a test starts no download (tests/test_fulltext_job.py tests the job)."""
    if "real_enqueue" in request.keywords:
        return
    from app.publications.fulltext import job
    monkeypatch.setattr(job, "enqueue", lambda *args: None)


def pytest_configure(config):
    config.addinivalue_line("markers", "real_enqueue: the test calls the real fulltext job.enqueue")


@pytest.fixture(autouse=True)
def _known_users(monkeypatch):
    """Without a database: user 1 is an admin (the tests' AUTH headers belong to it)."""
    install_users(monkeypatch, ADMIN)


@pytest.fixture(autouse=True)
def _fresh_login_guard():
    from app import login_guard
    login_guard._failures.clear()
    yield
    login_guard._failures.clear()


@pytest.fixture(autouse=True)
def _fresh_catalog_cache():
    from app import http_cache
    from app.clients import ckan
    ckan.clear_cache()
    http_cache.clear_cache()
    yield
    ckan.clear_cache()
    http_cache.clear_cache()


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    from app import http_guards
    http_guards.reset_rate_limits()
    yield
    http_guards.reset_rate_limits()
