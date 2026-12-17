"""Publications: reading (catalog and DOIP), writing (lakeFS, Prefect and Crossref replaced by fakes)."""

import copy
import hashlib
import json
from importlib import resources

import pytest
from episerve_specs import validate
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
              "modified": "2026-12-09T00:00:00Z", "lakefs_commit": COMMIT}
    return {"name": qid.lower(), "title": title, "notes": "", "license_id": "cc-zero",
            "extras": [{"key": k, "value": v} for k, v in extras.items()],
            "resources": [{"name": "fdo.json", "url": f"https://ckan.example/dataset/{qid.lower()}/download/fdo.json"}]}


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
    assert len(body) == 12 and {"id", "label", "synonyms", "broader"} <= set(body[0])


def test_one_publication_with_its_record(catalog, monkeypatch):
    from episerve_specs import apply_publication_record
    fdo = apply_publication_record({"profile": {"name": "publication-10-0000-invented-1"}}, EXAMPLE)
    seen = []
    monkeypatch.setattr(router.store, "read_raw", lambda qid, version: seen.append((qid, version)) or json.dumps(fdo).encode())
    monkeypatch.setattr(router.store, "head", lambda: "f" * 64)
    body = client.get("/publications/Q1").json()
    assert body["record"]["keywords"] == EXAMPLE["keywords"] and body["issues"] == []
    assert seen == [("Q1", COMMIT)]                      # the commit the catalog links to
    assert body["record"]["publication"]["title"] == PUBLICATION["title"]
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
        return self.commits[commit].get(store.path(qid))

    def write(self, qid, fdo, message, metadata):
        files = {**self.commits[self.head], store.path(qid): store.dump_fdo(fdo)}
        commit = hashlib.sha256(f"{len(self.order)}{message}".encode()).hexdigest()
        self.commits[commit], self.messages[commit] = files, (message, metadata)
        self.order.append(commit)
        return commit

    def delete(self, qid, message, metadata):
        files = {k: v for k, v in self.commits[self.head].items() if k != store.path(qid)}
        commit = hashlib.sha256(f"{len(self.order)}{message}".encode()).hexdigest()
        self.commits[commit], self.messages[commit] = files, (message, metadata)
        self.order.append(commit)
        return commit

    def fdo(self, qid=QID):
        return json.loads(self.read_raw(qid, self.head))

    def record(self, qid=QID):
        from episerve_specs import publication_record
        return publication_record(self.fdo(qid))


@pytest.fixture
def lake(monkeypatch):
    fake = FakeLake()
    monkeypatch.setattr(store, "head", lambda: fake.head)
    monkeypatch.setattr(store, "read_raw", fake.read_raw)
    monkeypatch.setattr(store, "write", fake.write)
    monkeypatch.setattr(store, "delete", fake.delete)
    monkeypatch.setattr(ckan, "citing_entries", lambda qid: [])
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


def test_a_publication_is_one_file_with_its_content_in_the_profile(lake):
    create(PUBLICATION, ["influenza"])
    fdo = lake.fdo()
    assert list(lake.commits[lake.head]) == [store.path(QID)]            # no component
    assert fdo["kernel"]["fdo:hasComponent"] == [] and fdo["profile"]["@type"] == "ScholarlyArticle"
    assert fdo["profile"]["headline"] == PUBLICATION["title"] and fdo["profile"]["keywords"] == ["influenza"]
    assert fdo["profile"]["identifier"]["value"] == PUBLICATION["doi"] and fdo["profile"]["version"] == "0.1.0"
    assert fdo["profile"]["display_name"] == PUBLICATION["title"]
    assert validate(fdo, spec="fdo").valid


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


# ── deleting ──────────────────────────────────────────────────────────────────

def test_delete_removes_both_files_and_starts_the_sync(lake):
    create()
    lake.syncs.clear()
    response = client.delete(f"/publications/{QID}", headers=bearer(EDITOR))
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["operation"] == "delete" and answer["sync"] == "started" and not answer["dry_run"]
    assert lake.read_raw(QID, lake.head) is None and lake.syncs == [1]
    message, meta = lake.messages[lake.head]
    assert message.startswith(f"{QID}: delete ({EDITOR.name})") and meta["operation"] == "delete"
    assert lake.read_raw(QID, lake.order[-2]) is not None             # the old version stays in the history
    assert client.delete(f"/publications/{QID}", headers=bearer(EDITOR)).status_code == 404


def test_delete_needs_the_right(lake):
    create()
    assert client.delete(f"/publications/{QID}").status_code == 401
    assert client.delete(f"/publications/{QID}", headers=bearer(READER)).status_code == 403
    assert lake.read_raw(QID, lake.head) is not None


def test_delete_dry_run_writes_nothing(lake):
    create()
    head = lake.head
    response = client.delete(f"/publications/{QID}?dry_run=true", headers=bearer(EDITOR))
    assert response.status_code == 200 and response.json()["dry_run"] and lake.head == head


def test_delete_is_refused_while_entries_cite_the_publication(lake, monkeypatch):
    create()
    monkeypatch.setattr(ckan, "citing_entries", lambda qid: [{"qid": "Q9", "title": "Pathogen card: Influenza A"}])
    refused = client.delete(f"/publications/{QID}", headers=bearer(EDITOR))
    assert refused.status_code == 409 and "Q9 (Pathogen card: Influenza A)" in refused.json()["detail"]
    assert "force" in refused.json()["detail"] and lake.read_raw(QID, lake.head) is not None
    assert client.delete(f"/publications/{QID}?dry_run=true", headers=bearer(EDITOR)).status_code == 409
    forced = client.delete(f"/publications/{QID}?force=true", headers=bearer(EDITOR))
    assert forced.status_code == 200 and lake.read_raw(QID, lake.head) is None


def test_delete_does_not_go_ahead_when_the_catalog_cannot_be_asked(lake, monkeypatch):
    create()

    def down(qid):
        raise OSError("CKAN is down")
    monkeypatch.setattr(ckan, "citing_entries", down)
    refused = client.delete(f"/publications/{QID}", headers=bearer(EDITOR))
    assert refused.status_code == 422 and "force" in refused.json()["detail"]
    assert lake.read_raw(QID, lake.head) is not None
    assert client.delete(f"/publications/{QID}?force=true", headers=bearer(EDITOR)).status_code == 200


def test_the_citing_entries_come_from_the_cited_by_extra(monkeypatch):
    def entry(qid, title, **extras):
        return {"title": title, "extras": [{"key": "qid", "value": qid}] + [{"key": k, "value": v} for k, v in extras.items()]}
    answers = iter([[entry(QID, "Paper", cited_by="Q1, Q2")], [entry("Q1", "A card"), entry("Q2", "A dataset")]])
    asked = []
    monkeypatch.setattr(ckan, "_get", lambda action, params: asked.append(params["q"]) or {"results": next(answers)})
    assert ckan.citing_entries(QID.lower()) == [{"qid": "Q1", "title": "A card"}, {"qid": "Q2", "title": "A dataset"}]
    assert asked == [f"extras_qid:{QID}", "extras_qid:(Q1 OR Q2)"]
    monkeypatch.setattr(ckan, "_get", lambda action, params: {"results": [entry(QID, "Paper")]})
    assert ckan.citing_entries(QID) == []


# ── full text ─────────────────────────────────────────────────────────────────

@pytest.fixture
def queued(lake, monkeypatch):
    from app.publications.fulltext import job
    calls = []
    monkeypatch.setattr(job, "enqueue", lambda qid, doi_, title, user: calls.append((qid, doi_, title, user.id)))
    return calls


def test_an_add_queues_the_full_text(queued):
    create()
    assert queued == [(QID, PUBLICATION["doi"], PUBLICATION["title"], EDITOR.id)]


def test_an_import_queues_the_full_text(queued, monkeypatch):
    block = {k: v for k, v in PUBLICATION.items() if k != "id"}
    monkeypatch.setattr(doi, "lookup", lambda doi_, get=None: dict(block))
    response = client.post("/publications/import-doi", json={"doi": PUBLICATION["doi"]}, headers=bearer(EDITOR))
    assert response.status_code == 201, response.text
    assert queued == [(QID, PUBLICATION["doi"], PUBLICATION["title"], EDITOR.id)]


def test_no_full_text_for_a_dry_run(queued):
    client.post("/publications?dry_run=true", json={"publication": PUBLICATION}, headers=bearer(EDITOR))
    assert queued == []


def test_no_full_text_for_a_refused_add(queued):
    create(keywords=["astrology"], expect=422)
    assert queued == []
    create()
    create(expect=409)
    assert len(queued) == 1


def test_no_full_text_without_a_doi(queued):
    create({"title": "Flu in Berlin: a model", "authors": [{"name": "Müller, Eva"}], "year": 2019}, [])
    assert queued == []
