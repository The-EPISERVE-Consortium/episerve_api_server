"""A scenario is published only on a published version of its pathogen card."""

import copy
import hashlib
import json

import pytest

from app.pathogen_cards import store as pathogen_store
from tests import test_scenario_card_writes as S
from tests.fakes import bearer

client = S.client
lake = S.lake
SHA = hashlib.sha256(S.PATHOGEN_CARD).hexdigest()


def pathogen_releases(lake, monkeypatch, releases):
    fdo = json.dumps({"profile": {"episerveReleases": releases}}).encode()
    monkeypatch.setattr(pathogen_store, "head", lambda: "f" * 64)
    monkeypatch.setattr(pathogen_store, "read_raw", lambda qid, commit: (fdo, S.PATHOGEN_CARD))


def release(**changes):
    return {"version": "1.1", "commit": S.PINNED, "sha256": SHA, "published_at": "x", **changes}


def pinned(version):
    card = copy.deepcopy(S.DELTA)
    if version:
        card["pathogen"]["card"]["version"] = version
    return card


def publish(expect=200):
    response = client.post(f"/scenario-cards/{S.QID}/publish", headers=bearer(S.EDITOR))
    assert response.status_code == expect, response.text
    return response.json()


def test_published_with_a_pin_of_a_published_version(lake, monkeypatch):
    pathogen_releases(lake, monkeypatch, [release()])
    S.create(pinned("1.1"))
    answer = publish()
    assert answer["release"]["version"] == "1.0" and answer["version"] == answer["release"]["commit"]


@pytest.mark.parametrize("version, releases, words", [
    (None, [release()], "does not name a version"),
    ("1.1", [], "no published version 1.1"),
    ("1.1", [release(commit="e" * 64)], "is at commit"),
    ("1.1", [release(sha256="e" * 64)], "is at commit"),
    ("1.1", [release(withdrawn={"at": "x", "reason": "wrong table"})], "withdrawn: wrong table"),
])
def test_refused_otherwise(lake, monkeypatch, version, releases, words):
    pathogen_releases(lake, monkeypatch, releases)
    S.create(pinned(version))
    head = lake.head
    assert words in publish(expect=422)["detail"]
    assert lake.head == head


def test_a_scenario_without_a_pathogen_card_needs_no_pin(lake):
    created = S.create(S.BERLIN)
    response = client.post(f"/scenario-cards/{created['qid']}/publish", headers=bearer(S.EDITOR))
    assert response.status_code == 200, response.text


def test_an_identical_upload_makes_no_commit(lake):
    S.create()
    head = lake.head
    response = client.put(f"/scenario-cards/{S.QID}/document?base={head}", json=lake.card(), headers=bearer(S.EDITOR))
    assert response.status_code == 200 and lake.head == head


def test_an_edit_of_a_published_scenario_makes_it_a_draft(lake, monkeypatch):
    pathogen_releases(lake, monkeypatch, [release()])
    S.create(pinned("1.1"))
    publish()
    card = lake.card()
    card["population"]["count"] = 2_000_000
    response = client.put(f"/scenario-cards/{S.QID}/document?base={lake.head}", json=card, headers=bearer(S.EDITOR))
    assert response.json()["status_changed"] == "published -> draft"
    assert lake.card()["card"] == {"card_version": "1.0", "status": "draft"}
    assert publish()["release"]["version"] == "1.1"


def test_a_new_pdf_is_new_content(lake, monkeypatch):
    pathogen_releases(lake, monkeypatch, [release()])
    S.create(pinned("1.1"))
    publish()
    response = client.put(f"/scenario-cards/{S.QID}/pdf", content=b"%PDF-1.4 x",
                          headers={**bearer(S.EDITOR), "Content-Type": "application/pdf"})
    assert response.json()["status"] == "draft"
