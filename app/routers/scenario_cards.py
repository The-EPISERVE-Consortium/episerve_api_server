"""Scenario cards.

Reading: the list comes from the catalog, a card itself from the DOIP server. A scenario that pins a
pathogen card is checked against that card, read at the pinned commit: the checksum must match and the
records it names must fit.
Writing (needs the right ``scenario-cards``): :mod:`app.scenario_cards.actions` applies the change to the
card in the lakeFS repository ``scenario-cards``, validates it (the same checks) and commits it.
"""

import hashlib
import json
import logging
import threading
from collections import OrderedDict
from typing import Literal

from episerve_specs import check_scenario_pathogen_card, validate
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from lakefs.exceptions import LakeFSException
from urllib3.exceptions import HTTPError as Urllib3Error

from app import card_releases
from app.clients import ckan as ckan_client
from app.clients import doip as doip_client
from app.auth import optional_user, require_right
from app.config import settings
from app.pathogen_cards import edit
from app.pathogen_cards import model_parameters as pathogen_model_parameters
from app.scenario_cards import actions, store
from app.scenario_cards import model_parameters
from app.schemas import (
    CardWithdraw,
    PathogenCardReason, PathogenCardStored, ScenarioCard, ScenarioCardChange, ScenarioCardCreate,
    ScenarioCardDocument, ScenarioCardHistoryEntry, ScenarioCardModelParameters,
)
from app.users import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/scenario-cards", tags=["scenario cards"])
log = logging.getLogger(__name__)

CARD_FILE = "scenario-card.json"
PATHOGEN_CARD_FILE = "pathogen-card.json"
_VERSION = Query(None, pattern="^[0-9a-f]{64}$",
                 description="lakeFS commit to read the card at (default: the one the catalog links to)")


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


_RELEASE = Query(None, pattern=r"^([0-9]+\.[0-9]+|working)$",
                 description="the published version to read, e.g. 1.1, or 'working' for the card as it is now "
                             "(default: the latest published version; before the first one, the working state)")


def _catalog() -> list[dict]:
    try:
        return ckan_client.list_scenario_cards()
    except Exception as e:
        logger.warning("CKAN error: %s", e)
        raise HTTPException(status_code=502, detail="CKAN error")


def _require_open(qid: str, fdo: dict, user: User | None) -> None:
    """403 for a restricted card unless the user may write scenario cards; this guards the stored document, which is
    read at any version, so the card's current catalog entry counts as well as the record it was read from."""
    if user is not None and user.can("scenario-cards"):
        return
    profile = fdo.get("profile") if isinstance(fdo, dict) else None
    restricted = isinstance(profile, dict) and profile.get("accessRights") == "restricted"
    entry = next((c for c in _catalog() if c["qid"].upper() == qid.upper()), None)
    if restricted or (entry is not None and entry["access"] == "restricted"):
        raise HTTPException(status_code=403, detail="access to this scenario card is restricted")




def _commit_of(entry: dict, release: str) -> str:
    """The commit that holds a published version, or the head for ``working``."""
    try:
        if release == "working":
            return store.head()
        found = next((r for r in entry.get("releases", []) if r["version"] == release), None)
        if found is None:       # published a moment ago: the catalog follows the record with some delay
            fdo_raw = store.read_raw(entry["qid"], store.head())[0]
            found = next((r for r in card_releases.of(json.loads(fdo_raw or b"{}")) if r["version"] == release), None)
    except Exception as e:
        logger.warning("lakeFS error: %s", e)
        raise HTTPException(status_code=502, detail="lakeFS error")
    if found is None:
        raise HTTPException(status_code=404, detail=f"the card has no published version {release}")
    return found["commit"]


def _read(qid: str, version: str | None, release: str | None = None) -> tuple[dict, dict, str]:
    """The catalog entry of a scenario card, its document and the commit it was read at."""
    entry = next((c for c in _catalog() if c["qid"].upper() == qid.upper()), None)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown scenario card '{qid}'")
    if entry["access"] == "restricted":
        raise HTTPException(status_code=403, detail="access to this scenario card is restricted")
    if version and release:
        raise HTTPException(status_code=422, detail="give version (a commit) or release, not both")
    version = _commit_of(entry, release) if release else version or entry["version"] or None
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
    found = card_releases.of_content(entry.get("releases", []), version or "", content)
    entry = {**entry, "status": card_releases.status_of(found), "card_version": found["version"] if found else ""}
    return entry, document, version or ""


def _read_pinned(document: dict) -> tuple[list[dict], dict | None]:
    """The issues of checking a scenario against the pathogen card it pins, and that card's document.

    A scenario without a card gives ``([], None)``; a card that cannot be read at the pinned commit, or
    whose checksum differs, is an error and gives no document.
    """
    link = _dict(_dict(document.get("pathogen")).get("card"))
    qid, commit, sha256 = link.get("qid"), link.get("commit"), link.get("sha256")
    if not all(isinstance(v, str) for v in (qid, commit, sha256)):
        return [], None  # no card, or one the schema already reports
    try:
        content = doip_client.fetch_component(qid, PATHOGEN_CARD_FILE, version=commit)
    except Exception as e:
        return [{"severity": "error", "path": "pathogen/card", "message": f"the pathogen card could not be read: {e}"}], None
    if content is None:
        return [{"severity": "error", "path": "pathogen/card",
                 "message": f"{qid} is not in pathogen-cards at commit {commit[:12]}"}], None
    actual = hashlib.sha256(content).hexdigest()
    if actual != sha256:
        return [{"severity": "error", "path": "pathogen/card/sha256",
                 "message": f"the card at that commit has checksum {actual}"}], None
    try:
        card = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [{"severity": "error", "path": "pathogen/card", "message": "the pinned card is not JSON"}], None
    card = _dict(card)
    return [issue.to_dict() for issue in check_scenario_pathogen_card(document, card)], card


def pinned_card_issues(document: dict) -> tuple[list[dict], bool]:
    """The issues of checking a scenario against the pathogen card it pins, and whether that card was read."""
    issues, card = _read_pinned(document)
    return issues, card is not None


_RESOLVED = ("parameter", "unit", "summary", "distribution", "reproduction_type", "subtype", "context",
             "excluded_reason", "superseded_by")


def resolved_records(document: dict, card: dict | None) -> dict[str, dict]:
    """For each parameter taken from a record of the pinned card, what that record says, so that a reader sees
    the value without opening the card. Nothing is stored: the card file keeps only the record's id.

    A record that is not on the card is listed with ``found: false``; without the card the result is empty.
    """
    if card is None:
        return {}
    records = {r.get("id"): r for r in card.get("records") or [] if isinstance(r, dict)}
    resolved = {}
    for key, value in _dict(_dict(document.get("pathogen")).get("parameters")).items():
        value = _dict(value)
        if value.get("type") != "record":
            continue
        record = records.get(value.get("record"))
        if record is None:
            resolved[key] = {"record": value.get("record"), "found": False}
            continue
        resolved[key] = {"record": value.get("record"), "found": True,
                         **{k: record[k] for k in _RESOLVED if record.get(k) is not None},
                         "doi": _dict(record.get("source")).get("doi")}
    return resolved


@router.get("", response_model=list[ScenarioCard])
def get_scenario_cards(status: Literal["published", "draft", "all"] = "published"):
    """The scenario cards in the catalog. By default only the published ones."""
    return [c for c in _catalog() if status == "all" or c["status"] == status]


@router.get("/{qid}", response_model=ScenarioCardDocument)
def get_scenario_card(qid: str, version: str | None = _VERSION, release: str | None = _RELEASE):
    """One scenario card with its document and the result of validating it, including the check against
    the pathogen card it pins. Drafts are served too; see ``status``."""
    entry, document, version = _read(qid, version, release)
    issues = validate(document, spec="scenario-card").to_dict()["issues"]
    pinned, pathogen_card = _read_pinned(document)
    issues = sorted(issues + pinned + _withdrawn_pin(document), key=lambda issue: issue["severity"] != "error")
    return {**entry, "version": version, "card": document,
            "valid": not any(i["severity"] == "error" for i in issues), "issues": issues,
            "pathogen_card_checked": pathogen_card is not None,
            "resolved": resolved_records(document, pathogen_card),
            "document": document_link(entry["qid"], document, version)}


def _withdrawn_pin(document: dict) -> list[dict]:
    """A warning if the version of the pathogen card a scenario pins was withdrawn after it was pinned."""
    link = _dict(_dict(document.get("pathogen")).get("card"))
    if not link.get("version"):
        return []
    try:
        cards = ckan_client.list_pathogen_cards()
    except Exception as e:  # the scenario is still readable without this
        logger.warning("CKAN error: %s", e)
        return []
    for card in cards:
        for release in card.get("releases", []) if card["qid"] == link.get("qid") else []:
            if release["commit"] == link.get("commit") and release.get("withdrawn"):
                return [{"severity": "warning", "path": "pathogen/card",
                         "message": f"version {release['version']} of the pathogen card was withdrawn: "
                                    f"{_dict(release['withdrawn']).get('reason', '')}"}]
    return []


def document_link(qid: str, document: dict, version: str) -> dict | None:
    """The card's PDF: its title and where to read it at this version, or None when the card has none."""
    named = _dict(_dict(document.get("scenario")).get("document"))
    if not named:
        return None
    url = f"{settings.public_url}/scenario-cards/{qid.upper()}/pdf" + (f"?version={version}" if version else "")
    return {"component": named.get("component"), "title": named.get("title"), "url": url,
            "preview_url": f"{settings.public_url}/scenario-cards/{qid.upper()}/pdf/preview.png"
                           + (f"?version={version}" if version else "")}


def _read_pdf(qid: str, version: str | None) -> tuple[str, bytes, str]:
    """The PDF of a card at a version: the QID, the bytes and the version; 404 if the card has none."""
    entry, document, version = _read(qid, version)
    if not _dict(_dict(document.get("scenario")).get("document")):
        raise HTTPException(status_code=404, detail="this scenario card has no PDF")
    try:
        content = doip_client.fetch_component(entry["qid"], store.DOCUMENT_FILE, version=version or None, timeout=60)
    except Exception as e:
        logger.warning("DOIP error: %s", e)
        raise HTTPException(status_code=502, detail="DOIP error")
    if content is None:
        raise HTTPException(status_code=404, detail="the PDF is not there at this version")
    return entry["qid"].upper(), content, version


@router.get("/{qid}/model-parameters/{formalism}", response_model=ScenarioCardModelParameters)
def get_model_parameters(
    qid: str,
    formalism: str = Path(description=f"one of: {', '.join(pathogen_model_parameters.FORMALISMS)}"),
    version: str | None = _VERSION,
    release: str | None = _RELEASE,
):
    """The inputs of a formalism from the scenario and its starting state.

    Each input is the value the scenario names: a record of the pinned pathogen card (read at the pinned
    commit) or a value set by hand. ``status`` is ``ready``, ``ready_manual``, ``invalid`` (see ``problems``)
    or ``missing``; nothing is averaged or chosen. A record with only a median is used with a warning.
    ``start`` gives the population, the fraction in each state and the effectively susceptible fraction,
    and ``not_used`` what a compartmental model leaves out (age groups, vaccination, severity).
    Computed on every request; nothing is stored. Check the card's ``status``: a draft is not released.
    """
    if formalism not in pathogen_model_parameters.FORMALISMS:
        raise HTTPException(status_code=404, detail=f"unknown formalism '{formalism}'; "
                                                    f"known: {', '.join(pathogen_model_parameters.FORMALISMS)}")
    entry, document, version = _read(qid, version, release)
    _, pathogen_card = _read_pinned(document)
    result = model_parameters.for_formalism(document, pathogen_card, formalism)
    return {"qid": entry["qid"].upper(), "status": entry["status"], "card_version": entry["card_version"],
            "version": version, **result}


@router.get("/{qid}/pdf", responses={200: {"content": {"application/pdf": {}}}})
def get_scenario_pdf(qid: str = Path(pattern="^[Qq][0-9]+$", description="the card's QID"), version: str | None = _VERSION):
    """The PDF with a human readable description of the scenario, if the card has one. It is informal: written
    elsewhere and not checked against the card."""
    qid, content, _ = _read_pdf(qid, version)
    return Response(content, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{qid}-scenario-description.pdf"'})


PREVIEW_WIDTH = 600
_previews: "OrderedDict[tuple[str, str], bytes]" = OrderedDict()     # (qid, commit) -> PNG; a commit never changes
_PREVIEWS_KEPT = 64
_pdfium_lock = threading.Lock()     # PDFium is not thread-safe, and requests run in parallel threads


def render_first_page(pdf: bytes, width: int = PREVIEW_WIDTH) -> bytes:
    """The first page of a PDF as a PNG of the given width. Raises ValueError if it cannot be rendered."""
    import io

    import pypdfium2

    try:
        with _pdfium_lock:
            document = pypdfium2.PdfDocument(pdf)
            try:
                page = document[0]
                bitmap = page.render(scale=width / page.get_width())
                image = bitmap.to_pil().convert("RGB")     # a copy, so the bitmap can go
                bitmap.close()
                page.close()
            finally:
                document.close()
    except Exception as e:     # a damaged or unsupported PDF
        raise ValueError(str(e)) from e
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


@router.get("/{qid}/pdf/preview.png", responses={200: {"content": {"image/png": {}}}})
def get_scenario_pdf_preview(qid: str = Path(pattern="^[Qq][0-9]+$", description="the card's QID"),
                             version: str | None = _VERSION):
    """The first page of the card's PDF as a PNG, 600 pixels wide."""
    qid, content, version = _read_pdf(qid, version)
    key = (qid, version)
    png = _previews.get(key) if version else None
    if png is None:
        try:
            png = render_first_page(content)
        except ValueError as e:
            logger.warning("Cannot render the PDF of %s: %s", qid, e)
            raise HTTPException(status_code=422, detail="the first page of the PDF cannot be rendered")
        if version:
            _previews[key] = png
            while len(_previews) > _PREVIEWS_KEPT:
                _previews.popitem(last=False)
    return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600" if version else "no-cache"})


# --- writing (needs the right ``scenario-cards``) ---

_writer = require_right("scenario-cards")
_QID = Path(pattern="^[Qq][0-9]+$", description="the card's QID")
_DRY_RUN = Query(False, description="apply and validate, but write nothing; the answer contains the card")
_BASE = Query(None, pattern="^[0-9a-f]{64}$",
              description="the version the change was prepared from: refuse it if the card changed since then")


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
        log.exception("scenario card request failed")
        raise HTTPException(status_code=500, detail="Internal error; see the server log.")


@router.post("", response_model=ScenarioCardChange, status_code=201)
def create_scenario_card(request: ScenarioCardCreate, dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Create a scenario card as a draft. The QID comes from ``scenario-card-<scenario.id>``; the card is
    checked against the spec and against the pathogen card it pins."""
    return _run(lambda: actions.create(user, request.display_name, request.description, request.license,
                                       request.card, dry_run=dry_run))


@router.patch("/{qid}", response_model=ScenarioCardChange)
def update_scenario_card(qid: str = _QID, fields: dict = Body(..., examples=[{"description": "…"}]),
                         base: str | None = _BASE, dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Change display_name, description or license of the catalog entry."""
    return _run(lambda: actions.change(qid, user, lambda c, f: actions.update_header(f, fields),
                                       base=base, dry_run=dry_run))


@router.get("/{qid}/document", response_model=PathogenCardStored)
def get_scenario_document(qid: str = _QID, version: str | None = Query(
        None, pattern="^[0-9a-f]{64}$", description="lakeFS commit (default: the newest)"),
        user: User | None = Depends(optional_user)):
    """The card and its metadata record as stored, by default at the newest version (which the catalog may
    not show yet). Use it to edit a card: change the card, then PUT it with ``base`` = ``version``."""
    document = _run(lambda: actions.document(qid, version))
    _require_open(qid, document["fdo"], user)
    return document


@router.put("/{qid}/document", response_model=ScenarioCardChange)
def replace_scenario_card(qid: str = _QID, card: dict = Body(..., description="the whole edited card"),
                          base: str = Query(..., pattern="^[0-9a-f]{64}$",
                                            description="the version the card was downloaded at"),
                          dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Replace the card by an edited copy. scenario.id cannot change; status and version are set by the server."""
    return _run(lambda: actions.change(qid, user, lambda c, f: actions.replace(c, f, card), base=base,
                                       dry_run=dry_run))


@router.post("/{qid}/publish", response_model=ScenarioCardChange)
def publish_scenario_card(qid: str = _QID, bump: Literal["minor", "major"] = Query(
        "minor", description="1.0 -> 1.1 (minor) or 2.0 (major); the first version is 1.0"),
        dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Publish the scenario as it is now as its next version. The author decides; there is no review. If it pins a
    pathogen card, the pin must name a published version of that card that is not withdrawn."""
    return _run(lambda: actions.publish(qid, user, bump, dry_run=dry_run))


@router.post("/{qid}/withdraw", response_model=ScenarioCardChange)
def withdraw_scenario_card(request: CardWithdraw, qid: str = _QID, dry_run: bool = _DRY_RUN,
                           user: User = Depends(_writer)):
    """Withdraw one published version: it stays readable and is marked as not to be used, with the reason. This
    cannot be undone. The card and its other versions are not touched."""
    return _run(lambda: actions.withdraw(qid, user, request.version, request.reason, dry_run=dry_run))


@router.get("/{qid}/history", response_model=list[ScenarioCardHistoryEntry])
def get_scenario_history(qid: str = _QID, user: User = Depends(_writer)):
    """Who changed the card, when and in which version; newest first."""
    return _run(lambda: actions.history(qid))


@router.put("/{qid}/pdf", response_model=ScenarioCardChange)
async def put_scenario_pdf(request: Request, qid: str = _QID,
                           title: str | None = Query(None, description="what the document is called (default: keep the old title)"),
                           base: str | None = _BASE, dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Attach a PDF to the card, or replace the one there. The body is the PDF itself (``application/pdf``, at
    most 20 MiB). It is a human readable description written elsewhere: informal, it can drift away from the card
    and the author is responsible for keeping them in step. The card names it in ``scenario.document``."""
    data = await request.body()
    return await run_in_threadpool(lambda: _run(lambda: actions.change(
        qid, user, lambda c, f: actions.attach_document(c, f, data, title), base=base, dry_run=dry_run)))


@router.delete("/{qid}/pdf", response_model=ScenarioCardChange)
def delete_scenario_pdf(qid: str = _QID, base: str | None = _BASE, dry_run: bool = _DRY_RUN,
                        user: User = Depends(_writer)):
    """Remove the PDF from the card (older versions of the card keep theirs)."""
    return _run(lambda: actions.change(qid, user, lambda c, f: actions.remove_document(c, f), base=base,
                                       dry_run=dry_run))
