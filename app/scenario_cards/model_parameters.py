"""Model parameters from a scenario card: the inputs of a compartmental model and the starting state.

The counterpart of :mod:`app.pathogen_cards.model_parameters`. A pathogen card holds many estimates and
the user has to choose; a scenario card has already chosen: each parameter is one record of the pinned
pathogen card or one value set by hand. So there is no ``ambiguous`` status: an input is ``ready`` (a
record), ``ready_manual`` (set by hand), ``invalid`` (it cannot be used, with the reasons) or ``missing``.

The rules for turning a value into an input are those of the pathogen card (unit, type of the
reproduction number, duration above 0). One rule differs: a record with only a median is used as the
value, with a warning, because the author of the scenario picked that record on purpose.

Besides the inputs, :func:`start` gives the starting state: the population, the fractions in each
state and, from vaccination or protection, the fraction that is effectively susceptible. A compartmental
model without a protected state cannot use the vaccination itself; ``not_used`` names what it leaves out.

No FastAPI and no lakeFS here: the scenario document and the pinned pathogen card come in, a plain dict
goes out. ``RULES`` names the version of these rules and goes up whenever one changes.
"""

from app.pathogen_cards import model_parameters as mp
from app.pathogen_cards.edit import set_aside

RULES = "1"

READY = "ready"
READY_MANUAL = "ready_manual"
INVALID = "invalid"
MISSING = "missing"

_STATES = ("exposed", "infectious", "recovered", "hospitalised", "dead")


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _use(record: dict, wanted: mp.Input) -> tuple[float | None, list[str], list[str]]:
    """The value of a record in the unit of the input, why it cannot be used, and what to know about it."""
    summary = _dict(record.get("summary"))
    warnings = []
    if mp._number(summary.get("mean")) is None and mp._number(summary.get("median")) is not None:
        record = {**record, "summary": {**summary, "mean": summary["median"]}}
        warnings.append("the record gives only a median; it is used as the value")
    value, problems = mp._value(record, wanted)
    return (value, problems, warnings if value is not None else [])


def _source_of(entry: dict, record: dict | None) -> dict:
    if entry.get("type") == "record":
        source = {"type": "record", "record": entry.get("record")}
        doi = _dict(_dict(record).get("source")).get("doi")
        return {**source, "doi": doi} if doi else source
    return {"type": "manual", "text": entry.get("source")}


def _parameter(wanted: mp.Input, entry: dict | None, pinned: dict[str, dict] | None) -> dict:
    """One input: the scenario's value for it, resolved against the pinned pathogen card when it is a record."""
    out = {"parameter": wanted.parameter, "symbol": wanted.symbol, "statistic": "mean",
           "reproduction_type": wanted.reproduction_type, "unit": wanted.unit,
           "status": MISSING, "value": None, "source": None, "problems": [], "warnings": []}
    if not entry:
        out["problems"] = [f"the scenario has no {wanted.parameter}"]
        return out
    out["source"] = _source_of(entry, None)
    if entry.get("type") == "record":
        record_id = entry.get("record")
        if pinned is None:
            return {**out, "status": INVALID, "problems": ["the pinned pathogen card could not be read"]}
        record = pinned.get(record_id)
        if record is None:
            return {**out, "status": INVALID, "problems": [f"record {record_id} is not on the pinned pathogen card"]}
        out["source"] = _source_of(entry, record)
        if record.get("parameter") != wanted.parameter:
            return {**out, "status": INVALID,
                    "problems": [f"record {record_id} is a {record.get('parameter')}, not a {wanted.parameter}"]}
        if set_aside(record):
            reason = record.get("excluded_reason") or f"superseded by {record.get('superseded_by')}"
            return {**out, "status": INVALID, "problems": [f"record {record_id} is not in use on the pinned card: {reason}"]}
        value, problems, warnings = _use(record, wanted)
        if value is None:
            return {**out, "status": INVALID, "problems": problems}
        return {**out, "status": READY, "value": value, "warnings": warnings + mp._warnings(record)}
    # set by hand
    value, problems, warnings = _use(entry, wanted)
    if value is None:
        return {**out, "status": INVALID, "problems": problems}
    text = entry.get("source")
    if isinstance(text, str) and text.lstrip().lower().startswith("assumption"):
        warnings = warnings + ["an assumption, not an estimate"]
    return {**out, "status": READY_MANUAL, "value": value, "warnings": warnings}


# --- the starting state ---

def _groups(population: dict) -> list[float]:
    """The share of each age group, or [1.0] without age groups."""
    shares = population.get("age_shares")
    if isinstance(population.get("age_groups"), list) and isinstance(shares, list) \
            and all(mp._number(s) is not None for s in shares) and shares:
        return [float(s) for s in shares]
    return [1.0]


def _per_group(value, n: int) -> list[float] | None:
    """A fraction given as one number or one per group, as a list of n numbers; None if it is neither."""
    if mp._number(value) is not None:
        return [float(value)] * n
    if isinstance(value, list) and len(value) == n and all(mp._number(v) is not None for v in value):
        return [float(v) for v in value]
    return None


def _overall(shares: list[float], by_group: list[float]) -> float:
    return sum(s * v for s, v in zip(shares, by_group))


def _vaccination(population: dict, shares: list[float], protected: list[float] | None, basis: str | None, n: int):
    """The protection as one vaccinated share with one effectiveness against infection, or None.

    For a model with a vaccine (a random ``coverage`` share is vaccinated and ``efficacy`` of them are fully
    protected). One vaccination level gives its own coverage and effectiveness, weighted by the age shares.
    With several levels, or protection given directly, the overall protected share is the coverage and the
    efficacy is 1: the same number of protected people, so the same ``effective_susceptible``.
    """
    if not protected or _overall(shares, protected) <= 0.0:
        return None
    overall = _overall(shares, protected)
    levels = _dict(population.get("vaccination")).get("status")
    if basis != "population.protection.infection" and isinstance(levels, list) and len(levels) == 1:
        coverage = _per_group(_dict(levels[0]).get("coverage"), n)
        if coverage is not None and _overall(shares, coverage) > 0.0:
            share = _overall(shares, coverage)
            return {"coverage": share, "efficacy": min(1.0, overall / share), "basis": basis}
    return {"coverage": min(1.0, overall), "efficacy": 1.0, "basis": basis}


def start(document: dict) -> dict:
    """The starting state of a scenario: population, state fractions and the effectively susceptible fraction.

    ``effective_susceptible`` is the share of the population that is neither in a state other than
    susceptible nor protected against infection, taking the protection of the susceptible as all or
    nothing: ``(1 - protected)``. Protection is ``population.protection.infection`` when the card gives it,
    otherwise the coverage times the effectiveness against infection of each vaccination level.
    """
    population = _dict(document.get("population"))
    shares = _groups(population)
    n = len(shares)
    initial = _dict(population.get("initial"))
    fractions = {s: _per_group(initial.get(s), n) for s in _STATES if s in initial}
    in_state = [sum(f[g] for f in fractions.values() if f is not None) for g in range(n)]
    protection = _dict(population.get("protection"))
    protected, basis = None, None
    given = _per_group(protection.get("infection"), n)
    if given is not None:
        protected, basis = given, "population.protection.infection"
    else:
        levels = _dict(population.get("vaccination")).get("status")
        if isinstance(levels, list) and levels:
            protected = [0.0] * n
            for level in levels:
                coverage = _per_group(_dict(level).get("coverage"), n)
                effectiveness = _per_group(_dict(_dict(level).get("effectiveness")).get("infection"), n)
                if coverage is None or effectiveness is None:
                    protected = None
                    break
                protected = [p + c * e for p, c, e in zip(protected, coverage, effectiveness)]
            basis = "vaccination coverage x effectiveness against infection" if protected is not None else None
    vaccination = _vaccination(population, shares, protected, basis, n)
    susceptible = [max(0.0, 1.0 - in_state[g]) for g in range(n)]
    effective = [susceptible[g] * (1.0 - (protected[g] if protected else 0.0)) for g in range(n)]
    not_used = []
    if n > 1:
        not_used.append("age groups: one group is simulated")
    if protected:
        not_used.append("vaccination and protection: only as one vaccinated share with one effectiveness "
                        "(vaccination); effective_susceptible is the share of the population that can be infected")
    if _dict(document.get("pathogen")).get("parameters", {}).keys() & {
            "hospitalisation_risk", "icu_risk", "case_fatality_risk", "hospital_length_of_stay"}:
        not_used.append("severity and hospital stay: the model has no hospital compartment")
    count = population.get("count")
    return {"population": count if isinstance(count, int) and not isinstance(count, bool) else None,
            "age_groups": n if n > 1 else None,
            "initial": {s: _overall(shares, f) for s, f in fractions.items() if f is not None},
            "effective_susceptible": _overall(shares, effective),
            "effective_susceptible_basis": basis or "no vaccination or protection: everyone not in a state is susceptible",
            "vaccination": vaccination,
            "not_used": not_used}


def for_formalism(document: dict, pinned_card: dict | None, name: str) -> dict:
    """The inputs of a formalism and the starting state of one scenario.

    Raises:
        KeyError: unknown formalism.
    """
    formalism = mp.FORMALISMS[name]
    pathogen = _dict(document.get("pathogen"))
    wanted = _dict(pathogen.get("parameters"))
    pinned = None
    if isinstance(pinned_card, dict):
        pinned = {r.get("id"): r for r in pinned_card.get("records") or [] if isinstance(r, dict)}
    parameters = [_parameter(i, wanted.get(i.parameter), pinned) for i in formalism.inputs]
    values = {p["parameter"]: p["value"] for p in parameters}
    complete = all(v is not None for v in values.values())
    derived = {}
    for rate in formalism.rates:
        try:
            derived[rate.name] = rate.value(values) if complete else None
        except ZeroDivisionError:
            derived[rate.name] = None
    link = _dict(pathogen.get("card"))
    warnings = []
    if link and not link.get("version"):
        warnings.append("the scenario pins a state of the pathogen card that is not a published version")
    if not link and any(_dict(v).get("type") == "record" for v in wanted.values()):
        warnings.append("the scenario names records but pins no pathogen card")
    return {**mp.describe(formalism), "rules": RULES,
            "pathogen_card": {k: link[k] for k in ("qid", "version", "commit") if link.get(k)} or None,
            "subtype": pathogen.get("subtype"), "complete": complete, "parameters": parameters,
            "derived": derived, "warnings": warnings, "start": start(document)}
