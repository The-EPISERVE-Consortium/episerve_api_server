"""Scenario cards (read only).

The list comes from the catalog, a card itself from the DOIP server. A scenario that pins a pathogen card
is checked against that card, read at the pinned commit: the checksum must match and the records it
names must fit. Scenario cards are written by hand into the lakeFS repository ``scenario-cards``.
"""

import hashlib
import json
import logging
from typing import Literal

from episerve_specs import check_scenario_pathogen_card, validate
from fastapi import APIRouter, HTTPException, Query

from app.clients import ckan as ckan_client
from app.clients import doip as doip_client
from app.schemas import ScenarioCard, ScenarioCardDocument

router = APIRouter(prefix="/scenario-cards", tags=["scenario cards"])
log = logging.getLogger(__name__)

CARD_FILE = "scenario-card.json"
PATHOGEN_CARD_FILE = "pathogen-card.json"
_VERSION = Query(None, pattern="^[0-9a-f]{64}$",
                 description="lakeFS commit to read the card at (default: the one the catalog links to)")


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _catalog() -> list[dict]:
    try:
        return ckan_client.list_scenario_cards()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"CKAN error: {e}")


def _status(document: dict) -> str:
    """The status in the document; anything but ``published`` counts as a draft."""
    return "published" if _dict(document.get("card")).get("status") == "published" else "draft"


def _read(qid: str, version: str | None) -> tuple[dict, dict, str]:
    """The catalog entry of a scenario card, its document and the commit it was read at."""
    entry = next((c for c in _catalog() if c["qid"].upper() == qid.upper()), None)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown scenario card '{qid}'")
    if entry["access"] == "restricted":
        raise HTTPException(status_code=403, detail="access to this scenario card is restricted")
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


def pinned_card_issues(document: dict) -> tuple[list[dict], bool]:
    """The issues of checking a scenario against the pathogen card it pins, and whether that card was read.

    A scenario without a card gives ``([], False)``; a card that cannot be read at the pinned commit, or
    whose checksum differs, is an error.
    """
    link = _dict(_dict(document.get("pathogen")).get("card"))
    qid, commit, sha256 = link.get("qid"), link.get("commit"), link.get("sha256")
    if not all(isinstance(v, str) for v in (qid, commit, sha256)):
        return [], False  # no card, or one the schema already reports
    try:
        content = doip_client.fetch_component(qid, PATHOGEN_CARD_FILE, version=commit)
    except Exception as e:
        return [{"severity": "error", "path": "pathogen/card", "message": f"the pathogen card could not be read: {e}"}], False
    if content is None:
        return [{"severity": "error", "path": "pathogen/card",
                 "message": f"{qid} is not in pathogen-cards at commit {commit[:12]}"}], False
    actual = hashlib.sha256(content).hexdigest()
    if actual != sha256:
        return [{"severity": "error", "path": "pathogen/card/sha256",
                 "message": f"the card at that commit has checksum {actual}"}], False
    try:
        card = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [{"severity": "error", "path": "pathogen/card", "message": "the pinned card is not JSON"}], False
    return [issue.to_dict() for issue in check_scenario_pathogen_card(document, _dict(card))], True


@router.get("", response_model=list[ScenarioCard])
def get_scenario_cards(status: Literal["published", "draft", "all"] = "published"):
    """The scenario cards in the catalog. By default only the published ones."""
    return [c for c in _catalog() if status == "all" or c["status"] == status]


@router.get("/{qid}", response_model=ScenarioCardDocument)
def get_scenario_card(qid: str, version: str | None = _VERSION):
    """One scenario card with its document and the result of validating it, including the check against
    the pathogen card it pins. Drafts are served too; see ``status``."""
    entry, document, version = _read(qid, version)
    issues = validate(document, spec="scenario-card").to_dict()["issues"]
    pinned, checked = pinned_card_issues(document)
    issues = sorted(issues + pinned, key=lambda issue: issue["severity"] != "error")
    return {**entry, "status": _status(document), "version": version, "card": document,
            "valid": not any(i["severity"] == "error" for i in issues), "issues": issues,
            "pathogen_card_checked": checked}
