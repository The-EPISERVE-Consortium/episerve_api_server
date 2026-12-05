"""Model parameters from a pathogen card (app/pathogen_cards/model_parameters.py)."""

import json
from importlib import resources
from pathlib import Path

import pytest

from app.pathogen_cards import model_parameters as mp

SARS = json.loads((Path(__file__).parent / "data/sars-cov-2-card-0.2.0-excerpt.json").read_text(encoding="utf-8"))


def record(id, parameter, value=None, unit="days", subtype="x", **extra):
    summary = extra.pop("summary", {"mean": value})
    return {"id": id, "parameter": parameter, "unit": unit, "subtype": subtype, "summary": summary,
            "review": "checked", "context": {"country": "Nowhere", "start_date": "2020-01-01"}, **extra}


def card(*records, subtypes=("x", "y")):
    return {"subtypes": [{"id": s, "name": s} for s in subtypes], "records": list(records)}


def seir(document, subtype="x", formalism="seir"):
    return mp.for_formalism(document, formalism, subtype)["subtypes"][0]


def parameter(result, name):
    return next(p for p in result["parameters"] if p["parameter"] == name)


COMPLETE = (record("ev-1", "reproduction_number", 2.0, unit="1", reproduction_type="basic", data_group="s1"),
            record("ev-2", "latent_period", 4.0, data_group="s1"),
            record("ev-3", "infectious_period", 5.0, data_group="s2"))


def test_one_usable_record_per_input_gives_suggestions_and_rates():
    result = seir(card(*COMPLETE))
    assert result["complete"] is True
    assert [(p["status"], p["suggestion"], p["value"]) for p in result["parameters"]] == [
        ("ready_from_evidence", "ev-1", 2.0), ("ready_from_evidence", "ev-2", 4.0),
        ("ready_from_evidence", "ev-3", 5.0)]
    assert result["derived"] == {"beta": pytest.approx(0.4), "sigma": pytest.approx(0.25),
                                 "gamma": pytest.approx(0.2)}
    assert "ev-1, ev-2 come from the same data (s1)" in result["warnings"]
    assert "the suggestions come from 2 different studies (s1, s2)" in result["warnings"]


def test_sir_needs_no_latent_period():
    result = seir(card(*COMPLETE), formalism="sir")
    assert [p["parameter"] for p in result["parameters"]] == ["reproduction_number", "infectious_period"]
    assert result["derived"] == {"beta": pytest.approx(0.4), "gamma": pytest.approx(0.2)}
    assert [r["id"] for r in result["unused"]] == ["ev-2"]


def test_a_missing_input_leaves_every_rate_empty():
    result = seir(card(*COMPLETE[:2]))
    assert result["complete"] is False
    assert parameter(result, "infectious_period")["status"] == "missing"
    assert result["derived"] == {"beta": None, "sigma": None, "gamma": None}


def test_several_usable_records_are_ambiguous_and_never_averaged():
    result = seir(card(record("ev-1", "latent_period", 3.0), record("ev-2", "latent_period", 5.0)))
    latent = parameter(result, "latent_period")
    assert latent["status"] == "ambiguous" and latent["suggestion"] is None and latent["value"] is None
    assert [c["value"] for c in latent["candidates"]] == [3.0, 5.0]


@pytest.mark.parametrize("reproduction_type", ["effective", "mixed", None])
def test_only_a_basic_reproduction_number_is_r0(reproduction_type):
    result = seir(card(record("ev-1", "reproduction_number", 1.7, unit="1", reproduction_type=reproduction_type)))
    r0 = parameter(result, "reproduction_number")
    assert r0["status"] == "invalid" and r0["suggestion"] is None
    assert r0["candidates"][0]["problems"] == [
        f"reproduction_type is {reproduction_type or 'not stated'}; only a basic reproduction number can be R0"]


def test_a_median_is_not_a_mean():
    result = seir(card(record("ev-1", "latent_period", summary={"median": 4.0}),
                       record("ev-2", "infectious_period", summary={"sd": 1.0})))
    assert parameter(result, "latent_period")["candidates"][0]["problems"] == ["only a median; a median is not a mean"]
    assert parameter(result, "infectious_period")["candidates"][0]["problems"] == ["no mean"]
    assert parameter(result, "latent_period")["status"] == "invalid"


def test_units_are_checked_and_percentages_become_proportions():
    wrong = seir(card(record("ev-1", "latent_period", 4.0, unit="1")))
    assert parameter(wrong, "latent_period")["candidates"][0]["problems"] == ["unit is 1, days is needed"]
    r0 = mp._value(record("ev-2", "reproduction_number", 250, unit="%", reproduction_type="basic"), mp.R0)
    assert r0 == (2.5, [])


@pytest.mark.parametrize("parameter_name,value,problem", [
    ("latent_period", 0, "a duration must be greater than 0"),
    ("infectious_period", -1, "a duration must be greater than 0"),
    ("reproduction_number", -0.5, "the value must not be negative"),
    ("latent_period", float("nan"), "no mean"),
    ("latent_period", True, "no mean"),
])
def test_values_must_be_finite_and_in_range(parameter_name, value, problem):
    unit = "1" if parameter_name == "reproduction_number" else "days"
    result = seir(card(record("ev-1", parameter_name, value, unit=unit, reproduction_type="basic")))
    assert parameter(result, parameter_name)["candidates"][0]["problems"] == [problem]


def test_excluded_superseded_and_other_subtypes_are_not_candidates():
    result = seir(card(record("ev-1", "latent_period", 3.0, excluded_reason="wrong cohort"),
                       record("ev-2", "latent_period", 3.5, superseded_by="ev-4"),
                       record("ev-3", "latent_period", 4.0, subtype="y"),
                       record("ev-4", "latent_period", 4.5),
                       record("ev-5", "latent_period", 5.0, subtype=None)))
    latent = parameter(result, "latent_period")
    assert latent["status"] == "ready_from_evidence" and latent["suggestion"] == "ev-4"
    assert [c["id"] for c in latent["candidates"]] == ["ev-4"]


def test_records_without_a_subtype_are_their_own_group():
    document = card(record("ev-1", "latent_period", 5.0, subtype=None))
    assert mp.subtypes(document) == ["x", "y", "none"]
    assert seir(document, "none")["name"] == "Not specified"
    assert parameter(seir(document, "none"), "latent_period")["suggestion"] == "ev-1"
    assert mp.subtypes(card(record("ev-1", "latent_period", 5.0))) == ["x", "y"]


def test_unknown_subtype_names_the_known_ones():
    with pytest.raises(mp.UnknownSubtype, match="unknown subtype 'z'; the card has: x, y"):
        mp.for_formalism(card(), "seir", "z")


def test_without_a_subtype_every_subtype_is_answered():
    assert [s["subtype"] for s in mp.for_formalism(card(*COMPLETE), "seir")["subtypes"]] == ["x", "y"]


def test_usable_records_carry_warnings_about_review_and_context():
    result = seir(card(record("ev-1", "latent_period", 4.0, review="unchecked", context={})))
    assert parameter(result, "latent_period")["candidates"][0]["warnings"] == [
        "not checked against its source (review: unchecked)",
        "study context incomplete: no location, no study dates"]


def test_the_overview_lists_each_formalism_with_readiness_per_subtype():
    overview = {f["formalism"]: f for f in mp.overview(card(*COMPLETE))}
    assert list(overview) == ["sir", "seir"]
    assert overview["seir"]["rules"] == mp.RULES
    assert [i["symbol"] for i in overview["seir"]["inputs"]] == ["R0", "D_E", "D_I"]
    x, y = overview["seir"]["subtypes"]
    assert x == {"subtype": "x", "name": "x", "complete": True, "ready": ["reproduction_number", "latent_period",
                                                             "infectious_period"],
                 "missing": [], "ambiguous": [], "invalid": []}
    assert y["complete"] is False and len(y["missing"]) == 3


# ── acceptance case: SARS-CoV-2 card 0.2.0, Delta vs Omicron ─────────────────

def test_sars_cov_2_delta():
    delta = seir(SARS, "delta")
    assert [(p["parameter"], p["status"], p["suggestion"], p["value"]) for p in delta["parameters"]] == [
        ("reproduction_number", "ready_from_evidence", "ev-0126", 4.9),
        ("latent_period", "ready_from_evidence", "ev-0122", 3.9),
        ("infectious_period", "missing", None, None)]
    assert delta["derived"] == {"beta": None, "sigma": None, "gamma": None}
    assert delta["warnings"] == ["ev-0126, ev-0122 come from the same data (kang-2022)"]
    unused = {r["parameter"] for r in delta["unused"]}
    assert "incubation_period" in unused and not unused & {"reproduction_number", "latent_period"}


def test_sars_cov_2_omicron():
    omicron = seir(SARS, "omicron")
    assert omicron["name"] == "Omicron (B.1.1.529)"
    r0 = parameter(omicron, "reproduction_number")
    assert r0["status"] == "invalid" and [c["id"] for c in r0["candidates"]] == ["ev-0134"]
    assert parameter(omicron, "latent_period")["status"] == "missing"
    assert parameter(omicron, "infectious_period")["status"] == "missing"


def test_sars_cov_2_ancestral_latent_period_is_a_choice():
    latent = parameter(seir(SARS, "ancestral"), "latent_period")
    assert latent["status"] == "ambiguous"
    assert [c["id"] for c in latent["candidates"]] == ["ev-0139", "ev-0140"]


# ── the SEIR model card links the same card parameters ──────────────────────

def test_the_seir_formalism_matches_the_pathogen_links_of_the_seir_model_card():
    model = json.loads(resources.files("episerve_specs.specs.model_card").joinpath(
        "examples/model__simulation__generic__seir-epiworld.json").read_text(encoding="utf-8"))
    links = {(p["pathogenParameter"]["parameter"], p["pathogenParameter"]["statistic"],
              p["pathogenParameter"].get("reproductionType"), p.get("unit"))
             for p in model["episerve:parameters"]["properties"].values() if "pathogenParameter" in p}
    inputs = {(i.parameter, "mean", i.reproduction_type, i.unit) for i in mp.FORMALISMS["seir"].inputs}
    assert links == inputs
