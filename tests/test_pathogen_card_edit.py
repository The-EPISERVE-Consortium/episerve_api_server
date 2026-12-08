"""The rules of changing a pathogen card (app.pathogen_cards.edit; pure functions, no I/O)."""

import copy
import json
from importlib import resources

import pytest
from episerve_specs import pathogen_card_qid, validate

from app.pathogen_cards import edit

EXAMPLE = json.loads(resources.files("episerve_specs.specs.pathogen_card").joinpath(
    "examples/invented-pathogen.json").read_text(encoding="utf-8"))
AT = "2026-12-02T10:00:00Z"


def published():
    """The example card, published, every record checked; its first record id is ev-0001."""
    card = copy.deepcopy(EXAMPLE)
    card["card"] = {"card_version": "1.2.3", "status": "published"}
    for i, record in enumerate(card["records"], start=1):
        record["id"] = f"ev-{i:04d}"
        record["review"] = "checked"
        record.pop("excluded_reason", None)
    return card


def fdo():
    return {"kernel": {"modified": "2026-01-01T00:00:00Z"}, "profile": {"display_name": "X", "license": "cc-by"}}


def a_record(**extra):
    return {**{k: v for k, v in published()["records"][0].items() if k not in ("id", "review")}, **extra}


# --- ids ---

def test_next_id_follows_the_highest_and_keeps_the_width():
    card = {"records": [{"id": "ev-0007"}, {"id": "ev-0002"}, {"id": "other"}]}
    assert edit.next_id(card) == "ev-0008"
    assert edit.next_id({"records": []}) == "ev-0001"
    assert edit.next_id({"records": [{"id": "ev-12345"}]}) == "ev-12346"


def test_added_records_are_numbered_and_unchecked_and_ids_in_the_request_are_ignored():
    card = published()
    n = len(card["records"])
    change = edit.add_records(card, [a_record(id="ev-0001", review="checked"), a_record()])
    assert change.records == [f"ev-{n + 1:04d}", f"ev-{n + 2:04d}"] and change.added
    assert [r["review"] for r in card["records"][-2:]] == ["unchecked", "unchecked"]
    assert card["records"][-2]["id"] == f"ev-{n + 1:04d}"


def test_excluded_records_keep_their_ids_taken():
    card = published()
    card["records"][-1]["excluded_reason"] = "ambiguous"
    last = card["records"][-1]["id"]
    assert edit.add_records(card, a_record()).records == [f"ev-{int(last[3:]) + 1:04d}"]


def test_add_refuses_nothing_and_non_objects():
    with pytest.raises(edit.EditError):
        edit.add_records(published(), [])
    with pytest.raises(edit.EditError):
        edit.add_records(published(), ["text"])


# --- update, exclude, include ---

def test_update_merges_and_sets_unchecked():
    card = published()
    change = edit.update_record(card, "ev-0001", {"notes": "Table 2.", "context": {"country": "Kenya"}})
    record = card["records"][0]
    assert change.records == ["ev-0001"]
    assert record["notes"] == "Table 2." and record["context"]["country"] == "Kenya" and record["review"] == "unchecked"
    assert record["parameter"] == EXAMPLE["records"][0]["parameter"]       # untouched fields stay


def test_update_with_null_removes_a_field():
    card = published()
    card["records"][0]["notes"] = "old"
    edit.update_record(card, "ev-0001", {"notes": None})
    assert "notes" not in card["records"][0]


def test_update_that_changes_nothing_keeps_the_review():
    card = published()
    value = card["records"][0]["parameter"]
    assert edit.update_record(card, "ev-0001", {"parameter": value}).records == []
    assert card["records"][0]["review"] == "checked"


@pytest.mark.parametrize("patch", [{"id": "ev-9"}, {"review": "checked"}, {}, []])
def test_update_refuses_server_fields_and_empty_patches(patch):
    with pytest.raises(edit.EditError):
        edit.update_record(published(), "ev-0001", patch)


def test_unknown_record_is_not_found():
    with pytest.raises(edit.NotFound):
        edit.update_record(published(), "ev-9999", {"notes": "x"})


def test_exclude_and_include():
    card = published()
    assert edit.exclude(card, "ev-0001", " ambiguous ").records == ["ev-0001"]
    assert card["records"][0]["excluded_reason"] == "ambiguous" and card["records"][0]["review"] == "checked"
    assert edit.exclude(card, "ev-0001", "ambiguous").records == []
    with pytest.raises(edit.EditError):
        edit.exclude(card, "ev-0001", " ")
    assert edit.include(card, "ev-0001").records == ["ev-0001"]
    assert "excluded_reason" not in card["records"][0] and card["records"][0]["review"] == "unchecked"
    assert edit.include(card, "ev-0001").records == []


# --- review, publish, withdraw ---

def test_review_marks_only_what_changes():
    card = published()
    card["records"][0]["review"] = "unchecked"
    change = edit.review(card, ["ev-0001", "ev-0002"])
    assert change.records == ["ev-0001"] and change.review_only
    assert card["records"][0]["review"] == "checked"
    with pytest.raises(edit.NotFound):
        edit.review(card, ["ev-9999"])
    with pytest.raises(edit.EditError):
        edit.review(card, [])


def test_publish_is_refused_while_a_record_is_unchecked():
    card = published()
    card["card"]["status"] = "draft"
    card["records"][1]["review"] = "unchecked"
    with pytest.raises(edit.EditError, match="ev-0002"):
        edit.publish(card)
    card["records"][1]["excluded_reason"] = "not usable"       # excluded records do not count
    change = edit.publish(card)
    assert change.status == "published"
    assert edit.finish(card, fdo(), change, AT) == "draft -> published"
    assert card["card"]["card_version"] == "1.2.4"


def test_withdraw_needs_a_reason():
    card = published()
    with pytest.raises(edit.EditError):
        edit.withdraw(card, "")
    change = edit.withdraw(card, "error in ev-0002")
    assert edit.finish(card, fdo(), change, AT) == "published -> draft" and change.note == "error in ev-0002"


# --- header and subtypes ---

def test_header_fields_go_to_card_and_profile():
    card, meta = published(), fdo()
    change = edit.update_header(card, meta, {"notes": "New.", "display_name": "Pathogen card: X", "license": "cc-zero"})
    assert change.records == ["card"]
    assert card["notes"] == "New." and meta["profile"]["display_name"] == "Pathogen card: X"
    assert meta["profile"]["license"] == "cc-zero"


@pytest.mark.parametrize("fields", [{"records": []}, {"status": "published"}, {"card": {}}, {}])
def test_header_refuses_other_fields(fields):
    with pytest.raises(edit.EditError):
        edit.update_header(published(), fdo(), fields)


def test_subtypes():
    card = published()
    used = card["records"][0].get("subtype")
    edit.add_subtype(card, "new", "New variant")
    assert {"id": "new", "name": "New variant"} in card["subtypes"]
    with pytest.raises(edit.EditError):
        edit.add_subtype(card, "new", "again")
    assert edit.rename_subtype(card, "new", "Newer").records == ["subtypes"]
    assert edit.rename_subtype(card, "new", "Newer").records == []
    with pytest.raises(edit.NotFound):
        edit.rename_subtype(card, "none", "x")
    edit.remove_subtype(card, "new")
    assert "new" not in [s["id"] for s in card["subtypes"]]
    if used:
        with pytest.raises(edit.EditError, match="ev-0001"):
            edit.remove_subtype(card, used)


# --- bookkeeping ---

def test_finish_sets_draft_bumps_and_stamps():
    card, meta = published(), fdo()
    change = edit.add_records(card, a_record())
    assert edit.finish(card, meta, change, AT) == "published -> draft"
    assert card["card"] == {"card_version": "1.3.0", "status": "draft"}
    assert meta["kernel"]["modified"] == AT


def test_finish_patch_bump_for_a_change_and_none_for_a_review():
    card, meta = published(), fdo()
    edit.finish(card, meta, edit.update_record(card, "ev-0001", {"notes": "x"}), AT)
    assert card["card"]["card_version"] == "1.2.4"
    edit.finish(card, meta, edit.review(card, ["ev-0001"]), AT)
    assert card["card"]["card_version"] == "1.2.4"
    assert card["card"]["status"] == "draft"          # stays draft until published again


def test_finish_does_nothing_without_a_change():
    card, meta = published(), fdo()
    assert edit.finish(card, meta, edit.Change("update", []), AT) is None
    assert card["card"]["card_version"] == "1.2.3" and meta["kernel"]["modified"] != AT


# --- whole document ---

def test_replace_compares_record_by_record():
    stored = published()
    new = copy.deepcopy(stored)
    new["card"] = {"card_version": "9.9.9", "status": "published"}     # ignored
    new["records"][0]["notes"] = "edited"                               # changed -> unchecked
    new["records"][1]["review"] = "unchecked"                           # review marks of the upload are ignored
    new["records"].append(a_record())                                   # new -> next id
    new["notes"] = "Card notes."
    result, change = edit.replace(stored, new)
    n = len(stored["records"])
    assert change.added and set(change.records) == {"ev-0001", f"ev-{n + 1:04d}", "card"}
    assert result["card"] == stored["card"]
    assert result["records"][0]["review"] == "unchecked"
    assert result["records"][1]["review"] == "checked"
    assert result["records"][-1]["id"] == f"ev-{n + 1:04d}" and result["records"][-1]["review"] == "unchecked"


def test_replace_numbers_several_new_records_after_the_stored_ones():
    stored = published()
    new = copy.deepcopy(stored)
    new["records"] += [a_record(), a_record(id="ev-0001x")]
    result, change = edit.replace(stored, new)
    n = len(stored["records"])
    assert [r["id"] for r in result["records"][-2:]] == [f"ev-{n + 1:04d}", f"ev-{n + 2:04d}"]


def test_replace_refuses_missing_and_duplicate_records():
    stored = published()
    new = copy.deepcopy(stored)
    new["records"] = new["records"][1:]
    with pytest.raises(edit.EditError, match="ev-0001"):
        edit.replace(stored, new)
    new = copy.deepcopy(stored)
    new["records"].append(copy.deepcopy(new["records"][0]))
    with pytest.raises(edit.EditError, match="Duplicate"):
        edit.replace(stored, new)


def test_replace_without_changes_changes_nothing():
    stored = published()
    result, change = edit.replace(stored, copy.deepcopy(stored))
    assert change.records == [] and result == stored


# --- a new card ---

def test_new_card_is_a_valid_draft_with_a_valid_fdo():
    content = {k: v for k, v in EXAMPLE.items() if k not in ("card", "conformsTo")}
    qid, card, meta, change = edit.new_card("pathogen-card-examplevirus", "Pathogen card: Examplevirus",
                                            "About it.", "cc-by", content, AT)
    assert qid == pathogen_card_qid("pathogen-card-examplevirus")
    assert card["card"] == {"card_version": "0.1.0", "status": "draft"}
    assert all(r["review"] == "unchecked" for r in card["records"])
    assert [r["id"] for r in card["records"]][:2] == ["ev-0001", "ev-0002"]
    assert meta["@id"] == meta["kernel"]["@id"] == meta["kernel"]["primaryIdentifier"] == meta["profile"]["@id"] == qid
    assert meta["kernel"]["modified"] == AT
    assert validate(card, spec="pathogen-card").valid, validate(card, spec="pathogen-card").to_dict()
    assert validate(meta, spec="fdo").valid, validate(meta, spec="fdo").to_dict()
    assert meta["kernel"]["fdo:hasComponent"] == [{
        "@id": "components/pathogen-card.json", "componentId": "pathogen-card.json", "mediaType": "application/json",
        "conformsTo": "https://api.episerve.zib.de/schemas/pathogen-card/v1.json"}]


def test_an_older_record_names_the_card_spec_and_nothing_else_changes():
    older = {"kernel": {"fdo:hasComponent": [
        {"@id": "components/pathogen-card.json", "componentId": "pathogen-card.json", "mediaType": "application/json"},
        {"@id": "components/other.json", "componentId": "other.json"}]}}
    edit.name_card_spec(older)
    card, other = older["kernel"]["fdo:hasComponent"]
    assert card["conformsTo"] == edit.CONFORMS_TO and "conformsTo" not in other
    edit.name_card_spec({})                                        # a malformed record is left alone


@pytest.mark.parametrize("name", ["influenza", "pathogen-card-Influenza", "pathogen-card-a b", ""])
def test_new_card_needs_a_proper_name(name):
    with pytest.raises(edit.EditError):
        edit.new_card(name, "T", "", "cc-by", {"records": [a_record()]})


def test_new_card_needs_records():
    with pytest.raises(edit.EditError):
        edit.new_card("pathogen-card-x", "T", "", "cc-by", {"records": []})


def test_merge_patch():
    assert edit.merge_patch({"a": 1, "b": {"c": 2, "d": 3}}, {"b": {"c": None, "e": 4}, "f": [1]}) == \
        {"a": 1, "b": {"d": 3, "e": 4}, "f": [1]}


def test_bump():
    assert edit.bump("0.1.0", minor=True) == "0.2.0"
    assert edit.bump("0.1.9", minor=False) == "0.1.10"
    assert edit.bump(None, minor=False) == "0.1.0"


# --- superseded records ---

def test_supersede_and_include():
    card = published()
    change = edit.supersede(card, "ev-0002", " ev-0001 ")
    assert change.records == ["ev-0002"] and "ev-0001" in change.note
    record = card["records"][1]
    assert record["superseded_by"] == "ev-0001" and record["review"] == "checked"
    assert edit.supersede(card, "ev-0002", "ev-0001").records == []
    with pytest.raises(edit.NotFound):
        edit.supersede(card, "ev-0002", "ev-9999")
    with pytest.raises(edit.EditError):
        edit.supersede(card, "ev-0002", " ")
    assert edit.include(card, "ev-0002").records == ["ev-0002"]
    assert "superseded_by" not in record and record["review"] == "unchecked"


def test_a_record_is_either_excluded_or_superseded():
    card = published()
    edit.exclude(card, "ev-0002", "ambiguous")
    edit.supersede(card, "ev-0002", "ev-0001")
    assert "excluded_reason" not in card["records"][1]
    edit.exclude(card, "ev-0002", "ambiguous")
    assert "superseded_by" not in card["records"][1]


def test_superseded_records_do_not_keep_a_card_from_being_published():
    card = published()
    card["card"]["status"] = "draft"
    card["records"][1].update(review="unchecked", superseded_by="ev-0001")
    assert edit.unchecked(card) == []
    assert edit.publish(card).status == "published"
