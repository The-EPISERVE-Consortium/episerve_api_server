"""Model parameters from a pathogen card: the inputs of a compartmental model, filled from its records.

A formalism (``sir``, ``seir``) names the card parameters it needs and how its rates follow from
them. For each subtype of a card and each input, :func:`for_formalism` lists the records that
could fill it, why a record cannot, a suggestion when exactly one can, and warnings. Nothing is
averaged and nothing is chosen when there is a choice: that is left to the user.

The result depends on the card and on the rules here; ``RULES`` names their version and goes up
whenever a rule changes, so a saved scenario can say what produced its values.

No FastAPI and no lakeFS here: the card document comes in, a plain dict goes out.
"""

import math
from dataclasses import dataclass
from typing import Callable

from app.pathogen_cards.edit import set_aside

RULES = "1"

NO_SUBTYPE = "none"           # the records without a subtype, as in GET /pathogen-cards/{qid}/evidence


@dataclass(frozen=True)
class Input:
    """A card parameter a formalism needs, as the mean of the records."""

    parameter: str
    unit: str                                # days or 1
    symbol: str
    reproduction_type: str | None = None     # reproduction_number: only records of this type


@dataclass(frozen=True)
class Rate:
    name: str
    formula: str
    value: Callable[[dict[str, float]], float]


@dataclass(frozen=True)
class Formalism:
    name: str
    description: str
    inputs: tuple[Input, ...]
    rates: tuple[Rate, ...]


R0 = Input("reproduction_number", "1", "R0", reproduction_type="basic")
D_E = Input("latent_period", "days", "D_E")
D_I = Input("infectious_period", "days", "D_I")

BETA = Rate("beta", "R0 / D_I", lambda v: v["reproduction_number"] / v["infectious_period"])
SIGMA = Rate("sigma", "1 / D_E", lambda v: 1 / v["latent_period"])
GAMMA = Rate("gamma", "1 / D_I", lambda v: 1 / v["infectious_period"])

FORMALISMS = {
    "sir": Formalism("sir", "S -> I -> R; dS = -beta S I/N, dI = beta S I/N - gamma I, dR = gamma I",
                     (R0, D_I), (BETA, GAMMA)),
    "seir": Formalism("seir", "S -> E -> I -> R; dS = -beta S I/N, dE = beta S I/N - sigma E, "
                              "dI = sigma E - gamma I, dR = gamma I",
                      (R0, D_E, D_I), (BETA, SIGMA, GAMMA)),
}


class UnknownSubtype(ValueError):
    def __init__(self, subtype: str, known: list[str]):
        super().__init__(f"unknown subtype '{subtype}'; the card has: {', '.join(known)}")
        self.known = known


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _number(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def records(document: dict) -> list[dict]:
    """The records in use: neither excluded nor superseded."""
    found = document.get("records")
    return [r for r in found if isinstance(r, dict) and not set_aside(r)] if isinstance(found, list) else []


def subtypes(document: dict) -> list[str]:
    """The subtype ids of the card, then ``none`` if records in use have no subtype."""
    found = document.get("subtypes")
    ids = [s["id"] for s in found if isinstance(s, dict) and isinstance(s.get("id"), str)] \
        if isinstance(found, list) else []
    if any(r.get("subtype") is None for r in records(document)):
        ids.append(NO_SUBTYPE)
    return ids


def subtype_names(document: dict) -> dict[str, str]:
    """The display name of each subtype id (``none``: not specified)."""
    found = document.get("subtypes")
    names = {s["id"]: s.get("name") if isinstance(s.get("name"), str) and s.get("name") else s["id"]
             for s in found if isinstance(s, dict) and isinstance(s.get("id"), str)} if isinstance(found, list) else {}
    return {**names, NO_SUBTYPE: "Not specified"}


def _value(record: dict, wanted: Input) -> tuple[float | None, list[str]]:
    """The record's mean in the unit of the input, or None and why it cannot be used."""
    problems = []
    if wanted.reproduction_type and record.get("reproduction_type") != wanted.reproduction_type:
        kind = record.get("reproduction_type") or "not stated"
        problems.append(f"reproduction_type is {kind}; only a {wanted.reproduction_type} "
                        f"reproduction number can be {wanted.symbol}")
    summary = _dict(record.get("summary"))
    mean = _number(summary.get("mean"))
    if mean is None:
        problems.append("only a median; a median is not a mean" if _number(summary.get("median")) is not None
                        else "no mean")
    unit = record.get("unit")
    if unit == wanted.unit:
        factor = 1.0
    elif unit == "%" and wanted.unit == "1":
        factor = 0.01
    else:
        problems.append(f"unit is {unit}, {wanted.unit} is needed")
        factor = None
    if mean is not None and factor is not None:
        mean *= factor
        if wanted.unit == "days" and mean <= 0:
            problems.append("a duration must be greater than 0")
        elif mean < 0:
            problems.append("the value must not be negative")
    return (None, problems) if problems else (mean, [])


def _warnings(record: dict) -> list[str]:
    """What to know about a usable record before taking it."""
    warnings = []
    if record.get("review") != "checked":
        warnings.append("not checked against its source (review: unchecked)")
    context = _dict(record.get("context"))
    missing = [name for name, present in (
        ("location", context.get("country") or context.get("region")),
        ("study dates", context.get("start_date") or context.get("end_date")),
    ) if not present]
    if missing:
        warnings.append("study context incomplete: no " + ", no ".join(missing))
    return warnings


def _input(wanted: Input, found: list[dict]) -> dict:
    candidates = []
    for record in found:
        value, problems = _value(record, wanted)
        candidates.append({"id": record.get("id"), "value": value, "usable": not problems, "problems": problems,
                           "warnings": _warnings(record) if not problems else [],
                           "data_group": record.get("data_group"), "record": record})
    usable = [c for c in candidates if c["usable"]]
    if not candidates:
        status, warnings = "missing", [f"the card has no {wanted.parameter} records for this subtype"]
    elif not usable:
        status, warnings = "invalid", [f"none of the {len(candidates)} records can be used as {wanted.symbol}"]
    elif len(usable) > 1:
        status, warnings = "ambiguous", [f"{len(usable)} records can be used; choose one (they are not averaged)"]
    else:
        status, warnings = "ready_from_evidence", []
    suggestion = usable[0] if status == "ready_from_evidence" else None
    return {"parameter": wanted.parameter, "symbol": wanted.symbol, "statistic": "mean",
            "reproduction_type": wanted.reproduction_type, "unit": wanted.unit, "status": status,
            "suggestion": suggestion["id"] if suggestion else None,
            "value": suggestion["value"] if suggestion else None,
            "warnings": warnings, "candidates": candidates}


def _shared_data(inputs: list[dict]) -> list[str]:
    """Warnings about where the suggestions come from: the same data, or different studies."""
    suggested = [(i["suggestion"], next(c["data_group"] for c in i["candidates"] if c["id"] == i["suggestion"]))
                 for i in inputs if i["suggestion"]]
    groups: dict[str, list[str]] = {}
    for record_id, group in suggested:
        groups.setdefault(group or f"record {record_id}", []).append(record_id)
    warnings = [f"{', '.join(ids)} come from the same data ({group})"
                for group, ids in groups.items() if len(ids) > 1]
    if len(groups) > 1:
        warnings.append(f"the suggestions come from {len(groups)} different studies ({', '.join(groups)})")
    return warnings


def for_subtype(document: dict, formalism: Formalism, subtype: str) -> dict:
    """The inputs of a formalism for one subtype (``none``: records without a subtype)."""
    wanted_subtype = None if subtype == NO_SUBTYPE else subtype
    of_subtype = [r for r in records(document) if r.get("subtype") == wanted_subtype]
    inputs = [_input(i, [r for r in of_subtype if r.get("parameter") == i.parameter]) for i in formalism.inputs]
    values = {i["parameter"]: i["value"] for i in inputs}
    complete = all(v is not None for v in values.values())
    rates = {}
    for rate in formalism.rates:
        try:
            rates[rate.name] = rate.value(values) if complete else None
        except ZeroDivisionError:
            rates[rate.name] = None
    used = {i.parameter for i in formalism.inputs}
    return {"subtype": subtype, "name": subtype_names(document).get(subtype, subtype), "complete": complete,
            "parameters": inputs, "derived": rates,
            "warnings": _shared_data(inputs), "unused": [r for r in of_subtype if r.get("parameter") not in used]}


def for_formalism(document: dict, name: str, subtype: str | None = None) -> dict:
    """The inputs of a formalism for each subtype of the card, or only for ``subtype``.

    Raises:
        KeyError: unknown formalism.
        UnknownSubtype: the card has no such subtype.
    """
    formalism = FORMALISMS[name]
    known = subtypes(document)
    if subtype is not None and subtype not in known:
        raise UnknownSubtype(subtype, known)
    return {**describe(formalism),
            "subtypes": [for_subtype(document, formalism, s) for s in ([subtype] if subtype else known)]}


def describe(formalism: Formalism) -> dict:
    return {"formalism": formalism.name, "rules": RULES, "description": formalism.description,
            "inputs": [{"parameter": i.parameter, "symbol": i.symbol, "statistic": "mean",
                        "reproduction_type": i.reproduction_type, "unit": i.unit} for i in formalism.inputs],
            "rates": [{"name": r.name, "formula": r.formula} for r in formalism.rates]}


def overview(document: dict) -> list[dict]:
    """Each formalism with, per subtype, which inputs are ready, missing, ambiguous or invalid."""
    result = []
    for formalism in FORMALISMS.values():
        rows = []
        for subtype in subtypes(document):
            inputs = for_subtype(document, formalism, subtype)["parameters"]
            row = {"subtype": subtype, "name": subtype_names(document).get(subtype, subtype), "complete": all(i["status"] == "ready_from_evidence" for i in inputs)}
            for status, key in (("ready_from_evidence", "ready"), ("missing", "missing"),
                                ("ambiguous", "ambiguous"), ("invalid", "invalid")):
                row[key] = [i["parameter"] for i in inputs if i["status"] == status]
            rows.append(row)
        result.append({**describe(formalism), "subtypes": rows})
    return result
