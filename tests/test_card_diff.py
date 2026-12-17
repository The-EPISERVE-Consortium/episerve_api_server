"""What changed between two versions of a card."""

import pytest

from app.card_diff import compare, field_changes
from app.routers import pathogen_cards as router


def rec(n, **extra):
    return {"id": f"ev-{n:04}", "summary": {"mean": 5.0}, "review": "checked", **extra}


def card(*records, **extra):
    return {"card": {"status": "published", "card_version": "1.0"}, "records": list(records), **extra}


def test_equal_content():
    other = {**card(rec(1)), "card": {"status": "draft"}}
    assert compare(card(rec(1)), other) == {"fields": [], "records": []}


def test_added_and_removed():
    assert compare(card(rec(1)), card(rec(2)))["records"] == [
        {"id": "ev-0001", "change": "removed", "record": rec(1)},
        {"id": "ev-0002", "change": "added", "record": rec(2)},
    ]


def test_changed_value_names_the_field():
    assert compare(card(rec(1)), card(rec(1, summary={"mean": 6.0})))["records"] == [
        {"id": "ev-0001", "change": "changed", "about": {}, "fields": [{"field": "summary.mean", "old": 5.0, "new": 6.0}]},
    ]


def test_a_changed_record_says_which_estimate_it_is():
    about = {"parameter": "serial_interval", "unit": "days", "context": {"region": "Ohio"}}
    answer = compare(card(rec(1, **about)), card(rec(1, **about, summary={"mean": 6.0})))
    assert answer["records"][0]["about"] == about


@pytest.mark.parametrize("old, new, kind", [
    ({}, {"excluded_reason": "pooled"}, "excluded"),
    ({}, {"superseded_by": "ev-0002"}, "superseded"),
    ({"excluded_reason": "pooled"}, {}, "included"),
    ({"superseded_by": "ev-0002"}, {}, "included"),
])
def test_kinds(old, new, kind):
    assert compare(card(rec(1, **old)), card(rec(1, **new)))["records"][0]["change"] == kind


def test_order_of_records_does_not_matter():
    assert compare(card(rec(1), rec(2)), card(rec(2), rec(1)))["records"] == []


def test_card_fields():
    assert compare(card(notes="a"), card(notes="b"))["fields"] == [{"field": "notes", "old": "a", "new": "b"}]


def test_missing_is_not_null():
    assert field_changes({}, {"a": None}) == [{"field": "a", "new": None}]
    assert field_changes({"a": None}, {}) == [{"field": "a", "old": None}]


def test_new_object_is_listed_by_field():
    assert field_changes({}, {"context": {"country": "DE"}}) == [{"field": "context.country", "new": "DE"}]


def test_lists_are_compared_whole():
    assert field_changes({"l": [1, 2]}, {"l": [1, 3]}) == [{"field": "l", "old": [1, 2], "new": [1, 3]}]


def test_boolean_is_not_a_number():
    assert field_changes({"a": 1}, {"a": True}) == [{"field": "a", "old": 1, "new": True}]
    assert field_changes({"a": 1}, {"a": 1.0}) == []


# --- the endpoint ---

from tests import test_card_releases as R  # noqa: E402
from tests import test_pathogen_card_writes as P  # noqa: E402

lake = P.lake


@pytest.fixture
def qid(lake, monkeypatch):
    qid = P.create(lake)["qid"]
    R.post(qid, "review", json={"records": [r["id"] for r in lake.card(qid)["records"]]})
    stored = {}

    def publish():
        answer = R.post(qid, "publish")
        stored[answer["release"]["version"]] = lake.card(qid)

    publish()
    R.edit_and_check(qid, "second")
    publish()
    R.edit_and_check(qid, "third")
    publish()
    R.edit_and_check(qid, "unpublished")
    entry = {"qid": qid, "access": "open"}
    monkeypatch.setattr(router, "_catalog", lambda: [entry])

    def read(_qid, _version, release):
        document = lake.card(qid) if release == "working" else stored.get(release)
        if document is None:
            raise router.HTTPException(status_code=404, detail=f"the card has no published version {release}")
        return {"status": "draft" if release == "working" else "published"}, document, "a" * 64

    monkeypatch.setattr(router, "_read", read)
    return qid


def get(qid, query="", expect=200):
    response = P.client.get(f"/pathogen-cards/{qid}/diff{query}")
    assert response.status_code == expect, response.text
    return response.json()


def test_default_is_the_latest_against_the_one_before(qid):
    answer = get(qid)
    assert (answer["from"]["release"], answer["to"]["release"]) == ("1.1", "1.2")
    change = next(f for f in answer["records"][0]["fields"] if f["field"] == "notes")
    assert (change["old"], change["new"]) == ("second", "third")


def test_named_versions(qid):
    answer = get(qid, "?from=1.0&to=1.2")
    assert (answer["from"]["release"], answer["to"]["release"]) == ("1.0", "1.2")


def test_working_state_against_the_latest(qid):
    answer = get(qid, "?to=working")
    assert answer["from"]["release"] == "1.2" and answer["to"]["status"] == "draft"


def test_nothing_before_the_first_version(qid):
    assert "no published version before 1.0" in get(qid, "?to=1.0", expect=422)["detail"]


def test_the_defaults_skip_a_withdrawn_version(qid):
    R.post(qid, "withdraw", json={"version": "1.1", "reason": "wrong"})
    assert get(qid)["from"]["release"] == "1.0"


def test_unknown_version(qid):
    get(qid, "?from=1.0&to=9.9", expect=404)


def test_bad_version(qid):
    get(qid, "?from=latest", expect=422)


def test_unknown_card(qid):
    get("Q999", expect=404)


def test_restricted_card(qid, monkeypatch):
    monkeypatch.setattr(router, "_catalog", lambda: [{"qid": qid, "access": "restricted"}])
    get(qid, expect=403)
