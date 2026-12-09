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


# --- rate limit ------------------------------------------------------------------------------------------------------

def _limited_app(rate=1.0, burst=3, clock=None):
    small = FastAPI()
    small.add_middleware(http_guards.RateLimitMiddleware, rate=rate, burst=burst, clock=clock or (lambda: 0.0))

    @small.get("/datasets")
    def datasets():
        return []

    @small.get("/health")
    def health():
        return {}

    return TestClient(small)


def test_a_client_over_the_burst_gets_429_with_retry_after_until_the_bucket_refills():
    http_guards.reset_rate_limits()
    now = {"t": 100.0}
    api = _limited_app(clock=lambda: now["t"])
    assert [api.get("/datasets").status_code for _ in range(3)] == [200, 200, 200]
    refused = api.get("/datasets")
    assert refused.status_code == 429 and int(refused.headers["retry-after"]) >= 1
    now["t"] += 2.0                                   # two tokens back at 1 per second
    assert api.get("/datasets").status_code == 200


def test_clients_have_their_own_bucket_and_other_routes_are_not_limited():
    http_guards.reset_rate_limits()
    api = _limited_app()
    for _ in range(3):
        api.get("/datasets", headers={"x-forwarded-for": "1.1.1.1"})
    assert api.get("/datasets", headers={"x-forwarded-for": "1.1.1.1"}).status_code == 429
    assert api.get("/datasets", headers={"x-forwarded-for": "2.2.2.2"}).status_code == 200
    assert all(api.get("/health", headers={"x-forwarded-for": "1.1.1.1"}).status_code == 200 for _ in range(10))


def test_a_forged_forwarded_for_prefix_does_not_buy_a_new_bucket():
    http_guards.reset_rate_limits()
    api = _limited_app()
    for i in range(3):
        api.get("/datasets", headers={"x-forwarded-for": f"9.9.9.{i}, 203.0.113.9"})
    assert api.get("/datasets", headers={"x-forwarded-for": "7.7.7.7, 203.0.113.9"}).status_code == 429


# --- catalog Cache-Control, generic upstream errors, security.txt ------------------------------------------------------

def test_catalog_lists_can_be_cached_by_browsers_for_the_cache_time(monkeypatch):
    monkeypatch.setattr(ckan, "list_processed_datasets", lambda: [])
    monkeypatch.setattr(ckan, "list_models", lambda: [])
    monkeypatch.setattr(ckan, "list_model_runs", lambda: [])
    for path in ("/datasets", "/models", "/model-runs"):
        assert client.get(path).headers["cache-control"] == f"public, max-age={ckan.CACHE_SECONDS}"


def test_a_failing_upstream_is_reported_without_its_address(monkeypatch):
    def broken():
        raise RuntimeError("HTTPConnectionPool(host='ckan.ckan.svc.cluster.local', port=5000)")

    monkeypatch.setattr(ckan, "list_processed_datasets", broken)
    response = client.get("/datasets")
    assert response.status_code == 502 and response.json() == {"detail": "CKAN error"}


def test_security_txt_names_a_contact_and_an_expiry():
    response = client.get("/.well-known/security.txt")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/plain")
    assert "Contact: mailto:conrad@zib.de" in response.text and "Expires: " in response.text


# --- F11: stored SQL has a time limit ----------------------------------------------------------------------------------

def test_a_costly_stored_query_is_interrupted():
    import io
    import pyarrow as pa
    import pyarrow.parquet as pq
    from app.leaderboard import loaders
    buffer = io.BytesIO()
    pq.write_table(pa.table({"v": list(range(3000))}), buffer)
    original = loaders.REPLAY_TIMEOUT_SECONDS
    loaders.REPLAY_TIMEOUT_SECONDS = 0.3
    try:
        with pytest.raises(loaders.LoadError):
            loaders._replay_input(buffer.getvalue(), "SELECT count(*) AS n FROM df a, df b, df c, df d")
    finally:
        loaders.REPLAY_TIMEOUT_SECONDS = original


# --- cached finished answers, CSP ---------------------------------------------------------------------------------------

def test_the_finished_list_answer_is_built_once_per_cache_time_and_failures_are_not_kept(monkeypatch):
    from app import http_cache
    from app.schemas import ProcessedDataset
    calls = []

    def build():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("CKAN down")
        return []

    with pytest.raises(RuntimeError):
        http_cache.cached_json("t", build, list[ProcessedDataset], 30)
    assert http_cache.cached_json("t", build, list[ProcessedDataset], 30).body == b"[]"
    http_cache.cached_json("t", build, list[ProcessedDataset], 30)
    assert len(calls) == 2


def test_a_cached_models_answer_keeps_the_shape_of_the_response_model(monkeypatch):
    monkeypatch.setattr(ckan, "list_models", lambda: [])
    first, second = client.get("/models"), client.get("/models")
    assert first.json() == second.json() == [] and first.headers["content-type"] == "application/json"


def test_responses_carry_the_csp_directives_that_do_not_touch_scripts_or_styles():
    csp = client.get("/health").headers["content-security-policy"]
    assert "base-uri 'self'" in csp and "object-src 'none'" in csp and "form-action 'self'" in csp
    assert "script-src" not in csp and "default-src" not in csp


# --- the lineage events are built once per object and cache time -------------------------------------------------------

def _lineage_spy(monkeypatch, kind="run", boom=False):
    from app.routers import lineage as lineage_router
    calls = []

    def upstream(object, fetch, latest=None, version=None):
        calls.append((object, version))
        if boom:
            raise RuntimeError("DOIP at doip.default.svc.cluster.local is down")
        return {"kind": kind, "events": [{"eventType": "COMPLETE"}], "unresolved": [], "truncated": []}

    monkeypatch.setattr(lineage_router.lineage, "upstream", upstream)
    return calls


def test_the_lineage_of_an_object_is_built_once_for_json_and_ndjson(monkeypatch):
    calls = _lineage_spy(monkeypatch)
    first = client.get("/lineage/events?object=Q1792420591934")
    again = client.get("/lineage/events?object=q1792420591934")        # the same object, written differently
    lines = client.get("/lineage/events?object=Q1792420591934&format=ndjson")
    assert first.status_code == again.status_code == lines.status_code == 200
    assert first.json() == again.json() and lines.text.strip() == '{"eventType": "COMPLETE"}'
    assert first.headers["cache-control"] == f"public, max-age={ckan.CACHE_SECONDS}"
    assert len(calls) == 1
    client.get("/lineage/events?object=Q1792420591935")                  # another object, or version: its own entry
    client.get(f"/lineage/events?object=Q1792420591934&version={'a' * 64}")
    assert len(calls) == 3


def test_a_failing_or_unknown_lineage_is_not_kept(monkeypatch):
    calls = _lineage_spy(monkeypatch, boom=True)
    for _ in range(2):
        response = client.get("/lineage/events?object=Q1792420591934")
        assert response.status_code == 502 and response.json() == {"detail": "DOIP error"}
    assert len(calls) == 2
    calls = _lineage_spy(monkeypatch, kind=None)
    for _ in range(2):
        assert client.get("/lineage/events?object=Q1792420591936").status_code == 404
    assert len(calls) == 2


def test_the_value_cache_keeps_at_most_max_entries(monkeypatch):
    from app import http_cache
    for i in range(5):
        http_cache.cached_call(("k", i), lambda i=i: i, 30, max_entries=3)
    assert len(http_cache._values) == 3 and ("k", 0) not in http_cache._values and ("k", 4) in http_cache._values
