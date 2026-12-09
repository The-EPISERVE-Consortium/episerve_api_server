"""Two names with the same QID: a new object must not take over another object's catalog entry."""

import pytest

from app import qid
from app.clients import ckan
from app.pathogen_cards.edit import Conflict


def test_a_free_qid_or_one_of_the_same_kind_is_accepted(monkeypatch):
    for found in (None, "publication"):
        monkeypatch.setattr(ckan, "entry_kind", lambda q, found=found: found)
        qid.check_free("Q1", "publication")


def test_a_qid_of_another_kind_is_refused(monkeypatch):
    monkeypatch.setattr(ckan, "entry_kind", lambda q: "raw-data")
    with pytest.raises(Conflict, match="Q1 is already the catalog entry of a raw-data.*another name"):
        qid.check_free("Q1", "pathogen-card")


def test_a_catalog_that_cannot_be_asked_does_not_block(monkeypatch):
    def down(q):
        raise OSError("CKAN is down")
    monkeypatch.setattr(ckan, "entry_kind", down)
    qid.check_free("Q1", "publication")


def test_the_kind_of_an_entry_comes_from_dataset_type(monkeypatch):
    def entry(**extras):
        return {"extras": [{"key": k, "value": v} for k, v in extras.items()]}
    asked = []
    monkeypatch.undo()
    monkeypatch.setattr(ckan, "_get", lambda action, params: asked.append(params["q"]) or {"results": [entry(dataset_type="model")]})
    assert ckan.entry_kind("q7") == "model" and asked == ["extras_qid:Q7"]
    monkeypatch.setattr(ckan, "_get", lambda action, params: {"results": []})
    assert ckan.entry_kind("Q7") is None
    monkeypatch.setattr(ckan, "_get", lambda action, params: {"results": [entry(qid="Q7")]})
    assert ckan.entry_kind("Q7") is None


@pytest.mark.parametrize("kind,call", [("publication", "publications"), ("pathogen-card", "pathogen-cards")])
def test_a_create_is_refused_with_409_when_the_qid_is_taken(monkeypatch, kind, call):
    from fastapi.testclient import TestClient
    from app.main import app
    from tests.fakes import bearer
    from tests.conftest import ADMIN
    monkeypatch.setattr(ckan, "entry_kind", lambda q: "raw-data")
    if kind == "publication":
        from app.publications import store
        monkeypatch.setattr(store, "head", lambda: "0" * 64)
        monkeypatch.setattr(store, "read_raw", lambda q, c: (None, None))
        from tests.test_publications import PUBLICATION
        body = {"publication": PUBLICATION}
    else:
        from app.pathogen_cards import store
        monkeypatch.setattr(store, "head", lambda: "0" * 64)
        monkeypatch.setattr(store, "read_raw", lambda q, c: (None, None))
        from tests.test_pathogen_card_writes import CONTENT, NAME
        body = {"name": NAME, "display_name": "T", "license": "cc-by", "card": CONTENT}
    response = TestClient(app).post(f"/{call}", json=body, headers=bearer(ADMIN))
    assert response.status_code == 409 and "already the catalog entry of a raw-data" in response.json()["detail"]
