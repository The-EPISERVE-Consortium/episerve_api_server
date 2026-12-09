"""Guards against oversized bodies, missing HEAD and headers, owner checks, restricted cards and the catalog cache."""

import copy
from datetime import date

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app import http_guards
from app.benchmarks import actions as bactions
from app.clients import ckan
from app.main import app
from app.pathogen_cards import edit, store
from app.routers import pathogen_cards, scenario_cards
from tests.fakes import bearer, install_users, make_user

client = TestClient(app)


# --- F1: body limit -------------------------------------------------------------------------------------------------

def _echo_app(max_bytes: int) -> TestClient:
    small = FastAPI()
    small.add_middleware(http_guards.BodyLimitMiddleware, max_bytes=max_bytes)

    @small.post("/echo")
    async def echo(request: Request):
        return {"size": len(await request.body())}

    return TestClient(small)


def test_a_body_over_the_limit_is_refused_by_its_content_length_before_it_is_read():
    response = _echo_app(100).post("/echo", content=b"x" * 101)
    assert response.status_code == 413 and "100" in response.json()["detail"]


def test_a_body_at_the_limit_is_accepted():
    assert _echo_app(100).post("/echo", content=b"x" * 100).json() == {"size": 100}


def test_a_chunked_body_without_content_length_is_cut_off_at_the_limit():
    response = _echo_app(100).post("/echo", content=iter([b"x" * 60, b"x" * 60]))
    assert response.status_code == 413


def test_the_real_app_refuses_a_huge_login_body_without_parsing_it():
    huge = b'{"username": "a@b.c", "password": "' + b"x" * (http_guards.MAX_BODY_BYTES + 1) + b'"}'
    response = client.post("/auth/token", content=huge, headers={"content-type": "application/json"})
    assert response.status_code == 413


# --- F7 and F6: HEAD, security headers ------------------------------------------------------------------------------

def test_head_is_served_like_get_without_a_body():
    get, head = client.get("/health"), client.head("/health")
    assert head.status_code == 200 and head.content == b""
    assert head.headers["content-type"] == get.headers["content-type"]


def test_responses_carry_the_security_headers():
    headers = client.get("/health").headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "SAMEORIGIN"
    assert headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "max-age=31536000" in headers["strict-transport-security"]


# --- F2: owners and admins ------------------------------------------------------------------------------------------

CREATOR = make_user(7, ("benchmarks",), email="creator@example.org")
OTHER = make_user(8, ("benchmarks",), email="other@example.org")
ADMIN = make_user(9, ("admin",), email="admin@example.org")


@pytest.fixture
def stored(monkeypatch):
    row = {"id": 3, "name": "Flu", "created_by": 7, "finalized_at": None, "retired_at": None}
    monkeypatch.setattr(bactions, "_row", lambda bid: row)
    monkeypatch.setattr(bactions, "_draft_row", lambda bid: row)
    monkeypatch.setattr(bactions.store, "retire", lambda bid: True)
    return row


def test_only_the_creator_or_an_admin_may_change_a_draft(stored):
    assert bactions.may_change(stored, CREATOR) and bactions.may_change(stored, ADMIN)
    assert not bactions.may_change(stored, OTHER)
    assert not bactions.may_change({**stored, "created_by": None}, CREATOR)   # no recorded creator: admins only
    assert bactions.may_change({**stored, "created_by": None}, ADMIN)


def test_update_draft_and_retire_refuse_other_users_before_changing_anything(stored):
    with pytest.raises(bactions.Forbidden):
        bactions.update_draft(3, by=OTHER, name="Mine now")
    with pytest.raises(bactions.Forbidden):
        bactions.retire(3, by=OTHER)
    bactions.retire(3, by=CREATOR)
    bactions.retire(3, by=ADMIN)


def test_adding_and_removing_leaderboard_entries_is_for_admins_only(monkeypatch):
    install_users(monkeypatch, CREATOR, ADMIN)
    assert client.post("/benchmarks/3/entries", json={"run_qid": "Q1"}, headers=bearer(CREATOR)).status_code == 403
    assert client.delete("/benchmarks/3/entries/1", headers=bearer(CREATOR)).status_code == 403
    assert client.post("/benchmarks/3/entries", json={"run_qid": "Q1"}).status_code in (401, 403)


def test_the_patch_and_retire_routes_answer_403_to_another_maintainer(monkeypatch, stored):
    install_users(monkeypatch, OTHER)
    monkeypatch.setattr("app.routers.benchmarks.bactions.get", lambda bid, include_draft=False: stored)
    assert client.patch("/benchmarks/3", json={"name": "x"}, headers=bearer(OTHER)).status_code == 403
    assert client.post("/benchmarks/3/retire", headers=bearer(OTHER)).status_code == 403


# --- F3: restricted cards on the document route ---------------------------------------------------------------------

@pytest.mark.parametrize("module, right", [(pathogen_cards, "pathogen-cards"), (scenario_cards, "scenario-cards")])
def test_a_restricted_card_document_is_only_for_users_who_may_write_cards(monkeypatch, module, right):
    document = {"qid": "Q1", "version": "a" * 64, "status": "draft", "card_version": "", "card": {},
                "fdo": {"profile": {"accessRights": "restricted"}}}
    monkeypatch.setattr(module.actions, "document", lambda qid, version=None: copy.deepcopy(document))
    monkeypatch.setattr(module, "_catalog", lambda: [{"qid": "Q1", "access": "restricted"}])
    writer = make_user(5, (right,), email="w@example.org")
    reader = make_user(6, ("benchmarks",), email="r@example.org")
    install_users(monkeypatch, writer, reader)
    url = f"/{module.router.prefix.strip('/')}/Q1/document"
    assert client.get(url).status_code == 403
    assert client.get(url, headers=bearer(reader)).status_code == 403
    assert client.get(url, headers=bearer(writer)).status_code != 403


@pytest.mark.parametrize("module", [pathogen_cards, scenario_cards])
def test_an_old_version_of_a_card_that_is_restricted_now_stays_closed(monkeypatch, module):
    open_then = {"qid": "Q1", "version": "a" * 64, "status": "draft", "card_version": "", "card": {},
                 "fdo": {"profile": {"accessRights": "open"}}}
    monkeypatch.setattr(module.actions, "document", lambda qid, version=None: copy.deepcopy(open_then))
    monkeypatch.setattr(module, "_catalog", lambda: [{"qid": "Q1", "access": "restricted"}])
    assert client.get(f"/{module.router.prefix.strip('/')}/Q1/document?version={'a' * 64}").status_code == 403


# --- F9: bad JSON on /validate ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("body", ['{"a": ' + "1" * 5000 + "}", "not json", b"\xff\xfe"])
def test_unusable_json_is_a_400_not_a_500(body):
    response = client.post("/validate/model-card", content=body, headers={"content-type": "application/json"})
    assert response.status_code == 400


def test_deeply_nested_json_is_never_a_500():
    body = "[" * 200_000 + "]" * 200_000
    response = client.post("/validate/model-card", content=body, headers={"content-type": "application/json"})
    assert response.status_code < 500


# --- F10: card size and records per request --------------------------------------------------------------------------

def test_a_card_too_large_to_be_read_back_is_refused_when_it_is_stored(monkeypatch):
    monkeypatch.setattr(store, "MAX_WRITE_BYTES", 100)
    with pytest.raises(edit.EditError, match="limit"):
        store.checked_card_bytes({"records": ["x" * 200]}, 1)
    assert store.checked_card_bytes({"a": 1}, 1)


def test_at_most_500_records_are_added_in_one_request():
    document = {"records": []}
    with pytest.raises(edit.EditError, match="500"):
        edit.add_records(document, [{} for _ in range(501)])
    assert document["records"] == []


# --- F4: the catalog lists are read once per half minute ----------------------------------------------------------------

def test_a_burst_of_list_requests_reads_the_catalog_once(monkeypatch):
    reads = []
    monkeypatch.setattr(ckan, "_group_packages", lambda group: reads.append(group) or iter([]))
    first = ckan.list_models()
    first.append("changed by the caller")
    assert ckan.list_models() == [] and len(reads) == 1      # a copy: the caller cannot spoil the cache


def test_the_cache_expires_and_failures_are_not_cached(monkeypatch):
    calls = []

    def failing_then_fine(group):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("CKAN down")
        return iter([])

    monkeypatch.setattr(ckan, "_group_packages", failing_then_fine)
    with pytest.raises(RuntimeError):
        ckan.list_models()
    assert ckan.list_models() == []
    clock = {"now": 1000.0}
    monkeypatch.setattr(ckan.time, "monotonic", lambda: clock["now"])
    ckan.clear_cache()
    ckan.list_models()
    clock["now"] += ckan.CACHE_SECONDS + 1
    ckan.list_models()
    assert len(calls) == 4
