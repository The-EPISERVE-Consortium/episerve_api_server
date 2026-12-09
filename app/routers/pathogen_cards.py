"""Pathogen cards.

Reading: the list comes from the catalog, a card itself from the DOIP server.
Writing (needs the right ``pathogen-cards``): the changes are applied to the card in lakeFS by
:mod:`app.pathogen_cards.actions`, which enforces the review rules, validates and commits.
"""

import json
import logging
from typing import Literal

from episerve_specs import PATHOGEN_CARD_CATEGORIES, load_schema, parameter_category, validate
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query
from lakefs.exceptions import LakeFSException
from urllib3.exceptions import HTTPError as Urllib3Error

from app.clients import ckan as ckan_client
from app.clients import doip as doip_client
from app.auth import optional_user, require_right
from app.pathogen_cards import actions, edit, model_parameters, store
from app.publications import actions as publication_actions
from app.schemas import (
    PathogenCard, PathogenCardChange, PathogenCardCreate, PathogenCardDocument, PathogenCardEvidence,
    PathogenCardHistoryEntry, PathogenCardModelOverview, PathogenCardModelParameters, PathogenCardReason, PathogenCardSupersede, PathogenCardStored, PathogenCardReview, PathogenCardSubtype, PathogenCardSubtypeName,
)
from app.users import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/pathogen-cards", tags=["pathogen cards"])
log = logging.getLogger(__name__)

CARD_FILE = "pathogen-card.json"
_VERSION = Query(None, pattern="^[0-9a-f]{64}$",
                 description="lakeFS commit to read the card at (default: the one the catalog links to)")
Parameter = Literal[tuple(load_schema("pathogen-card", "1")["$defs"]["record"]["properties"]["parameter"]["enum"])]


Category = Literal[tuple(c[0] for c in PATHOGEN_CARD_CATEGORIES)]
CATEGORIES = [{"id": c, "label": label, "grepi_class": grepi, "parameters": list(names)}
              for c, label, grepi, names in PATHOGEN_CARD_CATEGORIES]

Population = Literal[tuple(p for p in load_schema("pathogen-card", "1")["$defs"]["context"]["properties"]
                            ["population"]["enum"] if p)]


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _in_age_group(context: dict, age: float) -> bool:
    """A record with an age group (age_min and/or age_max) that contains the age.

    ``age_max`` is inclusive in years: the group 0-4 holds everyone before their fifth birthday,
    so 4.5 is in it. A fractional bound (0.5 for six months) is taken as it is.
    """
    lower, upper = _number(context.get("age_min")), _number(context.get("age_max"))
    if lower is None and upper is None:
        return False
    if upper is not None and upper.is_integer():
        return (lower is None or lower <= age) and age < upper + 1
    return (lower is None or lower <= age) and (upper is None or age <= upper)


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _catalog() -> list[dict]:
    try:
        return ckan_client.list_pathogen_cards()
    except Exception as e:
        logger.warning("CKAN error: %s", e)
        raise HTTPException(status_code=502, detail="CKAN error")


def _require_open(qid: str, fdo: dict, user: User | None) -> None:
    """403 for a restricted card unless the user may write pathogen cards; this guards the stored document, which is
    read at any version, so the card's current catalog entry counts as well as the record it was read from."""
    if user is not None and user.can("pathogen-cards"):
        return
    profile = fdo.get("profile") if isinstance(fdo, dict) else None
    restricted = isinstance(profile, dict) and profile.get("accessRights") == "restricted"
    entry = next((c for c in _catalog() if c["qid"].upper() == qid.upper()), None)
    if restricted or (entry is not None and entry["access"] == "restricted"):
        raise HTTPException(status_code=403, detail="access to this pathogen card is restricted")


def _read(qid: str, version: str | None) -> tuple[dict, dict, str]:
    """The catalog entry of a card, its document and the commit it was read at."""
    entry = next((c for c in _catalog() if c["qid"].upper() == qid.upper()), None)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown pathogen card '{qid}'")
    if entry["access"] == "restricted":
        raise HTTPException(status_code=403, detail="access to this pathogen card is restricted")
    version = version or entry["version"] or None
    try:
        content = doip_client.fetch_component(entry["qid"], CARD_FILE, version=version)
    except Exception as e:
        logger.warning("DOIP error: %s", e)
        raise HTTPException(status_code=502, detail="DOIP error")
    if content is None:
        raise HTTPException(status_code=404, detail="the card is not there at this version")
    try:
        document = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        document = None
    if not isinstance(document, dict):
        raise HTTPException(status_code=502, detail="the card is not a JSON object")
    return entry, document, version or ""


def _status(document: dict) -> str:
    """The status in the document; anything but ``published`` counts as a draft."""
    return "published" if _dict(document.get("card")).get("status") == "published" else "draft"


@router.get("", response_model=list[PathogenCard])
def get_pathogen_cards(status: Literal["published", "draft", "all"] = "published"):
    """The pathogen cards in the catalog. By default only the published (reviewed) ones."""
    return [c for c in _catalog() if status == "all" or c["status"] == status]


@router.get("/{qid}", response_model=PathogenCardDocument)
def get_pathogen_card(qid: str, version: str | None = _VERSION):
    """One card with its document and the result of validating it. Drafts are served too; see ``status``."""
    entry, document, version = _read(qid, version)
    result = validate(document, spec="pathogen-card").to_dict()
    return {**entry, "status": _status(document), "version": version, "card": document,
            "valid": result["valid"], "issues": result["issues"], "categories": CATEGORIES}


@router.get("/{qid}/evidence", response_model=PathogenCardEvidence)
def get_evidence(
    qid: str,
    parameter: Parameter | None = None,
    category: Category | None = Query(None, description="only records of parameters of this category"),
    subtype: str | None = Query(None, description="a subtype id of the card, or 'none' for records without one"),
    age: float | None = Query(None, ge=0, description="only records of an age group that contains this age (years)"),
    sex: Literal["female", "male"] | None = Query(None, description="only records about this sex"),
    population: Population | None = Query(None, description="only records about this clinical group, e.g. icu"),
    include_excluded: bool = Query(False, description="also return records that are not used (excluded or superseded)"),
    version: str | None = _VERSION,
):
    """The estimates of a card, each with its source. Check ``status``: a draft has not been reviewed."""
    _, document, version = _read(qid, version)
    records = document.get("records")
    records = [r for r in records if isinstance(r, dict)] if isinstance(records, list) else []
    if not include_excluded:
        records = [r for r in records if not edit.set_aside(r)]
    if parameter:
        records = [r for r in records if r.get("parameter") == parameter]
    if category:
        records = [r for r in records if parameter_category(r.get("parameter")) == category]
    if subtype:
        wanted = None if subtype == "none" else subtype
        records = [r for r in records if r.get("subtype") == wanted]
    if age is not None:
        records = [r for r in records if _in_age_group(_dict(r.get("context")), age)]
    if sex:
        records = [r for r in records if _dict(r.get("context")).get("sex") == sex]
    if population:
        records = [r for r in records if _dict(r.get("context")).get("population") == population]
    card_version = _dict(document.get("card")).get("card_version")
    return {"qid": qid.upper(), "status": _status(document),
            "card_version": card_version if isinstance(card_version, str) else "",
            "version": version, "records": records, "categories": CATEGORIES}


def _card_at(qid: str, document: dict, version: str) -> dict:
    card_version = _dict(document.get("card")).get("card_version")
    return {"qid": qid.upper(), "status": _status(document),
            "card_version": card_version if isinstance(card_version, str) else "", "version": version}


@router.get("/{qid}/model-parameters", response_model=PathogenCardModelOverview)
def get_model_parameter_overview(qid: str, version: str | None = _VERSION):
    """Which models the card can feed: each formalism, the inputs it needs and, per subtype, which are ready.

    Computed from the card at ``version`` on every request; nothing is stored.
    """
    _, document, version = _read(qid, version)
    formalisms = [{**f, "url": f"/pathogen-cards/{qid.upper()}/model-parameters/{f['formalism']}"}
                  for f in model_parameters.overview(document)]
    return {**_card_at(qid, document, version), "formalisms": formalisms}


@router.get("/{qid}/model-parameters/{formalism}", response_model=PathogenCardModelParameters)
def get_model_parameters(
    qid: str,
    formalism: str = Path(description=f"one of: {', '.join(model_parameters.FORMALISMS)}"),
    subtype: str | None = Query(None, description="a subtype id of the card, or 'none' for records without one; "
                                                  "default: every subtype"),
    version: str | None = _VERSION,
):
    """The inputs of a formalism from the card: per subtype and input, the records that could fill it,
    its status, a suggestion when exactly one record can, warnings, and the rates derived from the
    suggestions. Nothing is averaged or chosen when there is a choice. Check ``status``: a draft has
    not been reviewed; ``rules`` is the version of the selection rules.
    """
    if formalism not in model_parameters.FORMALISMS:
        raise HTTPException(status_code=404, detail=f"unknown formalism '{formalism}'; "
                                                    f"known: {', '.join(model_parameters.FORMALISMS)}")
    _, document, version = _read(qid, version)
    try:
        result = model_parameters.for_formalism(document, formalism, subtype)
    except model_parameters.UnknownSubtype as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {**_card_at(qid, document, version), **result}


# --- writing ---

_writer = require_right("pathogen-cards")
_QID = Path(pattern="^[Qq][0-9]+$", description="the card's QID")
_DRY_RUN = Query(False, description="apply and validate, but write nothing; the answer contains the card")
_BASE = Query(None, pattern="^[0-9a-f]{64}$",
              description="the version the change was prepared from: refuse it if the card (or the named record) "
                          "changed since then")


def _run(call):
    """Map the errors of a change to HTTP answers; nothing was written when one is raised."""
    try:
        return call()
    except edit.NotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except (edit.Conflict, store.Pending) as e:
        raise HTTPException(status_code=409, detail=str(e))
    except actions.Invalid as e:
        raise HTTPException(status_code=422, detail={"message": str(e), "issues": e.issues})
    except edit.EditError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except HTTPException:
        raise
    except (LakeFSException, Urllib3Error, OSError) as e:      # lakeFS refused or cannot be reached
        logger.warning("lakeFS error: %s", e)
        raise HTTPException(status_code=502, detail="lakeFS error")
    except Exception:
        log.exception("pathogen card request failed")
        raise HTTPException(status_code=500, detail="Internal error; see the server log.")


@router.post("", response_model=PathogenCardChange, status_code=201)
def create_pathogen_card(request: PathogenCardCreate, dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Create a card as a draft. The QID comes from ``name``; every record is numbered and unchecked."""
    return _run(lambda: actions.create(user, request.name, request.display_name, request.description,
                                       request.license, request.card, dry_run=dry_run))


@router.patch("/{qid}", response_model=PathogenCardChange)
def update_pathogen_card(qid: str = _QID, fields: dict = Body(..., examples=[{"notes": "…"}]),
                         base: str | None = _BASE, dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Change pathogen, diseases or notes of the card, or display_name, description or license of its entry."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.update_header(c, f, fields),
                                       base=base, dry_run=dry_run))


@router.post("/{qid}/subtypes", response_model=PathogenCardChange)
def add_subtype(request: PathogenCardSubtype, qid: str = _QID, dry_run: bool = _DRY_RUN,
                user: User = Depends(_writer)):
    """Declare a subtype records can name."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.add_subtype(c, request.id, request.name),
                                       scope=[], dry_run=dry_run))


@router.patch("/{qid}/subtypes/{subtype_id}", response_model=PathogenCardChange)
def rename_subtype(request: PathogenCardSubtypeName, qid: str = _QID, subtype_id: str = Path(...),
                   dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Change the name of a subtype; its id never changes."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.rename_subtype(c, subtype_id, request.name),
                                       scope=[], dry_run=dry_run))


@router.delete("/{qid}/subtypes/{subtype_id}", response_model=PathogenCardChange)
def remove_subtype(qid: str = _QID, subtype_id: str = Path(...), dry_run: bool = _DRY_RUN,
                   user: User = Depends(_writer)):
    """Remove a subtype that no record uses."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.remove_subtype(c, subtype_id),
                                       scope=[], dry_run=dry_run))


@router.post("/{qid}/records", response_model=PathogenCardChange)
def add_records(qid: str = _QID, records: dict | list = Body(..., description="one record or a list of records"),
                from_publication: str | None = Query(
                    None, description="a publication in the catalog, by QID or DOI: its doi, year and title become the "
                    "`source` of every record added (replacing any source in the request). The publication must exist."),
                dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Add records. The server gives them the next free ids and sets them to unchecked."""
    def operation(c, f):
        wanted = records
        if from_publication:
            wanted = publication_actions.with_source(records, publication_actions.source_of(from_publication))
        return edit.add_records(c, wanted)
    return _run(lambda: actions.change(qid, user, operation, scope=[], dry_run=dry_run))


@router.patch("/{qid}/records/{record_id}", response_model=PathogenCardChange)
def update_record(qid: str = _QID, record_id: str = Path(...),
                  patch: dict = Body(..., description="JSON merge patch (RFC 7386); null removes a field"),
                  base: str | None = _BASE, dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Change fields of one record. A record whose content changed becomes unchecked."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.update_record(c, record_id, patch),
                                       base=base, scope=[record_id], dry_run=dry_run))


@router.post("/{qid}/records/{record_id}/exclude", response_model=PathogenCardChange)
def exclude_record(request: PathogenCardReason, qid: str = _QID, record_id: str = Path(...),
                   dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Mark a record as not to be used, with the reason. Records are never deleted."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.exclude(c, record_id, request.reason),
                                       scope=[], dry_run=dry_run))


@router.post("/{qid}/records/{record_id}/supersede", response_model=PathogenCardChange)
def supersede_record(request: PathogenCardSupersede, qid: str = _QID, record_id: str = Path(...),
                     dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Mark a record as replaced by another record (``by``) with the same estimate from the same data, e.g. a
    preprint by its journal paper. The record stays in the card but is not used. Records are never deleted."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.supersede(c, record_id, request.by),
                                       scope=[], dry_run=dry_run))


@router.post("/{qid}/records/{record_id}/include", response_model=PathogenCardChange)
def include_record(qid: str = _QID, record_id: str = Path(...), dry_run: bool = _DRY_RUN,
                   user: User = Depends(_writer)):
    """Use an excluded or superseded record again; it becomes unchecked."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.include(c, record_id),
                                       scope=[], dry_run=dry_run))


@router.post("/{qid}/review", response_model=PathogenCardChange)
def review_records(request: PathogenCardReview, qid: str = _QID, base: str | None = _BASE,
                   dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Mark records as checked (compared with their source) or unchecked."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.review(c, request.records, request.result),
                                       base=base, scope=request.records, dry_run=dry_run))


@router.post("/{qid}/publish", response_model=PathogenCardChange)
def publish_card(qid: str = _QID, dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Release the card for use. Refused while a record in use (not excluded or superseded) is unchecked."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.publish(c), scope=[], dry_run=dry_run))


@router.post("/{qid}/withdraw", response_model=PathogenCardChange)
def withdraw_card(request: PathogenCardReason, qid: str = _QID, dry_run: bool = _DRY_RUN,
                  user: User = Depends(_writer)):
    """Set a published card back to draft; the reason goes into the history."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.withdraw(c, request.reason),
                                       scope=[], dry_run=dry_run))


@router.get("/{qid}/document", response_model=PathogenCardStored)
def get_document(qid: str = _QID, version: str | None = Query(None, pattern="^[0-9a-f]{64}$",
                                                              description="lakeFS commit (default: the newest)"),
        user: User | None = Depends(optional_user)):
    """The card and its metadata record as stored, by default at the newest version (which the catalog may
    not show yet). Use it to edit a card: change the card, then PUT it with ``base`` = ``version``."""
    document = _run(lambda: actions.document(qid, version))
    _require_open(qid, document["fdo"], user)
    return document


@router.put("/{qid}/document", response_model=PathogenCardChange)
def replace_card(qid: str = _QID, card: dict = Body(..., description="the whole edited card"),
                 base: str = Query(..., pattern="^[0-9a-f]{64}$", description="the version the card was downloaded at"),
                 dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Replace the card by an edited copy. Compared with the stored card record by record: new records are
    numbered, changed ones become unchecked, missing ones are refused; status and version are set by the server."""
    return _run(lambda: actions.change(qid, user, lambda c, f: edit.replace(c, card),
                                       base=base, scope="card", dry_run=dry_run))


@router.get("/{qid}/history", response_model=list[PathogenCardHistoryEntry])
def get_history(qid: str = _QID, record: str | None = Query(None, description="only changes of this record"),
                user: User = Depends(_writer)):
    """Who changed the card (or one record), when and in which version; newest first."""
    return _run(lambda: actions.history(qid, record))
