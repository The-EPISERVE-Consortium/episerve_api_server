"""GET /scenario-cards*: the list comes from the catalog, the card from DOIP, checked against its pinned pathogen card."""

import copy
import hashlib
import json
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from app import lineage
from app.clients import ckan
from app.main import app
from app.routers import scenario_cards as router

client = TestClient(app)

QID = "Q2455992909918"
COMMIT = "a" * 64
OTHER = "b" * 64
PINNED = "7eeeb7e4c729e658485c8bf42a2168e1f7ef49135a6f3ed719cefa54aae8bc6b"
PATHOGEN_QID = "Q8256210769484"
EXAMPLE = json.loads(resources.files("episerve_specs.specs.scenario_card").joinpath(
    "examples/covid-delta-homogeneous-1m.json").read_text(encoding="utf-8"))
PATHOGEN_CARD = json.dumps({
    "card": {"card_version": "0.3.0", "status": "draft"},
    "subtypes": [{"id": "delta", "name": "Delta"}],
    "records": [{"id": "ev-0126", "parameter": "reproduction_number", "subtype": "delta", "unit": "1",
                 "reproduction_type": "basic", "summary": {"mean": 4.9}, "source": {"doi": "10.2807/x"},
                 "context": {"country": "China"}},
                {"id": "ev-0122", "parameter": "latent_period", "subtype": "delta", "unit": "days",
                 "summary": {"mean": 3.9, "median": None}}],
}).encode()


def package(qid=QID, status="draft", **extra):
    extras = {"qid": qid, "card_status": status, "card_version": "1.0",
              "card_releases": json.dumps([{"version": "1.0", "commit": COMMIT, "sha256": "d" * 64}]
                                          if status == "published" else []), "scenario_id": "covid-delta-homogeneous-1m",
              "start_date": "2021-08-01", "purpose": "sensitivity_analysis", "pathogen": "SARS-CoV-2",
              "pathogen_card_qid": PATHOGEN_QID, "pathogen_card_commit": PINNED, "subtype": "delta",
              "parameters": "infectious_period,latent_period,reproduction_number", "population": "1000000",
              "age_groups": "0", "initial_states": "exposed,infectious", "scenario_card_valid": "true",
              "access": "open", "modified": "2026-12-08T00:00:00Z", **extra}
    return {"name": qid.lower(), "title": "Scenario card: Delta [draft]", "notes": "About it.", "license_id": "cc-zero",
            "extras": [{"key": k, "value": v} for k, v in extras.items()],
            "resources": [{"name": "fdo.json", "url": "https://ckan/fdo.json"},
                          {"name": "scenario-card.json",
                           "url": f"https://doip.example/doip/retrieve/{qid}/scenario-card.json?version={COMMIT}"}]}


@pytest.fixture
def catalog(monkeypatch):
    packages = [package(), package("Q2", status="published", scenario_card_valid="false", population="")]
    groups = []

    def read(group):
        groups.append(group)
        return iter(packages)

    monkeypatch.setattr(ckan, "_group_packages", read)
    return packages, groups


@pytest.fixture
def card(monkeypatch):
    document = copy.deepcopy(EXAMPLE)
    document["pathogen"]["card"]["sha256"] = hashlib.sha256(PATHOGEN_CARD).hexdigest()
    store = {PATHOGEN_QID: PATHOGEN_CARD}
    asked = []

    def fetch(qid, component, version=None):
        asked.append((qid, component, version))
        if qid == PATHOGEN_QID:
            return store.get(qid) if version == PINNED else None
        return None if version == OTHER else json.dumps(document).encode()

    monkeypatch.setattr(router.doip_client, "fetch_component", fetch)
    return document, asked, store


def test_the_list_shows_published_cards_by_default(catalog):
    body = client.get("/scenario-cards").json()
    assert [c["qid"] for c in body] == ["Q2"]
    assert catalog[1] == ["type-scenario-card"]
    assert body[0]["population"] is None and body[0]["card_valid"] is False


def test_the_list_can_show_drafts(catalog):
    body = client.get("/scenario-cards", params={"status": "all"}).json()
    first = body[0]
    assert first["qid"] == QID and first["status"] == "draft"
    assert first["pathogen_card_qid"] == PATHOGEN_QID and first["pathogen_card_commit"] == PINNED
    assert first["parameters"] == ["infectious_period", "latent_period", "reproduction_number"]
    assert first["population"] == 1000000 and first["age_groups"] == 0
    assert first["version"] == COMMIT


def test_a_card_is_read_at_the_catalog_version_and_checked_against_its_pathogen_card(catalog, card):
    _, asked, _ = card
    body = client.get(f"/scenario-cards/{QID}").json()
    assert body["valid"] is True, body["issues"]
    assert body["issues"] == [] and body["pathogen_card_checked"] is True
    assert body["card"]["scenario"]["id"] == "covid-delta-homogeneous-1m"
    assert asked == [(QID, "scenario-card.json", COMMIT), (PATHOGEN_QID, "pathogen-card.json", PINNED)]


def test_the_records_a_card_takes_are_resolved_for_the_reader(catalog, card):
    body = client.get(f"/scenario-cards/{QID}").json()
    resolved = body["resolved"]
    assert set(resolved) == {"latent_period", "reproduction_number"}      # the manual one is not listed
    assert resolved["reproduction_number"] == {
        "record": "ev-0126", "found": True, "parameter": "reproduction_number", "unit": "1",
        "reproduction_type": "basic", "summary": {"mean": 4.9}, "subtype": "delta",
        "context": {"country": "China"}, "doi": "10.2807/x"}
    assert resolved["latent_period"]["summary"] == {"mean": 3.9, "median": None}
    assert "excluded_reason" not in resolved["latent_period"]


def test_an_excluded_record_says_why(catalog, card):
    document, _, store = card
    pathogen = json.loads(PATHOGEN_CARD)
    pathogen["records"][1]["excluded_reason"] = "duplicate"
    store[PATHOGEN_QID] = json.dumps(pathogen).encode()
    document["pathogen"]["card"]["sha256"] = hashlib.sha256(store[PATHOGEN_QID]).hexdigest()
    assert client.get(f"/scenario-cards/{QID}").json()["resolved"]["latent_period"]["excluded_reason"] == "duplicate"


def test_nothing_is_resolved_without_the_pinned_card(catalog, card):
    _, _, store = card
    store.clear()
    assert client.get(f"/scenario-cards/{QID}").json()["resolved"] == {}


def test_a_record_that_is_not_on_the_card_is_marked(catalog, card):
    document, _, _ = card
    document["pathogen"]["parameters"]["latent_period"]["record"] = "ev-9999"
    resolved = client.get(f"/scenario-cards/{QID}").json()["resolved"]
    assert resolved["latent_period"] == {"record": "ev-9999", "found": False}


def test_a_missing_pinned_card_makes_it_invalid(catalog, card):
    _, _, store = card
    store.clear()
    body = client.get(f"/scenario-cards/{QID}").json()
    assert body["valid"] is False and body["pathogen_card_checked"] is False
    assert [i["path"] for i in body["issues"]] == ["pathogen/card"]


def test_a_changed_pinned_card_makes_it_invalid(catalog, card):
    _, _, store = card
    store[PATHOGEN_QID] = PATHOGEN_CARD + b" "
    body = client.get(f"/scenario-cards/{QID}").json()
    assert [i["path"] for i in body["issues"]] == ["pathogen/card/sha256"]


def test_a_record_that_does_not_fit_makes_it_invalid(catalog, card):
    document, _, _ = card
    document["pathogen"]["parameters"]["latent_period"]["record"] = "ev-0126"
    body = client.get(f"/scenario-cards/{QID}").json()
    assert body["valid"] is False
    assert [i["path"] for i in body["issues"]] == ["pathogen/parameters/latent_period/record"]


def test_a_scenario_without_a_pathogen_card_is_only_validated(catalog, card):
    document, asked, _ = card
    free = json.loads(resources.files("episerve_specs.specs.scenario_card").joinpath(
        "examples/berlin-omicron-2022-08.json").read_text(encoding="utf-8"))
    document.clear()
    document.update(free)
    body = client.get(f"/scenario-cards/{QID}").json()
    assert body["valid"] is True and body["pathogen_card_checked"] is False
    assert [a[0] for a in asked] == [QID]


def test_errors_come_first(catalog, card):
    document, _, _ = card
    document["card"]["status"] = "published"      # pins a draft card: a warning
    del document["population"]["count"]           # an error
    body = client.get(f"/scenario-cards/{QID}").json()
    assert [i["severity"] for i in body["issues"]] == ["error", "warning"]


def test_an_unknown_card_is_404(catalog, card):
    assert client.get("/scenario-cards/Q999").status_code == 404


def test_a_version_without_the_card_is_404(catalog, card):
    assert client.get(f"/scenario-cards/{QID}", params={"version": OTHER}).status_code == 404


def test_a_restricted_card_is_403(catalog, card):
    catalog[0][0]["extras"].append({"key": "access", "value": "restricted"})
    catalog[0][0]["extras"] = [e for e in catalog[0][0]["extras"] if not (e["key"] == "access" and e["value"] == "open")]
    assert client.get(f"/scenario-cards/{QID}").status_code == 403


# ── lineage: a scenario is derived from the pathogen card it pins ──────────────

def _scenario_fdo(derived=True):
    fdo = json.loads(resources.files("episerve_specs.specs.fdo").joinpath("examples/scenario-card.json").read_text())
    if derived:
        fdo["provenance"]["prov:wasDerivedFrom"] = {"@id": PATHOGEN_QID, "schema:name": "pathogen-card.json",
                                                    "schema:version": PINNED}
    return fdo


def test_a_scenario_is_derived_from_its_pinned_pathogen_card():
    fdo = _scenario_fdo()
    assert lineage.kind_of(fdo) == "scenario"
    event, parents = lineage.event_for(QID, fdo)
    assert event["job"]["name"] == "scenario-card/scenario-card-covid-delta-homogeneous-1m"
    assert event["job"]["facets"]["jobType"]["jobType"] == "SCENARIO"
    assert [i["name"] for i in event["inputs"]] == [f"{PATHOGEN_QID}/pathogen-card.json"]
    assert event["inputs"][0]["facets"]["version"]["datasetVersion"] == PINNED
    assert [o["name"] for o in event["outputs"]] == [f"{QID}/scenario-card.json"]
    assert parents == [(PATHOGEN_QID, PINNED)]


def test_a_scenario_without_a_pathogen_card_has_no_event():
    assert lineage.event_for(QID, _scenario_fdo(derived=False)) == (None, [])


def test_a_card_without_a_pdf_has_no_document(catalog, card):
    assert client.get(f"/scenario-cards/{QID}").json()["document"] is None
    assert client.get(f"/scenario-cards/{QID}/pdf").status_code == 404


def test_the_pdf_is_served_at_the_version_of_the_card(catalog, card, monkeypatch):
    document, _, _ = card
    document["scenario"]["document"] = {"component": "scenario-description.pdf", "title": "Report"}
    calls = []
    original = router.doip_client.fetch_component

    def fetch(qid, component, version=None, timeout=30):
        calls.append((qid, component, version))
        return b"%PDF-1.7 content" if component == "scenario-description.pdf" else original(qid, component, version)

    monkeypatch.setattr(router.doip_client, "fetch_component", fetch)
    link = client.get(f"/scenario-cards/{QID}").json()["document"]
    assert link.pop("preview_url").endswith(f"/pdf/preview.png?version={COMMIT}")
    assert link == {"component": "scenario-description.pdf", "title": "Report",
                    "url": f"https://api.episerve.zib.de/scenario-cards/{QID}/pdf?version={COMMIT}"}
    response = client.get(f"/scenario-cards/{QID}/pdf")
    assert response.status_code == 200 and response.content == b"%PDF-1.7 content"
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("inline;")
    assert (QID, "scenario-description.pdf", COMMIT) in calls


def _pdf_bytes():
    import io

    import pypdfium2
    document = pypdfium2.PdfDocument.new()
    document.new_page(200, 300)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _with_pdf(card, monkeypatch, content):
    document, _, _ = card
    document["scenario"]["document"] = {"component": "scenario-description.pdf"}
    original = router.doip_client.fetch_component

    def fetch(qid, component, version=None, timeout=30):
        return content if component == "scenario-description.pdf" else original(qid, component, version)

    monkeypatch.setattr(router.doip_client, "fetch_component", fetch)


def test_the_first_page_of_the_pdf_is_a_png_and_is_kept_for_the_commit(catalog, card, monkeypatch):
    _with_pdf(card, monkeypatch, _pdf_bytes())
    router._previews.clear()
    link = client.get(f"/scenario-cards/{QID}").json()["document"]
    assert link["preview_url"] == f"https://api.episerve.zib.de/scenario-cards/{QID}/pdf/preview.png?version={COMMIT}"
    response = client.get(f"/scenario-cards/{QID}/pdf/preview.png")
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG") and "max-age" in response.headers["cache-control"]
    from PIL import Image
    import io
    assert Image.open(io.BytesIO(response.content)).width == router.PREVIEW_WIDTH
    assert (QID, COMMIT) in router._previews
    monkeypatch.setattr(router, "render_first_page", lambda *a: pytest.fail("rendered again"))
    assert client.get(f"/scenario-cards/{QID}/pdf/preview.png").status_code == 200


def test_a_pdf_that_cannot_be_rendered_has_no_preview(catalog, card, monkeypatch):
    _with_pdf(card, monkeypatch, b"%PDF-1.4 broken")
    router._previews.clear()
    assert client.get(f"/scenario-cards/{QID}/pdf/preview.png").status_code == 422
    assert client.get(f"/scenario-cards/{QID}/pdf").status_code == 200


def test_a_card_without_a_pdf_has_no_preview(catalog, card):
    assert client.get(f"/scenario-cards/{QID}/pdf/preview.png").status_code == 404


# --- GET /scenario-cards/{qid}/model-parameters/{formalism} ---

def test_the_model_parameters_come_from_the_pinned_card_and_the_scenario(catalog, card):
    body = client.get(f"/scenario-cards/{QID}/model-parameters/seir").json()
    assert body["qid"] == QID and body["status"] == "draft" and body["formalism"] == "seir"
    assert [(p["parameter"], p["status"], p["value"]) for p in body["parameters"]] == [
        ("reproduction_number", "ready", 4.9), ("latent_period", "ready", 3.9), ("infectious_period", "ready_manual", 6.0)]
    assert body["complete"] is True and body["derived"]["beta"] == pytest.approx(4.9 / 6.0)
    assert body["start"]["population"] == 1000000 and body["start"]["initial"] == {"exposed": 2e-05, "infectious": 3e-05}
    assert body["pathogen_card"]["qid"] == PATHOGEN_QID


def test_the_model_parameters_of_an_unknown_formalism_are_404(catalog, card):
    assert client.get(f"/scenario-cards/{QID}/model-parameters/sirs").status_code == 404


def test_the_model_parameters_of_an_unknown_card_are_404(catalog, card):
    assert client.get("/scenario-cards/Q1234/model-parameters/seir").status_code == 404


def test_without_the_pinned_card_the_records_are_invalid(catalog, card):
    _, _, store = card
    store.clear()
    body = client.get(f"/scenario-cards/{QID}/model-parameters/seir").json()
    assert body["complete"] is False
    assert [p["status"] for p in body["parameters"]] == ["invalid", "invalid", "ready_manual"]


def test_pdfs_are_rendered_one_at_a_time(monkeypatch):
    """PDFium is not thread-safe: a second render waits for the first."""
    import threading
    import time

    import pypdfium2

    active, most = [], []

    def document(_):
        active.append(1)
        most.append(len(active))
        time.sleep(0.05)
        active.pop()
        raise RuntimeError("stop here")

    monkeypatch.setattr(pypdfium2, "PdfDocument", document)

    def render():
        with pytest.raises(ValueError):
            router.render_first_page(b"%PDF-")

    threads = [threading.Thread(target=render) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert max(most) == 1
