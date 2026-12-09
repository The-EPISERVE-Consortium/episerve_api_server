"""Writing scenario cards through the API (lakeFS and Prefect replaced by fakes)."""

import copy
import hashlib
import json
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.pathogen_cards import store as pathogen_store
from app.scenario_cards import actions, store
from tests.conftest import ADMIN
from tests.fakes import bearer, install_users, make_user

client = TestClient(app)

EDITOR = make_user(2, rights=("scenario-cards",), email="e@example.org")
READER = make_user(3, rights=("pathogen-cards",), email="r@example.org")
PATHOGEN_QID = "Q8256210769484"
PINNED = "7eeeb7e4c729e658485c8bf42a2168e1f7ef49135a6f3ed719cefa54aae8bc6b"
PATHOGEN_CARD = json.dumps({
    "card": {"card_version": "0.3.0", "status": "published"},
    "subtypes": [{"id": "delta", "name": "Delta"}],
    "records": [{"id": "ev-0126", "parameter": "reproduction_number", "subtype": "delta"},
                {"id": "ev-0122", "parameter": "latent_period", "subtype": "delta"}],
}).encode()


def example(name):
    return json.loads(resources.files("episerve_specs.specs.scenario_card").joinpath(
        f"examples/{name}.json").read_text(encoding="utf-8"))


DELTA = example("covid-delta-homogeneous-1m")
DELTA["pathogen"]["card"]["sha256"] = hashlib.sha256(PATHOGEN_CARD).hexdigest()
BERLIN = example("berlin-omicron-2022-08")
BERLIN["scenario"].pop("document")      # the example names a PDF; a new card has none yet
QID = "Q2455992909918"


class FakeLake:
    """A branch with commits; each commit is a full copy of the files."""

    def __init__(self):
        self.commits = {"0" * 64: {}}
        self.order = ["0" * 64]
        self.messages = {}

    @property
    def head(self):
        return self.order[-1]

    def read_raw(self, qid, commit):
        files = self.commits[commit]
        fdo_path, card_path = store.paths(qid)
        return files.get(fdo_path), files.get(card_path)

    def write(self, qid, card, fdo, message, metadata, indent=2, *, document=None, remove_document=False):
        fdo_path, card_path = store.paths(qid)
        files = {**self.commits[self.head], card_path: store.dump_card(card, indent), fdo_path: store.dump_fdo(fdo)}
        if document is not None:
            files[store.document_path(qid)] = document
        if remove_document:
            files.pop(store.document_path(qid), None)
        commit = hashlib.sha256(f"{len(self.order)}{message}".encode()).hexdigest()
        self.commits[commit], self.messages[commit] = files, (message, metadata)
        self.order.append(commit)
        return commit

    def pdf(self, qid=QID):
        return self.commits[self.head].get(store.document_path(qid))

    def card(self, qid=QID):
        return json.loads(self.read_raw(qid, self.head)[1])

    def fdo(self, qid=QID):
        return json.loads(self.read_raw(qid, self.head)[0])


@pytest.fixture
def lake(monkeypatch):
    fake = FakeLake()
    from app.clients import ckan
    monkeypatch.setattr(ckan, "list_scenario_cards", lambda: [])         # no test reads the live catalog
    monkeypatch.setattr(store, "head", lambda: fake.head)
    monkeypatch.setattr(store, "read_raw", fake.read_raw)
    monkeypatch.setattr(store, "write", fake.write)
    monkeypatch.setattr(store, "history", lambda qid, limit=200: [
        {"version": c, "at": 0, "message": fake.messages[c][0], "user": fake.messages[c][1]["episerve_user"],
         "operation": fake.messages[c][1]["operation"]} for c in reversed(fake.order[1:])])
    pathogen = {(PATHOGEN_QID, PINNED): PATHOGEN_CARD}
    monkeypatch.setattr(pathogen_store, "read_raw",
                        lambda qid, commit: (b"{}", pathogen.get((qid, commit))) if (qid, commit) in pathogen
                        else (None, None))
    syncs = []
    monkeypatch.setattr(actions, "_start_sync", lambda: syncs.append(1) or "started")
    install_users(monkeypatch, ADMIN, EDITOR, READER)
    fake.syncs, fake.pathogen = syncs, pathogen
    return fake


def create(card=DELTA, user=EDITOR, expect=201, **extra):
    body = {"display_name": "Scenario card: Delta", "description": "About it.", "card": card, **extra}
    response = client.post("/scenario-cards", json=body, headers=bearer(user))
    assert response.status_code == expect, response.text
    return response.json()


def test_writes_need_the_right(lake):
    body = {"display_name": "T", "card": DELTA}
    assert client.post("/scenario-cards", json=body).status_code == 401
    assert client.post("/scenario-cards", json=body, headers=bearer(READER)).status_code == 403
    assert client.post("/scenario-cards", json=body, headers=bearer(ADMIN)).status_code == 201
    assert lake.syncs == [1]


def test_create_makes_a_draft_with_its_record(lake):
    card = copy.deepcopy(DELTA)
    card["card"] = {"card_version": "9.9.9", "status": "published"}     # set by the server
    answer = create(card)
    assert answer["qid"] == QID and answer["status"] == "draft" and answer["card_version"] == "0.1.0"
    assert answer["valid"] and answer["issues"] == [] and answer["sync"] == "started"
    fdo = lake.fdo()
    assert fdo["profile"]["name"] == "scenario-card-covid-delta-homogeneous-1m"
    assert fdo["profile"]["license"] == "cc-zero" and fdo["profile"]["additionalType"] == "scenario-card"
    assert fdo["provenance"]["prov:wasDerivedFrom"] == {"@id": PATHOGEN_QID, "schema:name": "pathogen-card.json",
                                                        "schema:version": PINNED}
    assert lake.card()["card"] == {"card_version": "0.1.0", "status": "draft"}
    message, meta = lake.messages[lake.head]
    assert message == f"{QID}: create ({EDITOR.name})" and meta["operation"] == "create"


def test_the_record_is_valid_against_the_fdo_spec(lake):
    from episerve_specs import validate
    create()
    assert validate(lake.fdo(), spec="fdo").valid


def test_a_scenario_without_a_pathogen_card_has_no_source(lake):
    answer = create(BERLIN)
    assert answer["valid"] and "prov:wasDerivedFrom" not in lake.fdo(answer["qid"])["provenance"]


def test_create_twice_is_a_conflict(lake):
    create()
    create(expect=409)


def test_dry_run_writes_nothing(lake):
    response = client.post("/scenario-cards?dry_run=true", json={"display_name": "T", "card": DELTA},
                           headers=bearer(EDITOR))
    assert response.status_code == 201 and response.json()["card"]["card"]["status"] == "draft"
    assert lake.order == ["0" * 64] and lake.syncs == []


@pytest.mark.parametrize("change,path", [
    (lambda c: c["pathogen"]["card"].update(sha256="0" * 64), "pathogen/card/sha256"),
    (lambda c: c["pathogen"]["card"].update(commit="1" * 64), "pathogen/card"),
    (lambda c: c["pathogen"]["parameters"]["latent_period"].update(record="ev-0126"),
     "pathogen/parameters/latent_period/record"),
    (lambda c: c["population"].pop("count"), None),
])
def test_an_invalid_card_is_refused_and_nothing_written(lake, change, path):
    card = copy.deepcopy(DELTA)
    change(card)
    answer = create(card, expect=422)
    errors = [i for i in answer["detail"]["issues"] if i["severity"] == "error"]
    assert errors and (path is None or errors[0]["path"] == path)
    assert lake.order == ["0" * 64]


def test_a_card_without_a_scenario_id_is_refused(lake):
    card = copy.deepcopy(DELTA)
    del card["scenario"]["id"]
    assert "scenario.id" in create(card, expect=422)["detail"]


def test_export_edit_and_put(lake):
    create()
    stored = client.get(f"/scenario-cards/{QID}/document").json()
    card = stored["card"]
    card["population"]["count"] = 2000000
    response = client.put(f"/scenario-cards/{QID}/document?base={stored['version']}", json=card,
                          headers=bearer(EDITOR))
    assert response.status_code == 200, response.text
    assert response.json()["card_version"] == "0.2.0" and lake.card()["population"]["count"] == 2000000
    # the same base again: the card changed since then
    again = client.put(f"/scenario-cards/{QID}/document?base={stored['version']}", json=card, headers=bearer(EDITOR))
    assert again.status_code == 409


def test_put_keeps_status_and_refuses_a_new_id(lake):
    create()
    stored = client.get(f"/scenario-cards/{QID}/document").json()
    card = copy.deepcopy(stored["card"])
    card["card"]["status"] = "published"
    client.put(f"/scenario-cards/{QID}/document?base={stored['version']}", json=card, headers=bearer(EDITOR))
    assert lake.card()["card"]["status"] == "draft"
    card["scenario"]["id"] = "another"
    response = client.put(f"/scenario-cards/{QID}/document?base={lake.head}", json=card, headers=bearer(EDITOR))
    assert response.status_code == 422 and "cannot change" in response.text


def test_put_follows_a_new_pin(lake):
    create()
    newer = "2" * 64
    lake.pathogen[(PATHOGEN_QID, newer)] = PATHOGEN_CARD
    card = copy.deepcopy(lake.card())
    card["pathogen"]["card"]["commit"] = newer
    client.put(f"/scenario-cards/{QID}/document?base={lake.head}", json=card, headers=bearer(EDITOR))
    assert lake.fdo()["provenance"]["prov:wasDerivedFrom"]["schema:version"] == newer


def test_update_the_catalog_entry(lake):
    create()
    response = client.patch(f"/scenario-cards/{QID}", json={"display_name": "New title", "license": "cc-by"},
                            headers=bearer(EDITOR))
    assert response.status_code == 200 and response.json()["card_version"] == "0.1.1"
    assert lake.fdo()["profile"]["display_name"] == "New title"
    assert client.patch(f"/scenario-cards/{QID}", json={"name": "x"}, headers=bearer(EDITOR)).status_code == 422


def test_publish_and_withdraw(lake):
    create()
    response = client.post(f"/scenario-cards/{QID}/publish", headers=bearer(EDITOR))
    assert response.status_code == 200 and response.json()["status_changed"] == "draft -> published"
    assert response.json()["card_version"] == "0.1.0"
    assert client.post(f"/scenario-cards/{QID}/publish", headers=bearer(EDITOR)).status_code == 422
    response = client.post(f"/scenario-cards/{QID}/withdraw", json={"reason": "wrong population"},
                           headers=bearer(EDITOR))
    assert response.json()["status"] == "draft"
    assert lake.messages[lake.head][0] == f"{QID}: withdraw: wrong population ({EDITOR.name})"


def test_publishing_with_a_draft_pathogen_card_is_a_warning(lake):
    draft = json.loads(PATHOGEN_CARD)
    draft["card"]["status"] = "draft"
    content = json.dumps(draft).encode()
    lake.pathogen[(PATHOGEN_QID, PINNED)] = content
    card = copy.deepcopy(DELTA)
    card["pathogen"]["card"]["sha256"] = hashlib.sha256(content).hexdigest()
    create(card)
    answer = client.post(f"/scenario-cards/{QID}/publish", headers=bearer(EDITOR)).json()
    assert answer["status"] == "published" and [i["severity"] for i in answer["issues"]] == ["warning"]


def test_a_card_changed_by_hand_meanwhile_is_a_conflict(lake, monkeypatch):
    create()
    real = lake.read_raw
    calls = []

    def changing(qid, commit):
        calls.append(1)
        fdo, card = real(qid, commit)
        return (fdo, card + b" ") if len(calls) > 1 else (fdo, card)

    monkeypatch.setattr(store, "read_raw", changing)
    assert client.post(f"/scenario-cards/{QID}/publish", headers=bearer(EDITOR)).status_code == 409


def test_unknown_card_and_history(lake):
    assert client.post("/scenario-cards/Q1/publish", headers=bearer(EDITOR)).status_code == 404
    assert client.get("/scenario-cards/Q1/document").status_code == 404
    create()
    client.post(f"/scenario-cards/{QID}/publish", headers=bearer(EDITOR))
    history = client.get(f"/scenario-cards/{QID}/history", headers=bearer(EDITOR)).json()
    assert [h["operation"] for h in history] == ["publish", "create"]
    assert client.get(f"/scenario-cards/{QID}/history").status_code == 401


PDF = b"%PDF-1.7\n% a scenario report\n%%EOF\n"


def put_pdf(data=PDF, user=EDITOR, expect=200, **params):
    response = client.put(f"/scenario-cards/{QID}/pdf", content=data, params=params,
                          headers={**bearer(user), "Content-Type": "application/pdf"})
    assert response.status_code == expect, response.text
    return response.json()


def test_a_pdf_is_stored_with_the_card_and_named_in_both_documents(lake):
    from episerve_specs import validate
    create()
    answer = put_pdf(title="Scenario report")
    assert answer["valid"] and answer["card_version"] == "0.2.0"
    assert lake.pdf() == PDF
    assert lake.card()["scenario"]["document"] == {"component": "scenario-description.pdf", "title": "Scenario report"}
    component = next(c for c in lake.fdo()["kernel"]["fdo:hasComponent"] if c["componentId"] == "scenario-description.pdf")
    assert component == {"@id": "components/scenario-description.pdf", "componentId": "scenario-description.pdf",
                         "mediaType": "application/pdf", "contentSize": len(PDF),
                         "sha256": hashlib.sha256(PDF).hexdigest()}
    assert validate(lake.fdo(), spec="fdo").valid
    assert lake.messages[lake.head][1]["operation"] == "document"


def test_replacing_the_pdf_keeps_one_component_and_the_title(lake):
    create()
    put_pdf(title="Report")
    put_pdf(PDF + b"more\n")
    components = [c for c in lake.fdo()["kernel"]["fdo:hasComponent"] if c["componentId"] == "scenario-description.pdf"]
    assert len(components) == 1 and components[0]["contentSize"] == len(PDF) + 5
    assert lake.card()["scenario"]["document"]["title"] == "Report"


def test_only_a_pdf_within_the_limit_is_stored(lake, monkeypatch):
    create()
    monkeypatch.setattr(actions, "MAX_PDF_BYTES", 100)
    assert "not a PDF" in client.put(f"/scenario-cards/{QID}/pdf", content=b"<html>", headers=bearer(EDITOR)).text
    assert "empty" in client.put(f"/scenario-cards/{QID}/pdf", content=b"", headers=bearer(EDITOR)).text
    assert "limit" in client.put(f"/scenario-cards/{QID}/pdf", content=b"%PDF-" + b"x" * 100, headers=bearer(EDITOR)).text
    assert lake.pdf() is None and "document" not in lake.card()["scenario"]


def test_a_body_over_the_limit_is_refused_before_it_is_read(lake):
    from app import http_guards
    create()
    big = b"%PDF-" + b"x" * http_guards.MAX_PDF_BYTES
    assert client.put(f"/scenario-cards/{QID}/pdf", content=big, headers=bearer(EDITOR)).status_code == 413
    assert client.post("/scenario-cards", content=b"x" * (http_guards.MAX_BODY_BYTES + 1),
                       headers=bearer(EDITOR)).status_code == 413


def test_the_pdf_needs_the_right_and_an_existing_card(lake):
    create()
    put_pdf(user=READER, expect=403)
    assert client.put(f"/scenario-cards/{QID}/pdf", content=PDF).status_code == 401
    assert client.put("/scenario-cards/Q1/pdf", content=PDF, headers=bearer(EDITOR)).status_code == 404


def test_a_dry_run_writes_nothing(lake):
    create()
    head = lake.head
    answer = put_pdf(dry_run="true")
    assert answer["dry_run"] and lake.head == head and lake.pdf() is None
    assert answer["card"]["scenario"]["document"] == {"component": "scenario-description.pdf"}


def test_removing_the_pdf(lake):
    create()
    client.delete(f"/scenario-cards/{QID}/pdf", headers=bearer(EDITOR)).status_code == 422
    put_pdf(title="Report")
    assert client.delete(f"/scenario-cards/{QID}/pdf", headers=bearer(EDITOR)).status_code == 200
    assert lake.pdf() is None and "document" not in lake.card()["scenario"]
    assert all(c["componentId"] != "scenario-description.pdf" for c in lake.fdo()["kernel"]["fdo:hasComponent"])


def test_removing_a_pdf_that_is_not_there_is_refused(lake):
    create()
    assert client.delete(f"/scenario-cards/{QID}/pdf", headers=bearer(EDITOR)).status_code == 422


def test_an_edited_card_must_keep_naming_the_pdf(lake):
    create()
    put_pdf()
    stored = client.get(f"/scenario-cards/{QID}/document", headers=bearer(EDITOR)).json()
    edited = copy.deepcopy(stored["card"])
    del edited["scenario"]["document"]
    response = client.put(f"/scenario-cards/{QID}/document", params={"base": stored["version"]}, json=edited,
                          headers=bearer(EDITOR))
    assert response.status_code == 422 and "scenario/document" in response.text
    edited = copy.deepcopy(stored["card"])
    edited["scenario"]["document"]["title"] = "New title"
    response = client.put(f"/scenario-cards/{QID}/document", params={"base": stored["version"]}, json=edited,
                          headers=bearer(EDITOR))
    assert response.status_code == 200, response.text
    assert lake.pdf() == PDF


def test_a_card_cannot_name_a_pdf_that_is_not_there(lake):
    card = copy.deepcopy(DELTA)
    card["scenario"]["document"] = {"component": "scenario-description.pdf"}
    response = client.post("/scenario-cards", json={"display_name": "T", "card": card}, headers=bearer(EDITOR))
    assert response.status_code == 422 and "scenario/document" in response.text
