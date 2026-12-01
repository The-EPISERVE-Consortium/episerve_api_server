"""Pathogen cards: the list comes from the catalog, a card itself from the DOIP server."""

import json
from typing import Literal

from episerve_specs import load_schema, validate
from fastapi import APIRouter, HTTPException, Query

from app.clients import ckan as ckan_client
from app.clients import doip as doip_client
from app.schemas import PathogenCard, PathogenCardDocument, PathogenCardEvidence

router = APIRouter(prefix="/pathogen-cards", tags=["pathogen cards"])

CARD_FILE = "pathogen-card.json"
_VERSION = Query(None, pattern="^[0-9a-f]{64}$",
                 description="lakeFS commit to read the card at (default: the one the catalog links to)")
Parameter = Literal[tuple(load_schema("pathogen-card", "1")["$defs"]["record"]["properties"]["parameter"]["enum"])]


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _catalog() -> list[dict]:
    try:
        return ckan_client.list_pathogen_cards()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"CKAN error: {e}")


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
        raise HTTPException(status_code=502, detail=f"DOIP error: {e}")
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
            "valid": result["valid"], "issues": result["issues"]}


@router.get("/{qid}/evidence", response_model=PathogenCardEvidence)
def get_evidence(
    qid: str,
    parameter: Parameter | None = None,
    subtype: str | None = Query(None, description="a subtype id of the card, or 'none' for records without one"),
    include_excluded: bool = Query(False, description="also return records marked as not to be used"),
    version: str | None = _VERSION,
):
    """The estimates of a card, each with its source. Check ``status``: a draft has not been reviewed."""
    _, document, version = _read(qid, version)
    records = document.get("records")
    records = [r for r in records if isinstance(r, dict)] if isinstance(records, list) else []
    if not include_excluded:
        records = [r for r in records if not r.get("excluded_reason")]
    if parameter:
        records = [r for r in records if r.get("parameter") == parameter]
    if subtype:
        wanted = None if subtype == "none" else subtype
        records = [r for r in records if r.get("subtype") == wanted]
    card_version = _dict(document.get("card")).get("card_version")
    return {"qid": qid.upper(), "status": _status(document),
            "card_version": card_version if isinstance(card_version, str) else "",
            "version": version, "records": records}
