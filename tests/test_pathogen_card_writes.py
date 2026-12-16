"""Writing pathogen cards through the API (lakeFS and Prefect replaced by fakes)."""

import copy
import hashlib
import json
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.pathogen_cards import actions, store
from tests.conftest import ADMIN
from tests.fakes import bearer, install_users, make_user

client = TestClient(app)

EXAMPLE = json.loads(resources.files("episerve_specs.specs.pathogen_card").joinpath(
    "examples/invented-pathogen.json").read_text(encoding="utf-8"))
NAME = "pathogen-card-examplevirus"
CONTENT = {k: v for k, v in EXAMPLE.items() if k not in ("card", "conformsTo")}
EDITOR = make_user(2, rights=("pathogen-cards",), email="e@example.org")
READER = make_user(3, rights=("runs",), email="r@example.org")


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

    def write(self, qid, card, fdo, message, metadata, indent=1):
        fdo_path, card_path = store.paths(qid)
        files = {**self.commits[self.head], card_path: store.dump_card(card, indent), fdo_path: store.dump_fdo(fdo)}
        commit = hashlib.sha256(f"{len(self.order)}{message}".encode()).hexdigest()
        self.commits[commit], self.messages[commit] = files, (message, metadata)
        self.order.append(commit)
        return commit

    def card(self, qid, commit=None):
        return json.loads(self.read_raw(qid, commit or self.head)[1])

    def fdo(self, qid):
        return json.loads(self.read_raw(qid, self.head)[0])

    def history(self, qid, limit=200):
        out = []
        for commit in reversed(self.order[1:]):
            message, meta = self.messages[commit]
            if message.startswith(qid):
                out.append({"version": commit, "at": 0, "message": message, "user": meta["episerve_user"],
                            "operation": meta["operation"], "records": meta["records"].split(",")})
        return out


@pytest.fixture
def lake(monkeypatch):
    fake = FakeLake()
    from app.clients import ckan
    monkeypatch.setattr(ckan, "list_pathogen_cards", lambda: [])         # no test reads the live catalog
    monkeypatch.setattr(store, "head", lambda: fake.head)
    monkeypatch.setattr(store, "read_raw", fake.read_raw)
    monkeypatch.setattr(store, "write", fake.write)
    monkeypatch.setattr(store, "history", fake.history)
    syncs = []
    monkeypatch.setattr(actions, "_start_sync", lambda: syncs.append(1) or "started")
    install_users(monkeypatch, ADMIN, EDITOR, READER)
    fake.syncs = syncs
    return fake


def create(lake, user=EDITOR, **extra):
    body = {"name": NAME, "display_name": "Pathogen card: Examplevirus", "description": "About it.",
            "license": "cc-by", "card": CONTENT, **extra}
    response = client.post("/pathogen-cards", json=body, headers=bearer(user))
    assert response.status_code == 201, response.text
    return response.json()


def test_writes_need_the_right(lake):
    body = {"name": NAME, "display_name": "T", "license": "cc-by", "card": CONTENT}
    assert client.post("/pathogen-cards", json=body).status_code == 401
    assert client.post("/pathogen-cards", json=body, headers=bearer(READER)).status_code == 403
    assert client.post("/pathogen-cards", json=body, headers=bearer(EDITOR)).status_code == 201
    assert lake.syncs == [1]


def test_create_makes_a_numbered_unchecked_draft(lake):
    answer = create(lake)
    qid = answer["qid"]
    assert answer["status"] == "draft" and answer["card_version"] == "" and answer["valid"]
    assert answer["version"] == lake.head and answer["sync"] == "started" and answer["card"] is None
    card = lake.card(qid)
    assert all(r["review"] == "unchecked" for r in card["records"]) and card["records"][0]["id"] == "ev-0001"
    assert lake.fdo(qid)["profile"]["name"] == NAME
    message, meta = lake.messages[lake.head]
    assert message.startswith(f"{qid}: create ev-0001") and message.endswith(f"({EDITOR.name})")
    assert meta["episerve_user_id"] == "2" and meta["operation"] == "create"


def test_an_edit_lets_an_older_record_name_the_card_spec(lake):
    qid = create(lake)["qid"]
    fdo_path, _ = store.paths(qid)
    older = lake.fdo(qid)
    older["kernel"]["fdo:hasComponent"][0].pop("conformsTo")        # as records were written before
    lake.commits[lake.head][fdo_path] = store.dump_fdo(older)
    response = client.patch(f"/pathogen-cards/{qid}/records/ev-0001", json={"notes": "Table 2."},
                            headers=bearer(EDITOR))
    assert response.status_code == 200, response.text
    component = lake.fdo(qid)["kernel"]["fdo:hasComponent"][0]
    assert component["conformsTo"] == "https://api.episerve.zib.de/schemas/pathogen-card/v1.json"


def test_create_twice_is_a_conflict(lake):
    create(lake)
    body = {"name": NAME, "display_name": "T", "license": "cc-by", "card": CONTENT}
    assert client.post("/pathogen-cards", json=body, headers=bearer(EDITOR)).status_code == 409


def test_create_refuses_an_invalid_card_and_writes_nothing(lake):
    broken = copy.deepcopy(CONTENT)
    broken["records"][0]["parameter"] = "no_such_parameter"
    body = {"name": NAME, "display_name": "T", "license": "cc-by", "card": broken}
    response = client.post("/pathogen-cards", json=body, headers=bearer(EDITOR))
    assert response.status_code == 422
    assert any(i["severity"] == "error" for i in response.json()["detail"]["issues"])
    assert len(lake.order) == 1


def test_dry_run_writes_nothing_and_returns_the_card(lake):
    body = {"name": NAME, "display_name": "T", "license": "cc-by", "card": CONTENT}
    response = client.post("/pathogen-cards?dry_run=true", json=body, headers=bearer(EDITOR))
    assert response.status_code == 201 and response.json()["dry_run"] and response.json()["card"]["records"]
    assert len(lake.order) == 1 and lake.syncs == []


def publish_all(lake, qid):
    ids = [r["id"] for r in lake.card(qid)["records"]]
    assert client.post(f"/pathogen-cards/{qid}/review", json={"records": ids}, headers=bearer(EDITOR)).status_code == 200
    response = client.post(f"/pathogen-cards/{qid}/publish", headers=bearer(EDITOR))
    assert response.status_code == 200, response.text
    return response.json()


def test_review_then_publish(lake):
    qid = create(lake)["qid"]
    refused = client.post(f"/pathogen-cards/{qid}/publish", headers=bearer(EDITOR))
    assert refused.status_code == 422 and "unchecked" in refused.json()["detail"]
    answer = publish_all(lake, qid)
    assert answer["status"] == "published" and answer["status_changed"] == "draft -> published"
    assert answer["card_version"] == "1.0"
    assert lake.card(qid)["card"]["status"] == "published"


def test_adding_to_a_published_card_makes_it_a_draft(lake):
    qid = create(lake)["qid"]
    publish_all(lake, qid)
    record = {k: v for k, v in CONTENT["records"][0].items() if k not in ("id", "review")}
    response = client.post(f"/pathogen-cards/{qid}/records", json=record, headers=bearer(EDITOR))
    answer = response.json()
    n = len(CONTENT["records"])
    assert response.status_code == 200 and answer["changed"] == [f"ev-{n + 1:04d}"]
    assert answer["status_changed"] == "published -> draft" and answer["card_version"] == "1.0"


def test_update_exclude_include(lake):
    qid = create(lake)["qid"]
    publish_all(lake, qid)
    response = client.patch(f"/pathogen-cards/{qid}/records/ev-0001", json={"notes": "Table 2."},
                            headers=bearer(EDITOR))
    assert response.status_code == 200 and response.json()["changed"] == ["ev-0001"]
    record = lake.card(qid)["records"][0]
    assert record["notes"] == "Table 2." and record["review"] == "unchecked"
    response = client.post(f"/pathogen-cards/{qid}/records/ev-0001/exclude", json={"reason": "duplicate"},
                           headers=bearer(EDITOR))
    assert response.status_code == 200 and "duplicate" in lake.messages[lake.head][0]
    assert client.post(f"/pathogen-cards/{qid}/publish", headers=bearer(EDITOR)).status_code == 200
    assert client.post(f"/pathogen-cards/{qid}/records/ev-0001/include", headers=bearer(EDITOR)).json()["status"] \
        == "draft"
    assert client.patch(f"/pathogen-cards/{qid}/records/ev-9999", json={"notes": "x"},
                        headers=bearer(EDITOR)).status_code == 404
    assert client.patch(f"/pathogen-cards/{qid}/records/ev-0001", json={"review": "checked"},
                        headers=bearer(EDITOR)).status_code == 422


def test_a_change_that_changes_nothing_makes_no_commit(lake):
    qid = create(lake)["qid"]
    commits = len(lake.order)
    value = lake.card(qid)["records"][0]["parameter"]
    answer = client.patch(f"/pathogen-cards/{qid}/records/ev-0001", json={"parameter": value},
                          headers=bearer(EDITOR)).json()
    assert answer["changed"] == [] and answer["sync"] == "not needed" and len(lake.order) == commits


def test_header_and_subtypes(lake):
    qid = create(lake)["qid"]
    response = client.patch(f"/pathogen-cards/{qid}", json={"notes": "New.", "display_name": "Pathogen card: E"},
                            headers=bearer(EDITOR))
    assert response.status_code == 200
    assert lake.card(qid)["notes"] == "New." and lake.fdo(qid)["profile"]["display_name"] == "Pathogen card: E"
    assert client.patch(f"/pathogen-cards/{qid}", json={"records": []}, headers=bearer(EDITOR)).status_code == 422
    assert client.post(f"/pathogen-cards/{qid}/subtypes", json={"id": "zz", "name": "Zed"},
                       headers=bearer(EDITOR)).status_code == 200
    assert client.patch(f"/pathogen-cards/{qid}/subtypes/zz", json={"name": "Zed 2"},
                        headers=bearer(EDITOR)).status_code == 200
    assert {"id": "zz", "name": "Zed 2"} in lake.card(qid)["subtypes"]
    assert client.delete(f"/pathogen-cards/{qid}/subtypes/zz", headers=bearer(EDITOR)).status_code == 200
    assert client.delete(f"/pathogen-cards/{qid}/subtypes/zz", headers=bearer(EDITOR)).status_code == 404


def test_unknown_card_is_not_found(lake):
    assert client.post("/pathogen-cards/Q123/publish", headers=bearer(EDITOR)).status_code == 404


def test_replace_needs_a_current_base(lake):
    qid = create(lake)["qid"]
    base = lake.head
    card = lake.card(qid)
    card["records"][0]["notes"] = "edited by hand"
    card["records"].append({k: v for k, v in CONTENT["records"][0].items() if k not in ("id", "review")})
    # someone else changes ev-0002 meanwhile
    client.patch(f"/pathogen-cards/{qid}/records/ev-0002", json={"notes": "other"}, headers=bearer(EDITOR))
    stale = client.put(f"/pathogen-cards/{qid}/document?base={base}", json=card, headers=bearer(EDITOR))
    assert stale.status_code == 409 and "ev-0002" in stale.json()["detail"]
    card = lake.card(qid)
    card["records"][0]["notes"] = "edited by hand"
    card["records"][1]["review"] = "checked"                          # ignored
    response = client.put(f"/pathogen-cards/{qid}/document?base={lake.head}", json=card, headers=bearer(EDITOR))
    assert response.status_code == 200, response.text
    assert response.json()["changed"] == ["ev-0001"]
    assert lake.card(qid)["records"][1]["review"] == "unchecked"
    assert client.put(f"/pathogen-cards/{qid}/document", json=card, headers=bearer(EDITOR)).status_code == 422


def test_record_base_conflict_only_for_the_named_record(lake):
    qid = create(lake)["qid"]
    base = lake.head
    client.patch(f"/pathogen-cards/{qid}/records/ev-0002", json={"notes": "other"}, headers=bearer(EDITOR))
    ok = client.patch(f"/pathogen-cards/{qid}/records/ev-0001?base={base}", json={"notes": "x"},
                      headers=bearer(EDITOR))
    assert ok.status_code == 200
    stale = client.patch(f"/pathogen-cards/{qid}/records/ev-0002?base={base}", json={"notes": "y"},
                         headers=bearer(EDITOR))
    assert stale.status_code == 409


def test_a_change_made_by_hand_meanwhile_is_a_conflict(lake, monkeypatch):
    qid = create(lake)["qid"]
    real = lake.read_raw
    calls = []

    def read_raw(q, commit):      # the second read (just before the commit) sees a hand-made change
        calls.append(commit)
        fdo, card = real(q, commit)
        return (fdo, card + b" ") if len(calls) > 1 else (fdo, card)

    monkeypatch.setattr(store, "read_raw", read_raw)
    response = client.patch(f"/pathogen-cards/{qid}/records/ev-0001", json={"notes": "x"}, headers=bearer(EDITOR))
    assert response.status_code == 409


def test_withdraw_and_history(lake):
    qid = create(lake)["qid"]
    publish_all(lake, qid)
    assert client.post(f"/pathogen-cards/{qid}/withdraw", json={"version": "1.0", "reason": " "},
                       headers=bearer(EDITOR)).status_code == 422
    answer = client.post(f"/pathogen-cards/{qid}/withdraw", json={"version": "1.0", "reason": "error found"},
                         headers=bearer(EDITOR)).json()
    assert answer["releases"][0]["withdrawn"]["reason"] == "error found"
    history = client.get(f"/pathogen-cards/{qid}/history", headers=bearer(EDITOR)).json()
    assert [h["operation"] for h in history] == ["withdraw", "release", "publish", "review", "create"]
    one = client.get(f"/pathogen-cards/{qid}/history?record=ev-0001", headers=bearer(EDITOR)).json()
    assert [h["operation"] for h in one] == ["review", "create"]
    assert client.get(f"/pathogen-cards/{qid}/history").status_code == 401


def test_a_lakefs_error_is_502(lake, monkeypatch):
    qid = create(lake)["qid"]

    def broken():
        raise ConnectionError("down")   # lakeFS cannot be reached

    monkeypatch.setattr(store, "head", broken)
    assert client.post(f"/pathogen-cards/{qid}/publish", headers=bearer(EDITOR)).status_code == 502


def test_document_reads_the_head_for_editing(lake):
    qid = create(lake)["qid"]
    first = lake.head
    client.post(f"/pathogen-cards/{qid}/records/ev-0001/exclude", json={"reason": "x"}, headers=bearer(EDITOR))
    answer = client.get(f"/pathogen-cards/{qid}/document").json()          # no login needed
    assert answer["version"] == lake.head and answer["card"]["records"][0]["excluded_reason"] == "x"
    assert answer["fdo"]["profile"]["name"] == NAME
    old = client.get(f"/pathogen-cards/{qid}/document?version={first}").json()
    assert old["version"] == first and "excluded_reason" not in old["card"]["records"][0]
    assert client.get("/pathogen-cards/Q42/document").status_code == 404


def test_a_change_lists_only_its_own_warnings(lake, monkeypatch):
    qid = create(lake)["qid"]
    issues = [{"severity": "warning", "path": "records/0", "message": "missing: uncertainty"},
              {"severity": "warning", "path": "records/1/summary", "message": "missing: sample size"},
              {"severity": "warning", "path": "records/9", "message": "other"},
              {"severity": "warning", "path": "", "message": "card-level"},
              {"severity": "warning", "path": "fdo:profile", "message": "fdo-level"}]
    monkeypatch.setattr(actions, "_validate", lambda card, fdo: (True, issues))
    answer = client.patch(f"/pathogen-cards/{qid}/records/ev-0002", json={"notes": "x"},
                          headers=bearer(EDITOR)).json()
    assert [i["message"] for i in answer["issues"]] == ["missing: sample size", "card-level", "fdo-level"]
    assert answer["other_warnings"] == 2


def test_relevant_issues_keeps_every_error():
    from app.pathogen_cards.edit import Change
    card = {"records": [{"id": "ev-0001"}, {"id": "ev-0002"}]}
    issues = [{"severity": "error", "path": "records/0/unit", "message": "e"},
              {"severity": "warning", "path": "records/0", "message": "w"}]
    shown, others = actions.relevant_issues(card, Change("update", ["ev-0002"]), issues)
    assert shown == issues[:1] and others == 1


def test_header_base_sees_a_changed_title(lake):
    qid = create(lake)["qid"]
    base = lake.head
    client.patch(f"/pathogen-cards/{qid}", json={"display_name": "Other title"}, headers=bearer(EDITOR))
    stale = client.patch(f"/pathogen-cards/{qid}?base={base}", json={"description": "x"}, headers=bearer(EDITOR))
    assert stale.status_code == 409 and "title" in stale.json()["detail"]


def test_commits_of_different_cards_take_one_lock(lake, monkeypatch):
    qid = create(lake)["qid"]
    held = []
    real = lake.write
    monkeypatch.setattr(store, "write", lambda *a, **k: held.append(actions._repo_lock.locked()) or real(*a, **k))
    assert client.post(f"/pathogen-cards/{qid}/records/ev-0001/exclude", json={"reason": "r"},
                       headers=bearer(EDITOR)).status_code == 200
    assert held == [True]


def test_uncommitted_changes_on_the_branch_are_a_conflict(lake, monkeypatch):
    qid = create(lake)["qid"]

    def pending(*a, **k):
        raise store.Pending("The branch has uncommitted changes (x)")
    monkeypatch.setattr(store, "write", pending)
    response = client.post(f"/pathogen-cards/{qid}/records/ev-0001/exclude", json={"reason": "r"},
                           headers=bearer(EDITOR))
    assert response.status_code == 409 and "uncommitted" in response.json()["detail"]


def test_lakefs_errors_and_bugs_are_told_apart(lake, monkeypatch):
    from lakefs.exceptions import ServerException
    qid = create(lake)["qid"]

    def lakefs_down(*a, **k):
        raise ServerException(500, "down")

    def bug(*a, **k):
        raise KeyError("oops")
    for fake, code in ((lakefs_down, 502), (bug, 500)):
        monkeypatch.setattr(store, "write", fake)
        response = client.post(f"/pathogen-cards/{qid}/records/ev-0001/exclude", json={"reason": "r"},
                               headers=bearer(EDITOR))
        assert response.status_code == code, response.text


def test_supersede(lake):
    qid = create(lake)["qid"]
    record = {k: v for k, v in CONTENT["records"][0].items() if k not in ("id", "review")}
    new_id = client.post(f"/pathogen-cards/{qid}/records", json=record, headers=bearer(EDITOR)).json()["changed"][0]
    response = client.post(f"/pathogen-cards/{qid}/records/ev-0001/supersede", json={"by": new_id},
                           headers=bearer(EDITOR))
    assert response.status_code == 200, response.text
    assert lake.card(qid)["records"][0]["superseded_by"] == new_id
    assert f"superseded by {new_id}" in lake.messages[lake.head][0]
    # another parameter: refused by the validation, nothing written
    head = lake.head
    response = client.post(f"/pathogen-cards/{qid}/records/{new_id}/supersede", json={"by": "ev-0002"},
                           headers=bearer(EDITOR))
    assert response.status_code == 422 and lake.head == head
    assert client.post(f"/pathogen-cards/{qid}/records/ev-0001/supersede", json={"by": "ev-0009"},
                       headers=bearer(EDITOR)).status_code == 404
    assert client.post(f"/pathogen-cards/{qid}/records/ev-0001/supersede", json={"by": new_id},
                       headers=bearer(READER)).status_code == 403


# ── evidence from a publication in the catalog ────────────────────────────────

PAPER = {"doi": "10.1503/cmaj.091807", "year": 2009, "title": "Estimated epidemiologic parameters"}


@pytest.fixture
def papers(monkeypatch):
    """The publications store with one paper, at the QID that follows from its DOI."""
    from episerve_specs import publication_qid
    from app.publications import actions as publication_actions
    qid = publication_qid("publication-10-1503-cmaj-091807")
    record = {"publication": {**PAPER, "authors": [{"name": "Tuite, A."}], "venue": "CMAJ"}}

    def document(wanted, version=None):
        if wanted.upper() != qid:
            raise publication_actions.NotFound(f"There is no publication '{wanted}'.")
        return {"qid": qid, "record": record}
    monkeypatch.setattr(publication_actions, "document", document)
    return qid


def a_record(source=None):
    record = {k: v for k, v in CONTENT["records"][0].items() if k not in ("id", "review")}
    record["source"] = source or {"url": "https://example.org/by-hand"}
    return record


@pytest.mark.parametrize("reference", ["10.1503/cmaj.091807", "https://doi.org/10.1503/CMAJ.091807", "doi:10.1503/cmaj.091807", "QID"])
def test_a_record_takes_its_source_from_a_publication(lake, papers, reference):
    qid = create(lake)["qid"]
    reference = papers if reference == "QID" else reference
    response = client.post(f"/pathogen-cards/{qid}/records", params={"from_publication": reference},
                           json=[a_record(), a_record({"doi": "10.9/other"})], headers=bearer(EDITOR))
    assert response.status_code == 200, response.text
    new = lake.card(qid)["records"][-2:]
    assert [r["source"] for r in new] == [PAPER, PAPER]


def test_a_publication_that_is_not_in_the_catalog_is_refused_with_a_hint(lake, papers):
    qid = create(lake)["qid"]
    before = len(lake.card(qid)["records"])
    response = client.post(f"/pathogen-cards/{qid}/records", params={"from_publication": "10.1016/S0140-6736(20)30183-5"},
                           json=a_record(), headers=bearer(EDITOR))
    assert response.status_code == 404 and "import-doi" in response.json()["detail"]
    assert len(lake.card(qid)["records"]) == before


def test_something_that_is_neither_a_qid_nor_a_doi_is_refused(lake, papers):
    qid = create(lake)["qid"]
    response = client.post(f"/pathogen-cards/{qid}/records", params={"from_publication": "a paper"},
                           json=a_record(), headers=bearer(EDITOR))
    assert response.status_code == 422 and "neither a QID nor a DOI" in response.json()["detail"]


def test_without_from_publication_the_source_is_kept(lake, papers):
    qid = create(lake)["qid"]
    client.post(f"/pathogen-cards/{qid}/records", json=a_record(), headers=bearer(EDITOR))
    assert lake.card(qid)["records"][-1]["source"] == {"url": "https://example.org/by-hand"}


def test_a_dry_run_with_a_publication_writes_nothing(lake, papers):
    qid = create(lake)["qid"]
    head = lake.head
    response = client.post(f"/pathogen-cards/{qid}/records", params={"from_publication": papers, "dry_run": "true"},
                           json=a_record(), headers=bearer(EDITOR))
    assert response.status_code == 200 and lake.head == head
