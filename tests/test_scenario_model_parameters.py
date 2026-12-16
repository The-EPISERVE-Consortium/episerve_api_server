"""Model parameters from a scenario card (app/scenario_cards/model_parameters.py)."""

import pytest

from app.scenario_cards import model_parameters as smp


def record(id, parameter, value=None, unit="days", **extra):
    summary = extra.pop("summary", {"mean": value})
    return {"id": id, "parameter": parameter, "unit": unit, "subtype": None, "summary": summary,
            "review": "checked", "context": {"country": "Nowhere", "start_date": "2020-01-01"},
            "source": {"doi": "10.1/x"}, **extra}


PINNED = {"records": [record("ev-1", "reproduction_number", 2.0, unit="1", reproduction_type="basic"),
                      record("ev-2", "latent_period", 4.0), record("ev-3", "infectious_period", 5.0)]}


def scenario(parameters=None, population=None, card=True):
    return {"scenario": {"id": "s"},
            "pathogen": {"card": {"qid": "Q1", "version": "1.0", "commit": "a" * 64, "sha256": "b" * 64} if card else {},
                         "parameters": parameters if parameters is not None else {
                             "reproduction_number": {"type": "record", "record": "ev-1"},
                             "latent_period": {"type": "record", "record": "ev-2"},
                             "infectious_period": {"type": "record", "record": "ev-3"}}},
            "population": population or {"count": 1000, "initial": {"infectious": 0.001}}}


def by_name(result):
    return {p["parameter"]: p for p in result["parameters"]}


def test_records_of_the_pinned_card_fill_the_inputs_and_the_rates():
    result = smp.for_formalism(scenario(), PINNED, "seir")
    assert result["complete"] is True
    assert [(p["status"], p["value"]) for p in result["parameters"]] == [("ready", 2.0), ("ready", 4.0), ("ready", 5.0)]
    assert result["derived"] == {"beta": pytest.approx(0.4), "sigma": pytest.approx(0.25), "gamma": pytest.approx(0.2)}
    assert by_name(result)["latent_period"]["source"] == {"type": "record", "record": "ev-2", "doi": "10.1/x"}
    assert result["pathogen_card"] == {"qid": "Q1", "version": "1.0", "commit": "a" * 64}


def test_sir_needs_no_latent_period():
    parameters = {"reproduction_number": {"type": "record", "record": "ev-1"},
                  "infectious_period": {"type": "record", "record": "ev-3"}}
    result = smp.for_formalism(scenario(parameters), PINNED, "sir")
    assert result["complete"] is True and set(result["derived"]) == {"beta", "gamma"}


def test_a_value_set_by_hand_is_ready_manual_and_an_assumption_is_flagged():
    parameters = {"reproduction_number": {"type": "record", "record": "ev-1"},
                  "latent_period": {"type": "manual", "unit": "days", "summary": {"mean": 7.5},
                                    "source": "Assumption: derived from the generation time"},
                  "infectious_period": {"type": "manual", "unit": "days", "summary": {"mean": 8},
                                        "source": "WHO guideline"}}
    parameters_by_name = by_name(smp.for_formalism(scenario(parameters), PINNED, "seir"))
    assert parameters_by_name["latent_period"]["status"] == "ready_manual"
    assert parameters_by_name["latent_period"]["value"] == 7.5
    assert parameters_by_name["latent_period"]["warnings"] == ["an assumption, not an estimate"]
    assert parameters_by_name["infectious_period"]["warnings"] == []
    assert parameters_by_name["infectious_period"]["source"] == {"type": "manual", "text": "WHO guideline"}


def test_a_missing_parameter_makes_the_scenario_incomplete():
    parameters = {"reproduction_number": {"type": "record", "record": "ev-1"},
                  "infectious_period": {"type": "record", "record": "ev-3"}}
    result = smp.for_formalism(scenario(parameters), PINNED, "seir")
    assert by_name(result)["latent_period"]["status"] == "missing"
    assert result["complete"] is False and result["derived"] == {"beta": None, "sigma": None, "gamma": None}


def test_a_record_with_only_a_median_is_used_with_a_warning():
    pinned = {"records": [record("ev-1", "reproduction_number", unit="1", reproduction_type="basic",
                                 summary={"median": 13.2}), *PINNED["records"][1:]]}
    p = by_name(smp.for_formalism(scenario(), pinned, "seir"))["reproduction_number"]
    assert (p["status"], p["value"]) == ("ready", 13.2)
    assert "the record gives only a median; it is used as the value" in p["warnings"]


def test_a_record_without_any_value_is_invalid():
    pinned = {"records": [record("ev-1", "reproduction_number", unit="1", reproduction_type="basic", summary={}),
                          *PINNED["records"][1:]]}
    p = by_name(smp.for_formalism(scenario(), pinned, "seir"))["reproduction_number"]
    assert p["status"] == "invalid" and p["problems"] == ["no mean"]


def test_only_a_basic_reproduction_number_counts():
    pinned = {"records": [record("ev-1", "reproduction_number", 2.0, unit="1", reproduction_type="effective"),
                          *PINNED["records"][1:]]}
    p = by_name(smp.for_formalism(scenario(), pinned, "seir"))["reproduction_number"]
    assert p["status"] == "invalid" and "only a basic reproduction number can be R0" in p["problems"][0]


def test_a_percent_unit_is_converted_for_a_ratio_and_a_wrong_unit_is_invalid():
    pinned = {"records": [record("ev-1", "reproduction_number", 200, unit="%", reproduction_type="basic"),
                          record("ev-2", "latent_period", 4.0, unit="hours"), PINNED["records"][2]]}
    result = by_name(smp.for_formalism(scenario(), pinned, "seir"))
    assert result["reproduction_number"]["value"] == pytest.approx(2.0)
    assert result["latent_period"]["status"] == "invalid" and "unit is hours" in result["latent_period"]["problems"][0]


def test_an_excluded_record_of_the_pinned_card_is_invalid_with_its_reason():
    pinned = {"records": [{**PINNED["records"][1], "excluded_reason": "duplicate"}, *[PINNED["records"][0], PINNED["records"][2]]]}
    p = by_name(smp.for_formalism(scenario(), pinned, "seir"))["latent_period"]
    assert p["status"] == "invalid" and "duplicate" in p["problems"][0]


def test_a_record_that_is_not_on_the_card_or_for_another_parameter_is_invalid():
    parameters = {"reproduction_number": {"type": "record", "record": "ev-99"},
                  "latent_period": {"type": "record", "record": "ev-3"},
                  "infectious_period": {"type": "record", "record": "ev-3"}}
    result = by_name(smp.for_formalism(scenario(parameters), PINNED, "seir"))
    assert result["reproduction_number"]["problems"] == ["record ev-99 is not on the pinned pathogen card"]
    assert result["latent_period"]["problems"] == ["record ev-3 is a infectious_period, not a latent_period"]


def test_without_the_pinned_card_records_are_invalid_but_manual_values_still_count():
    parameters = {"reproduction_number": {"type": "record", "record": "ev-1"},
                  "infectious_period": {"type": "manual", "unit": "days", "summary": {"mean": 8}, "source": "x"}}
    result = by_name(smp.for_formalism(scenario(parameters), None, "sir"))
    assert result["reproduction_number"]["problems"] == ["the pinned pathogen card could not be read"]
    assert result["infectious_period"]["status"] == "ready_manual"


def test_a_pin_that_is_not_a_published_version_is_warned_about():
    document = scenario()
    del document["pathogen"]["card"]["version"]
    assert "not a published version" in smp.for_formalism(document, PINNED, "seir")["warnings"][0]


def test_an_unknown_formalism_raises():
    with pytest.raises(KeyError):
        smp.for_formalism(scenario(), PINNED, "sirs")


# --- the starting state ---

def test_start_without_protection_everyone_not_in_a_state_is_susceptible():
    s = smp.start(scenario(population={"count": 1000000, "initial": {"exposed": 2e-05, "infectious": 3e-05}}))
    assert s["population"] == 1000000 and s["initial"] == {"exposed": 2e-05, "infectious": 3e-05}
    assert s["effective_susceptible"] == pytest.approx(1 - 5e-05)
    assert s["not_used"] == []


def test_start_vaccination_gives_the_effectively_susceptible_share():
    population = {"count": 500, "initial": {"infectious": 0.002},
                  "vaccination": {"status": [{"name": "vaccinated", "coverage": 0.933, "effectiveness": {"infection": 0.97}}]}}
    s = smp.start(scenario(population=population))
    assert s["effective_susceptible"] == pytest.approx(0.998 * (1 - 0.933 * 0.97))
    assert s["effective_susceptible_basis"] == "vaccination coverage x effectiveness against infection"
    assert any(n.startswith("vaccination and protection") for n in s["not_used"])


def test_start_protection_by_age_group_is_weighted_by_the_shares():
    population = {"count": 100, "age_groups": [0, 18], "age_shares": [0.25, 0.75],
                  "initial": {"infectious": [0.0, 0.01]}, "protection": {"infection": [0.0, 0.4]}}
    s = smp.start(scenario(population=population))
    assert s["initial"]["infectious"] == pytest.approx(0.0075)
    assert s["effective_susceptible"] == pytest.approx(0.25 * 1.0 + 0.75 * 0.99 * 0.6)
    assert s["effective_susceptible_basis"] == "population.protection.infection"
    assert "age groups: one group is simulated" in s["not_used"]


def test_start_names_severity_parameters_as_not_used():
    document = scenario(parameters={"hospitalisation_risk": {"type": "record", "record": "ev-9"}})
    assert any(n.startswith("severity") for n in smp.start(document)["not_used"])


def test_start_vaccination_gives_one_level_its_coverage_and_efficacy():
    population = {"count": 500, "initial": {"infectious": 0.002},
                  "vaccination": {"status": [{"name": "v", "coverage": 0.933, "effectiveness": {"infection": 0.97}}]}}
    v = smp.start(scenario(population=population))["vaccination"]
    assert v["coverage"] == pytest.approx(0.933) and v["efficacy"] == pytest.approx(0.97)


def test_start_vaccination_of_several_levels_or_given_protection_is_one_protected_share():
    levels = {"count": 100, "initial": {}, "vaccination": {"status": [
        {"name": "a", "coverage": 0.5, "effectiveness": {"infection": 0.8}},
        {"name": "b", "coverage": 0.2, "effectiveness": {"infection": 0.5}}]}}
    v = smp.start(scenario(population=levels))["vaccination"]
    assert v["coverage"] == pytest.approx(0.5) and v["efficacy"] == 1.0
    given = {"count": 100, "initial": {}, "protection": {"infection": 0.25}}
    v = smp.start(scenario(population=given))["vaccination"]
    assert v["coverage"] == pytest.approx(0.25) and v["efficacy"] == 1.0
    assert v["basis"] == "population.protection.infection"


def test_start_has_no_vaccination_without_protection():
    assert smp.start(scenario())["vaccination"] is None


def test_start_vaccination_weights_age_groups_by_their_shares():
    population = {"count": 100, "age_groups": [0, 18], "age_shares": [0.25, 0.75], "initial": {},
                  "vaccination": {"status": [{"name": "v", "coverage": [0.0, 0.8], "effectiveness": {"infection": 0.9}}]}}
    v = smp.start(scenario(population=population))["vaccination"]
    assert v["coverage"] == pytest.approx(0.6) and v["efficacy"] == pytest.approx(0.9)
