"""GET /pathogen-cards*: the list comes from the catalog, the card itself from DOIP."""

import copy
import json
from importlib import resources

import pytest
import requests
from fastapi.testclient import TestClient

from app.clients import ckan, doip
from app.main import app
from app.routers import pathogen_cards as router

client = TestClient(app)

QID = "Q1796144224645"
COMMIT = "a" * 64
OTHER = "b" * 64
EXAMPLE = json.loads(resources.files("episerve_specs.specs.pathogen_card").joinpath(
    "examples/invented-pathogen.json").read_text(encoding="utf-8"))


def package(qid=QID, status="published", **extra):
    extras = {"qid": qid, "card_status": status, "card_version": "1.0",
              "card_releases": json.dumps([{"version": "1.0", "commit": COMMIT, "sha256": "d" * 64}]
                                          if status == "published" else []), "species": "Examplevirus", "ncbi_taxon": "1",
              "subtypes": "a,b", "parameters": "generation_time,incubation_period", "record_count": "3",
              "pathogen_card_valid": "true", "access": "open", "modified": "2026-12-01T00:00:00Z", **extra}
    return {"name": qid.lower(), "title": "Pathogen card: Example", "notes": "About it.", "license_id": "cc-zero",
            "extras": [{"key": k, "value": v} for k, v in extras.items()],
            "resources": [{"name": "fdo.json", "url": "https://ckan/fdo.json"},
                          {"name": "pathogen-card.json",
                           "url": f"https://doip.example/doip/retrieve/{qid}/pathogen-card.json?version={COMMIT}"}]}


@pytest.fixture
def catalog(monkeypatch):
    packages = [package(), package("Q2", status="draft", subtypes="", parameters="", pathogen_card_valid="false")]
    groups = []

    def read(group):
        groups.append(group)
        return iter(packages)

    monkeypatch.setattr(ckan, "_group_packages", read)
    return packages, groups


@pytest.fixture
def card(monkeypatch):
    document = copy.deepcopy(EXAMPLE)
    asked = []

    def fetch(qid, component, version=None):
        asked.append((qid, component, version))
        return None if version == OTHER else json.dumps(document).encode()

    monkeypatch.setattr(router.doip_client, "fetch_component", fetch)
    return document, asked


# ── list ──────────────────────────────────────────────────────────────────────

def test_the_list_holds_published_cards_by_default(catalog):
    body = client.get("/pathogen-cards").json()
    assert [c["qid"] for c in body] == [QID]
    assert catalog[1] == ["type-pathogen-card"]
    entry = body[0]
    assert entry["name"] == "Pathogen card: Example" and entry["status"] == "published"
    assert entry["species"] == "Examplevirus" and entry["ncbi_taxon"] == "1"
    assert entry["subtypes"] == ["a", "b"]
    assert entry["parameters"] == ["generation_time", "incubation_period"]
    assert entry["record_count"] == 3 and entry["license"] == "cc-zero" and entry["card_valid"] is True
    assert entry["version"] == COMMIT
    assert entry["card_url"].endswith(f"pathogen-card.json?version={COMMIT}")
    assert entry["doip_url"].endswith(f"/doip/retrieve/{QID}")


@pytest.mark.parametrize("status,qids", [("draft", ["Q2"]), ("all", [QID, "Q2"])])
def test_the_list_can_include_drafts(catalog, status, qids):
    body = client.get("/pathogen-cards", params={"status": status}).json()
    assert [c["qid"] for c in body] == qids


def test_empty_catalog_fields(catalog):
    entry = client.get("/pathogen-cards", params={"status": "draft"}).json()[0]
    assert entry["subtypes"] == [] and entry["parameters"] == [] and entry["card_valid"] is False


def test_unknown_status_is_refused(catalog):
    assert client.get("/pathogen-cards", params={"status": "reviewed"}).status_code == 422


def test_catalog_failure_is_502(monkeypatch):
    def down(group):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(ckan, "_group_packages", down)
    for path in ("/pathogen-cards", f"/pathogen-cards/{QID}", f"/pathogen-cards/{QID}/evidence"):
        assert client.get(path).status_code == 502


# ── one card ──────────────────────────────────────────────────────────────────

def test_a_card_with_its_document_at_the_catalog_version(catalog, card):
    body = client.get(f"/pathogen-cards/{QID.lower()}").json()
    assert body["qid"] == QID and body["version"] == COMMIT
    assert body["status"] == "published" and body["card"] == card[0]
    assert body["valid"] is True and body["issues"] == []
    assert card[1] == [(QID, "pathogen-card.json", COMMIT)]


def test_status_and_summary_come_from_the_version_read(catalog, card):
    card[0]["card"]["status"] = "draft"
    del card[0]["records"][0]["source"]
    body = client.get(f"/pathogen-cards/{QID}", params={"version": "c" * 64}).json()
    assert body["status"] == "draft" and body["version"] == "c" * 64
    assert body["valid"] is False and body["issues"][0]["severity"] == "error"
    assert card[1][0][2] == "c" * 64


@pytest.mark.parametrize("suffix", ["", "/evidence", "/model-parameters", "/model-parameters/seir"])
def test_unknown_card_or_version_is_404(catalog, card, suffix):
    assert client.get(f"/pathogen-cards/Q999{suffix}").status_code == 404
    assert client.get(f"/pathogen-cards/{QID}{suffix}", params={"version": OTHER}).status_code == 404
    assert client.get(f"/pathogen-cards/{QID}{suffix}", params={"version": "main"}).status_code == 422


def test_a_restricted_card_is_not_served(catalog, card):
    catalog[0][0]["extras"].append({"key": "access", "value": "restricted"})
    for suffix in ("", "/evidence", "/model-parameters", "/model-parameters/seir"):
        assert client.get(f"/pathogen-cards/{QID}{suffix}").status_code == 403
    assert card[1] == []


@pytest.mark.parametrize("content", [b"not json", b"[1]", b"\xff"])
def test_an_unreadable_card_is_502(catalog, monkeypatch, content):
    monkeypatch.setattr(router.doip_client, "fetch_component", lambda *a, **k: content)
    for suffix in ("", "/evidence", "/model-parameters", "/model-parameters/seir"):
        assert client.get(f"/pathogen-cards/{QID}{suffix}").status_code == 502


def test_doip_failure_is_502(catalog, monkeypatch):
    def down(*a, **k):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(router.doip_client, "fetch_component", down)
    assert client.get(f"/pathogen-cards/{QID}").status_code == 502


# ── evidence ──────────────────────────────────────────────────────────────────

def ids(**params):
    response = client.get(f"/pathogen-cards/{QID}/evidence", params=params)
    assert response.status_code == 200, response.text
    return [r["id"] for r in response.json()["records"]]


def test_excluded_records_are_left_out_by_default(catalog, card):
    body = client.get(f"/pathogen-cards/{QID}/evidence").json()
    assert body["qid"] == QID and body["status"] == "published" and body["card_version"] == "1.0"
    assert body["version"] == COMMIT
    assert body["records"] == card[0]["records"][:2]
    assert ids(include_excluded=True) == ["ev-0001", "ev-0002", "ev-0003"]


def test_evidence_filters(catalog, card):
    assert ids(parameter="reproduction_number") == ["ev-0002"]
    assert ids(subtype="a") == ["ev-0001"]
    assert ids(subtype="none") == ["ev-0002"]
    assert ids(subtype="a", parameter="reproduction_number") == []


def test_group_filters(catalog, card):
    records = card[0]["records"]
    records[0].setdefault("context", {}).update(age_min=60, age_max=79, sex="female")
    records[1].setdefault("context", {}).update(age_min=80, age_max=None, population="icu")
    assert ids(age=60) == ids(age=79) == ["ev-0001"]
    assert ids(age=79.5) == ["ev-0001"]  # 79 years and a half: still in 60-79
    assert ids(age=59.9) == [] and ids(age=80) == ["ev-0002"]
    assert ids(age=95) == ["ev-0002"]
    assert ids(sex="female") == ["ev-0001"]
    assert ids(population="icu") == ["ev-0002"]
    assert ids(age=95, population="icu", sex="male") == []
    for bad in ({"age": -1}, {"sex": "f"}, {"population": "ward"}):
        assert client.get(f"/pathogen-cards/{QID}/evidence", params=bad).status_code == 422


def test_records_without_an_age_group_do_not_match_an_age(catalog, card):
    for record in card[0]["records"]:
        record.get("context", {}).pop("age_min", None)
        record.get("context", {}).pop("age_max", None)
    assert ids(age=30) == []


def test_an_unknown_parameter_is_refused(catalog, card):
    assert client.get(f"/pathogen-cards/{QID}/evidence", params={"parameter": "incubation"}).status_code == 422


def test_malformed_records_do_not_break_the_filters(catalog, card):
    card[0]["records"] = [1, {"id": "x", "parameter": ["p"]}, {"id": "y", "context": {"age_min": "60"}}]
    assert ids() == ["x", "y"]
    assert ids(age=60) == []
    card[0]["records"] = {"a": 1}
    card[0]["card"] = []
    assert ids() == []


# ── DOIP client ───────────────────────────────────────────────────────────────

class Response:
    def __init__(self, status, content=b"{}"):
        self.status_code, self.content = status, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


@pytest.mark.parametrize("status,expected", [(200, b"{}"), (404, None)])
def test_fetch_component(monkeypatch, status, expected):
    seen = {}

    def get(url, params=None, timeout=None):
        seen.update(url=url, params=params)
        return Response(status)

    monkeypatch.setattr(doip.requests, "get", get)
    assert doip.fetch_component(QID, "pathogen-card.json", version=COMMIT) == expected
    assert seen["url"].endswith(f"/doip/retrieve/{QID}/pathogen-card.json") and seen["params"] == {"version": COMMIT}


def test_fetch_component_server_error(monkeypatch):
    monkeypatch.setattr(doip.requests, "get", lambda *a, **k: Response(500))
    with pytest.raises(requests.HTTPError):
        doip.fetch_component(QID, "pathogen-card.json")


def test_superseded_records_are_left_out_by_default(catalog, card):
    card[0]["records"][1]["superseded_by"] = "ev-0001"
    assert ids() == ["ev-0001"]
    assert ids(include_excluded=True) == ["ev-0001", "ev-0002", "ev-0003"]


def test_category_filter_and_the_categories(catalog, card):
    assert ids(category="transmission") == ["ev-0002"]
    assert ids(category="infection_course") == ["ev-0001"]
    assert ids(category="severity") == []
    assert client.get(f"/pathogen-cards/{QID}/evidence", params={"category": "delays"}).status_code == 422
    categories = client.get(f"/pathogen-cards/{QID}/evidence").json()["categories"]
    assert [c["id"] for c in categories] == ["transmission", "infection_course", "clinical_course", "severity"]
    assert "incubation_period" in categories[1]["parameters"] and categories[3]["grepi_class"] == "Severity"
    assert client.get(f"/pathogen-cards/{QID}").json()["categories"] == categories


# ── model parameters ──────────────────────────────────────────────────────────

def test_model_parameter_overview_lists_formalisms_and_readiness(catalog, card):
    body = client.get(f"/pathogen-cards/{QID.lower()}/model-parameters").json()
    assert body["qid"] == QID and body["version"] == COMMIT and body["status"] == "published"
    assert [f["formalism"] for f in body["formalisms"]] == ["sir", "seir"]
    sir = body["formalisms"][0]
    assert sir["url"] == f"/pathogen-cards/{QID}/model-parameters/sir" and sir["rules"]
    assert [i["symbol"] for i in sir["inputs"]] == ["R0", "D_I"]
    assert [r["name"] for r in sir["rates"]] == ["beta", "gamma"]
    none = next(s for s in sir["subtypes"] if s["subtype"] == "none")
    assert none["ready"] == ["reproduction_number"] and none["missing"] == ["infectious_period"]


def test_model_parameters_of_a_formalism(catalog, card):
    body = client.get(f"/pathogen-cards/{QID}/model-parameters/seir", params={"subtype": "none"}).json()
    assert body["formalism"] == "seir" and body["version"] == COMMIT
    [result] = body["subtypes"]
    r0 = result["parameters"][0]
    assert (r0["parameter"], r0["status"], r0["suggestion"], r0["value"]) == (
        "reproduction_number", "ready_from_evidence", "ev-0002", 1.8)
    assert r0["candidates"][0]["record"]["id"] == "ev-0002"
    assert result["derived"] == {"beta": None, "sigma": None, "gamma": None}
    assert result["unused"] == []                   # ev-0003 is excluded
    every = client.get(f"/pathogen-cards/{QID}/model-parameters/seir").json()
    assert [s["subtype"] for s in every["subtypes"]] == ["a", "none"]


def test_model_parameters_read_the_card_at_a_version(catalog, card):
    body = client.get(f"/pathogen-cards/{QID}/model-parameters/sir", params={"version": "c" * 64}).json()
    assert body["version"] == "c" * 64 and card[1] == [(QID, "pathogen-card.json", "c" * 64)]


def test_unknown_formalism_is_404_and_names_the_known_ones(catalog, card):
    response = client.get(f"/pathogen-cards/{QID}/model-parameters/xyz")
    assert response.status_code == 404
    assert response.json()["detail"] == "unknown formalism 'xyz'; known: sir, seir"
    assert card[1] == []


def test_unknown_subtype_is_422_and_names_the_known_ones(catalog, card):
    response = client.get(f"/pathogen-cards/{QID}/model-parameters/seir", params={"subtype": "delta"})
    assert response.status_code == 422
    assert response.json()["detail"] == "unknown subtype 'delta'; the card has: a, none"


# ── published versions ────────────────────────────────────────────────────────

def with_releases(catalog, releases):
    extras = catalog[0][0]["extras"]
    next(e for e in extras if e["key"] == "card_releases")["value"] = json.dumps(releases)


def test_a_version_is_read_at_its_commit(catalog, card):
    with_releases(catalog, [{"version": "1.0", "commit": "c" * 64, "sha256": "d" * 64},
                            {"version": "1.1", "commit": COMMIT, "sha256": "e" * 64}])
    body = client.get(f"/pathogen-cards/{QID}", params={"release": "1.0"}).json()
    assert body["version"] == "c" * 64 and body["card_version"] == "1.0" and body["status"] == "published"
    assert [r["version"] for r in body["releases"]] == ["1.0", "1.1"]


def test_a_withdrawn_version_stays_readable_and_says_so(catalog, card):
    with_releases(catalog, [{"version": "1.0", "commit": "c" * 64, "sha256": "d" * 64,
                             "withdrawn": {"at": "x", "reason": "wrong table"}}])
    body = client.get(f"/pathogen-cards/{QID}", params={"release": "1.0"}).json()
    assert body["status"] == "withdrawn" and body["releases"][0]["withdrawn"]["reason"] == "wrong table"


def test_the_working_state_is_read_at_the_head(catalog, card, monkeypatch):
    monkeypatch.setattr(router.store, "head", lambda: "9" * 64)
    body = client.get(f"/pathogen-cards/{QID}", params={"release": "working"}).json()
    assert body["version"] == "9" * 64 and body["status"] == "draft" and body["card_version"] == ""


def test_an_unknown_version_is_not_found(catalog, card, monkeypatch):
    monkeypatch.setattr(router.store, "head", lambda: "9" * 64)
    monkeypatch.setattr(router.store, "read_raw", lambda qid, commit: (b"{}", b"{}"))
    assert client.get(f"/pathogen-cards/{QID}", params={"release": "7.7"}).status_code == 404


def test_a_version_and_a_commit_together_are_refused(catalog, card):
    assert client.get(f"/pathogen-cards/{QID}", params={"release": "1.0", "version": COMMIT}).status_code == 422
