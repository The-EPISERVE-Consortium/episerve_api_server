"""Publications: reading (catalog and DOIP), writing (lakeFS, Prefect and Crossref replaced by fakes)."""

import copy
import hashlib
import json
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from app.clients import ckan
from app.main import app
from app.publications import actions, doi, store
from app.routers import publications as router
from tests.conftest import ADMIN
from tests.fakes import bearer, install_users, make_user

client = TestClient(app)

EDITOR = make_user(2, rights=("publications",), email="e@example.org")
READER = make_user(3, rights=("scenario-cards",), email="r@example.org")
EXAMPLE = json.loads(resources.files("episerve_specs.specs.publication").joinpath(
    "examples/seir-on-influenza.json").read_text(encoding="utf-8"))
PUBLICATION = EXAMPLE["publication"]
QID = "Q8468264104633"
COMMIT = "a" * 64


# ── reading ───────────────────────────────────────────────────────────────────

def package(qid, keywords, year="2024", title="A study", authors="Example, Alex; Sample, Sam"):
    extras = {"qid": qid, "keywords": keywords, "year": year, "authors": authors, "doi": "10.0000/x",
              "record_version": "0.1.0", "publication_valid": "true", "access": "open",
              "modified": "2026-12-09T00:00:00Z"}
    return {"name": qid.lower(), "title": title, "notes": "", "license_id": "cc-zero",
            "extras": [{"key": k, "value": v} for k, v in extras.items()],
            "resources": [{"name": "publication.json",
                           "url": f"https://doip.example/doip/retrieve/{qid}/publication.json?version={COMMIT}"}]}


@pytest.fixture
def catalog(monkeypatch):
    packages = [package("Q1", "influenza,nowcasting", title="Nowcasting flu"),
                package("Q2", "sars-cov-2,vaccination", year="2021", title="Vaccines", authors="Other, Olga"),
                package("Q3", "", year="2020", title="Untagged")]
    monkeypatch.setattr(ckan, "_group_packages", lambda group: iter(packages))
    return packages


def qids(response):
    assert response.status_code == 200, response.text
    return [p["qid"] for p in response.json()]


def test_the_list(catalog):
    body = client.get("/publications").json()
    assert [p["qid"] for p in body] == ["Q1", "Q2", "Q3"]
    assert body[0]["keywords"] == ["influenza", "nowcasting"] and body[0]["year"] == 2024
    assert body[0]["authors"] == ["Example, Alex", "Sample, Sam"] and body[0]["version"] == COMMIT


def test_filter_by_keyword_year_and_text(catalog):
    assert qids(client.get("/publications", params={"keyword": "vaccination"})) == ["Q2"]
    assert qids(client.get("/publications", params={"year": 2020})) == ["Q3"]
    assert qids(client.get("/publications", params={"q": "olga"})) == ["Q2"]
    assert qids(client.get("/publications", params={"keyword": ["influenza", "nowcasting"]})) == ["Q1"]
    assert qids(client.get("/publications", params={"keyword": ["influenza", "vaccination"]})) == []


def test_a_broader_keyword_finds_the_narrower_ones(catalog):
    assert qids(client.get("/publications", params={"keyword": "forecasting"})) == ["Q1"]   # nowcasting is below it


def test_an_unknown_keyword_filter_is_refused(catalog):
    assert client.get("/publications", params={"keyword": "astrology"}).status_code == 422


def test_the_vocabulary_is_public():
    body = client.get("/publications/keywords").json()
    assert len(body) == 10 and {"id", "label", "synonyms", "broader"} <= set(body[0])


def test_one_publication_with_its_record(catalog, monkeypatch):
    monkeypatch.setattr(router.doip_client, "fetch_component",
                        lambda qid, component, version=None: json.dumps(EXAMPLE).encode())
    body = client.get("/publications/Q1").json()
    assert body["record"]["keywords"] == EXAMPLE["keywords"] and body["issues"] == []
    assert client.get("/publications/Q9").status_code == 404


# ── writing ───────────────────────────────────────────────────────────────────

class FakeLake:
    def __init__(self):
        self.commits = {"0" * 64: {}}
        self.order = ["0" * 64]
        self.messages = {}

    @property
    def head(self):
        return self.order[-1]

    def read_raw(self, qid, commit):
        fdo_path, record_path = store.paths(qid)
        files = self.commits[commit]
        return files.get(fdo_path), files.get(record_path)

    def write(self, qid, record, fdo, message, metadata, indent=2):
        fdo_path, record_path = store.paths(qid)
        files = {**self.commits[self.head], record_path: store.dump_card(record, indent), fdo_path: store.dump_fdo(fdo)}
        commit = hashlib.sha256(f"{len(self.order)}{message}".encode()).hexdigest()
        self.commits[commit], self.messages[commit] = files, (message, metadata)
        self.order.append(commit)
        return commit

    def record(self, qid=QID):
        return json.loads(self.read_raw(qid, self.head)[1])

    def fdo(self, qid=QID):
        return json.loads(self.read_raw(qid, self.head)[0])


@pytest.fixture
def lake(monkeypatch):
    fake = FakeLake()
    monkeypatch.setattr(store, "head", lambda: fake.head)
    monkeypatch.setattr(store, "read_raw", fake.read_raw)
    monkeypatch.setattr(store, "write", fake.write)
    monkeypatch.setattr(store, "history", lambda qid, limit=200: [
        {"version": c, "at": 0, "message": fake.messages[c][0], "user": fake.messages[c][1]["episerve_user"],
         "operation": fake.messages[c][1]["operation"]} for c in reversed(fake.order[1:])])
    syncs = []
    monkeypatch.setattr(actions, "_start_sync", lambda: syncs.append(1) or "started")
    install_users(monkeypatch, ADMIN, EDITOR, READER)
    fake.syncs = syncs
    return fake


def create(publication=PUBLICATION, keywords=("influenza",), user=EDITOR, expect=201, **extra):
    body = {"publication": publication, "keywords": list(keywords), **extra}
    response = client.post("/publications", json=body, headers=bearer(user))
    assert response.status_code == expect, response.text
    return response.json()


def test_writes_need_the_right(lake):
    body = {"publication": PUBLICATION}
    assert client.post("/publications", json=body).status_code == 401
    assert client.post("/publications", json=body, headers=bearer(READER)).status_code == 403
    assert client.post("/publications", json=body, headers=bearer(ADMIN)).status_code == 201
    assert lake.syncs == [1]


def test_create_stores_the_record_and_its_fdo(lake):
    publication = {k: v for k, v in PUBLICATION.items() if k != "id"}      # the id comes from the DOI
    answer = create(publication, ["influenza", "forecasting"])
    assert answer["qid"] == QID and answer["record_version"] == "0.1.0"
    assert answer["valid"] and answer["sync"] == "started"
    record = lake.record()
    assert record["publication"]["id"] == "10-0000-invented-1" and record["keywords"] == ["influenza", "forecasting"]
    assert "status" not in record and "card" not in record
    fdo = lake.fdo()
    assert fdo["profile"]["name"] == "publication-10-0000-invented-1" and fdo["profile"]["additionalType"] == "publication"
    assert fdo["profile"]["display_name"] == PUBLICATION["title"]
    assert fdo["profile"]["description"] == "Example, Alex; Sample, Sam (2024). Journal of Invented Epidemiology. doi:10.0000/invented.1"
    from episerve_specs import validate
    assert validate(fdo, spec="fdo").valid
    message, meta = lake.messages[lake.head]
    assert message == f"{QID}: create ({EDITOR.name})" and meta["operation"] == "create"


def test_a_publication_without_doi_gets_an_id_from_author_year_and_title(lake):
    answer = create({"title": "Flu in Berlin: a model", "authors": [{"name": "Müller, Eva"}], "year": 2019}, [])
    assert answer["valid"]
    assert lake.record(answer["qid"])["publication"]["id"] == "muller-2019-flu-in-berlin-a-model"


def test_a_doi_can_be_added_once(lake):
    create()
    create(expect=409)
    # the same DOI written as a link is the same publication
    create({**PUBLICATION, "doi": "https://doi.org/10.0000/invented.1"}, expect=409)


def test_an_unknown_keyword_is_refused_and_nothing_written(lake):
    answer = create(keywords=["influenza", "astrology"], expect=422)
    assert [i["path"] for i in answer["detail"]["issues"] if i["severity"] == "error"] == ["keywords/1"]
    assert lake.order == ["0" * 64]


def test_a_publication_missing_fields_is_refused(lake):
    create({"title": "No authors", "year": 2020, "id": "x"}, expect=422)
    assert lake.order == ["0" * 64]


def test_dry_run_writes_nothing(lake):
    response = client.post("/publications?dry_run=true", json={"publication": PUBLICATION}, headers=bearer(EDITOR))
    assert response.status_code == 201 and response.json()["record"]["version"] == "0.1.0"
    assert lake.order == ["0" * 64] and lake.syncs == []


def test_set_keywords(lake):
    create()
    response = client.put(f"/publications/{QID}/keywords", json={"keywords": ["vaccination", "surveillance"]},
                          headers=bearer(EDITOR))
    assert response.status_code == 200, response.text
    assert response.json()["record_version"] == "0.1.1"
    assert lake.record()["keywords"] == ["vaccination", "surveillance"]
    assert lake.messages[lake.head][1]["operation"] == "keywords"
    again = client.put(f"/publications/{QID}/keywords", json={"keywords": ["vaccination", "surveillance"]},
                       headers=bearer(EDITOR))
    assert again.status_code == 422                                 # nothing to change
    bad = client.put(f"/publications/{QID}/keywords", json={"keywords": ["nope"]}, headers=bearer(EDITOR))
    assert bad.status_code == 422 and lake.record()["keywords"] == ["vaccination", "surveillance"]


def test_replace_the_record_keeps_the_id(lake):
    create()
    base = lake.head
    edited = copy.deepcopy(EXAMPLE)
    edited["publication"]["title"] = "A better title"
    ok = client.put(f"/publications/{QID}/document", params={"base": base}, json=edited, headers=bearer(EDITOR))
    assert ok.status_code == 200, ok.text
    assert ok.json()["record_version"] == "0.2.0"
    assert lake.fdo()["profile"]["display_name"] == "A better title"
    edited["publication"]["id"] = "something-else"
    edited["publication"]["doi"] = None
    changed = client.put(f"/publications/{QID}/document", params={"base": lake.head}, json=edited, headers=bearer(EDITOR))
    assert changed.status_code == 422 and "cannot change" in changed.json()["detail"]


def test_a_change_since_base_is_a_conflict(lake):
    create()
    old = lake.head
    client.put(f"/publications/{QID}/keywords", json={"keywords": []}, headers=bearer(EDITOR))
    response = client.put(f"/publications/{QID}/keywords", json={"keywords": ["surveillance"]}, params={"base": old},
                          headers=bearer(EDITOR))
    assert response.status_code == 409


def test_the_stored_document_and_the_history(lake):
    create()
    stored = client.get(f"/publications/{QID}/document").json()
    assert stored["record"]["publication"]["title"] == PUBLICATION["title"] and stored["version"] == lake.head
    assert client.get(f"/publications/{QID}/history").status_code == 401
    history = client.get(f"/publications/{QID}/history", headers=bearer(EDITOR)).json()
    assert [h["operation"] for h in history] == ["create"]
    assert client.get("/publications/Q1/document").status_code == 404


# ── DOI import ────────────────────────────────────────────────────────────────

WORK = {"title": ["Invented <i>study</i> of flu"], "type": "journal-article", "container-title": ["Journal of Invented Epidemiology"],
        "issued": {"date-parts": [[2024, 3]]}, "abstract": "<jats:p>An abstract &amp; more.</jats:p>",
        "author": [{"given": "Alex", "family": "Example", "ORCID": "http://orcid.org/0000-0002-1825-0097"},
                   {"name": "The Consortium"}]}


class Answer:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def crossref(monkeypatch, answer):
    asked = []

    def get(url, **kwargs):
        asked.append(url)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(doi.httpx, "get", get)
    return asked


def test_import_doi(lake, monkeypatch):
    asked = crossref(monkeypatch, Answer(body={"message": WORK}))
    response = client.post("/publications/import-doi", json={"doi": "https://doi.org/10.1000/Flu.1", "keywords": ["influenza"]},
                           headers=bearer(EDITOR))
    assert response.status_code == 201, response.text
    assert asked == ["https://api.crossref.org/works/10.1000/Flu.1"]
    qid = response.json()["qid"]
    publication = lake.record(qid)["publication"]
    assert publication == {
        "id": "10-1000-flu-1", "title": "Invented study of flu", "type": "article", "doi": "10.1000/Flu.1",
        "url": "https://doi.org/10.1000/Flu.1", "year": 2024, "venue": "Journal of Invented Epidemiology",
        "abstract": "An abstract & more.",
        "authors": [{"name": "Example, Alex", "orcid": "0000-0002-1825-0097"}, {"name": "The Consortium"}]}
    assert lake.record(qid)["keywords"] == ["influenza"]


def test_import_doi_again_is_a_conflict(lake, monkeypatch):
    crossref(monkeypatch, Answer(body={"message": WORK}))
    for expect in (201, 409):
        assert client.post("/publications/import-doi", json={"doi": "10.1000/flu.1"}, headers=bearer(EDITOR)).status_code == expect


@pytest.mark.parametrize("answer,status", [
    (Answer(404), 422), (Answer(500), 502), (Answer(body={"message": {"title": ["x"]}}), 422),
    (doi.httpx.ConnectError("down"), 502)])
def test_import_failures(lake, monkeypatch, answer, status):
    crossref(monkeypatch, answer)
    response = client.post("/publications/import-doi", json={"doi": "10.1000/flu.1"}, headers=bearer(EDITOR))
    assert response.status_code == status, response.text
    assert lake.order == ["0" * 64]


def test_a_text_that_is_no_doi_is_refused_without_a_lookup(lake, monkeypatch):
    asked = crossref(monkeypatch, Answer(body={"message": WORK}))
    response = client.post("/publications/import-doi", json={"doi": "not a doi"}, headers=bearer(EDITOR))
    assert response.status_code == 422 and asked == []
