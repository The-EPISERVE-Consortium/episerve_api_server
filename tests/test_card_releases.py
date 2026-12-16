"""Published versions of pathogen and scenario cards: one lifecycle for both."""

import hashlib
import json

import pytest

from app import card_releases as rel
from app.pathogen_cards import store as pathogen_store
from app.scenario_cards import store as scenario_store
from tests import test_pathogen_card_writes as P
from tests import test_scenario_card_writes as S
from tests.fakes import bearer

client = P.client


def release(version, withdrawn=False):
    entry = {"version": version, "commit": "b" * 64, "sha256": "d" * 64, "published_at": "x"}
    return {**entry, "withdrawn": {"at": "x", "reason": "r"}} if withdrawn else entry


@pytest.mark.parametrize("existing, bump, expected", [
    ([], "minor", "1.0"), ([], "major", "1.0"),
    (["1.0"], "minor", "1.1"), (["1.0"], "major", "2.0"),
    (["1.9", "1.10"], "minor", "1.11"), (["1.3", "2.1"], "minor", "2.2"),
])
def test_next_version(existing, bump, expected):
    assert rel.next_version([release(v) for v in existing], bump) == expected


def test_a_withdrawn_number_is_not_used_again():
    assert rel.next_version([release("1.0"), release("1.1", withdrawn=True)], "minor") == "1.2"


def test_latest_skips_withdrawn():
    assert rel.latest([release("1.0"), release("1.1", withdrawn=True)])["version"] == "1.0"
    assert rel.latest([release("1.0", withdrawn=True)]) is None


# --- the lifecycle, on a pathogen card ---

lake = P.lake


def post(qid, path, expect=200, **kwargs):
    response = client.post(f"/pathogen-cards/{qid}/{path}", headers=bearer(P.EDITOR), **kwargs)
    assert response.status_code == expect, response.text
    return response.json()


@pytest.fixture
def qid(lake):
    qid = P.create(lake)["qid"]
    post(qid, "review", json={"records": [r["id"] for r in lake.card(qid)["records"]]})
    return qid


def edit_and_check(qid, note):
    response = client.patch(f"/pathogen-cards/{qid}/records/ev-0001", json={"notes": note}, headers=bearer(P.EDITOR))
    assert response.status_code == 200, response.text
    post(qid, "review", json={"records": ["ev-0001"]})


def test_a_new_card_has_no_version(lake):
    answer = P.create(lake)
    assert answer["status"] == "draft" and answer["card_version"] == "" and answer["releases"] == []
    assert lake.card(answer["qid"])["card"] == {"status": "draft"}


def test_the_first_publication_is_1_0_and_names_the_commit_that_holds_it(lake, qid):
    answer = post(qid, "publish")
    entry = answer["release"]
    assert entry["version"] == "1.0" == answer["card_version"] and answer["status"] == "published"
    assert answer["version"] == entry["commit"] != lake.head      # the record of it is a later commit
    stored = lake.read_raw(qid, entry["commit"])[1]
    assert entry["sha256"] == hashlib.sha256(stored).hexdigest()
    assert json.loads(stored)["card"] == {"card_version": "1.0", "status": "published"}
    assert lake.fdo(qid)["profile"]["episerveReleases"] == [entry]


def test_publishing_again_without_a_change_does_nothing(lake, qid):
    post(qid, "publish")
    commits = len(lake.order)
    answer = post(qid, "publish")
    assert answer["release"]["version"] == "1.0" and len(lake.order) == commits


def test_an_edit_makes_the_working_state_a_draft_and_leaves_the_version_alone(lake, qid):
    first = post(qid, "publish")["release"]
    before = lake.read_raw(qid, first["commit"])
    response = client.patch(f"/pathogen-cards/{qid}/records/ev-0001", json={"notes": "new"}, headers=bearer(P.EDITOR))
    assert response.json()["status_changed"] == "published -> draft"
    assert lake.card(qid)["card"] == {"card_version": "1.0", "status": "draft"}
    assert lake.read_raw(qid, first["commit"]) == before
    assert lake.fdo(qid)["profile"]["episerveReleases"] == [first]


def test_a_new_title_is_not_a_new_state_of_the_card(lake, qid):
    post(qid, "publish")
    response = client.patch(f"/pathogen-cards/{qid}", json={"display_name": "Another title"}, headers=bearer(P.EDITOR))
    assert response.status_code == 200 and response.json()["status"] == "published"


@pytest.mark.parametrize("bump, expected", [("minor", "1.1"), ("major", "2.0")])
def test_the_publisher_chooses_minor_or_major(lake, qid, bump, expected):
    post(qid, "publish")
    edit_and_check(qid, "changed")
    assert post(qid, f"publish?bump={bump}")["release"]["version"] == expected


def test_unchecked_records_keep_a_card_from_being_published(lake):
    qid = P.create(lake)["qid"]
    assert "unchecked" in post(qid, "publish", expect=422)["detail"]


def test_dry_run_publishes_nothing(lake, qid):
    commits = len(lake.order)
    answer = post(qid, "publish?dry_run=true")
    assert answer["dry_run"] and answer["card_version"] == "1.0" and len(lake.order) == commits


def test_a_publication_that_stopped_after_the_first_commit_is_completed(lake, qid, monkeypatch):
    real = lake.write

    def fail_on_the_record(q, card, fdo, message, metadata, indent=1):
        if metadata["operation"] == "release":
            raise OSError("lakeFS went away")
        return real(q, card, fdo, message, metadata, indent)

    monkeypatch.setattr(pathogen_store, "write", fail_on_the_record)
    post(qid, "publish", expect=502)
    content_commit = lake.head
    assert "episerveReleases" not in lake.fdo(qid)["profile"]
    monkeypatch.setattr(pathogen_store, "write", real)
    entry = post(qid, "publish")["release"]
    assert entry["version"] == "1.0" and entry["commit"] == content_commit


def test_withdrawing_marks_one_version_and_touches_nothing_else(lake, qid):
    post(qid, "publish")
    edit_and_check(qid, "changed")
    second = post(qid, "publish")["release"]
    card_before = lake.read_raw(qid, lake.head)[1]
    answer = post(qid, "withdraw", json={"version": "1.0", "reason": "wrong table"})
    first, other = answer["releases"]
    assert first["withdrawn"]["reason"] == "wrong table" and other == second
    assert lake.read_raw(qid, lake.head)[1] == card_before


@pytest.mark.parametrize("body", [{"version": "9.9", "reason": "x"}, {"version": "1.0", "reason": "  "}])
def test_withdraw_needs_an_existing_version_and_a_reason(lake, qid, body):
    post(qid, "publish")
    response = client.post(f"/pathogen-cards/{qid}/withdraw", json=body, headers=bearer(P.EDITOR))
    assert response.status_code in (404, 422)


def test_a_withdrawal_is_permanent(lake, qid):
    post(qid, "publish")
    post(qid, "withdraw", json={"version": "1.0", "reason": "wrong"})
    post(qid, "withdraw", expect=422, json={"version": "1.0", "reason": "again"})
    assert "withdrawn" in post(qid, "publish", expect=422)["detail"]


def test_a_release_does_not_make_an_older_base_stale(lake, qid):
    base = lake.head
    fdo_path, _ = pathogen_store.paths(qid)
    fdo = lake.fdo(qid)
    fdo["profile"]["episerveReleases"] = [release("1.0", withdrawn=True)]
    lake.write(qid, lake.card(qid), fdo, f"{qid}: withdraw", {"episerve_user": "x", "operation": "withdraw", "records": ""})
    response = client.patch(f"/pathogen-cards/{qid}?base={base}", json={"display_name": "T2"}, headers=bearer(P.EDITOR))
    assert response.status_code == 200, response.text
    assert lake.fdo(qid)["profile"]["episerveReleases"] == [release("1.0", withdrawn=True)]
