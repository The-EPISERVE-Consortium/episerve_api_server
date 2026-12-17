"""Publications: bibliographic metadata with keywords from a controlled vocabulary.

Reading: the list comes from the catalog, a record itself from lakeFS (it is held by the profile of the
publication's FDO, spec 0.25.0).
Writing (needs the right ``publications``): :mod:`app.publications.actions` applies the change to the
record in the lakeFS repository ``publications``, validates it and commits it. A publication is added
from a hand-made file or from a DOI (the metadata comes from Crossref).
"""

import json
import logging

from episerve_specs import keyword_vocabulary, publication_record, validate
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query
from lakefs.exceptions import LakeFSException
from urllib3.exceptions import HTTPError as Urllib3Error

from app.auth import optional_user, require_right
from app.clients import ckan as ckan_client
from app.pathogen_cards import edit
from app.publications import actions, doi, store
from app.schemas import (
    Keyword, Publication, PublicationChange, PublicationCreate, PublicationDocument, PublicationHistoryEntry,
    PublicationImport, PublicationKeywords,
)
from app.users import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/publications", tags=["publications"])
log = logging.getLogger(__name__)

_VERSION = Query(None, pattern="^[0-9a-f]{64}$",
                 description="lakeFS commit to read the publication at (default: the one the catalog links to)")


def _catalog() -> list[dict]:
    try:
        return ckan_client.list_publications()
    except Exception as e:
        logger.warning("CKAN error: %s", e)
        raise HTTPException(status_code=502, detail="CKAN error")


def _vocabulary() -> list[dict]:
    return [{"id": k, "label": t["label"], "synonyms": t.get("synonyms", []), "broader": t.get("broader")}
            for k, t in keyword_vocabulary().items()]


def _with_narrower(keyword: str) -> set[str]:
    """The keyword and every term below it (terms whose ``broader`` chain leads to it)."""
    terms = keyword_vocabulary()
    found = {keyword}
    changed = True
    while changed:
        changed = False
        for term_id, term in terms.items():
            if term_id not in found and term.get("broader") in found:
                found.add(term_id)
                changed = True
    return found


def _read(qid: str, version: str | None) -> tuple[dict, dict, str]:
    """The catalog entry of a publication, its record and the commit it was read at."""
    entry = next((p for p in _catalog() if p["qid"].upper() == qid.upper()), None)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown publication '{qid}'")
    if entry["access"] == "restricted":
        raise HTTPException(status_code=403, detail="access to this publication is restricted")
    try:
        version = version or entry["version"] or store.head()
        content = store.read_raw(entry["qid"].upper(), version)
    except Exception as e:
        logger.warning("lakeFS error: %s", e)
        raise HTTPException(status_code=502, detail="lakeFS error")
    if content is None:
        raise HTTPException(status_code=404, detail="the publication is not there at this version")
    try:
        fdo = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        fdo = None
    if not isinstance(fdo, dict):
        raise HTTPException(status_code=502, detail="the FDO is not a JSON object")
    record = publication_record(fdo)
    return entry, record, version or ""


@router.get("", response_model=list[Publication])
def get_publications(
    keyword: list[str] | None = Query(None, description="only publications with this keyword (an id from "
                                      "/publications/keywords); repeat it to require several. A broader term also "
                                      "finds the publications tagged with a term below it."),
    year: int | None = Query(None, description="only publications of this year"),
    q: str | None = Query(None, description="only publications whose title or authors contain this text"),
):
    """The publications in the catalog."""
    unknown = [k for k in keyword or [] if k not in keyword_vocabulary()]
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown keyword(s) {', '.join(unknown)}; see GET /publications/keywords")
    wanted = [_with_narrower(k) for k in keyword or []]
    needle = (q or "").lower()
    return [p for p in _catalog()
            if all(set(p["keywords"]) & group for group in wanted)
            and (year is None or p["year"] == year)
            and (not needle or needle in (p["title"] + " " + " ".join(p["authors"])).lower())]


@router.get("/keywords", response_model=list[Keyword])
def get_keywords():
    """The controlled keyword vocabulary: the only values a publication's ``keywords`` may hold."""
    return _vocabulary()


@router.get("/{qid}", response_model=PublicationDocument)
def get_publication(qid: str = Path(pattern="^[Qq][0-9]+$", description="the publication's QID"),
                    version: str | None = _VERSION):
    """One publication with its record and the result of validating it."""
    entry, record, version = _read(qid, version)
    issues = validate(record, spec="publication").to_dict()["issues"]
    return {**entry, "version": version, "record": record, "issues": issues}


# --- writing (needs the right ``publications``) ---

_writer = require_right("publications")
_QID = Path(pattern="^[Qq][0-9]+$", description="the publication's QID")
_DRY_RUN = Query(False, description="apply and validate, but write nothing; the answer contains the record")
_BASE = Query(None, pattern="^[0-9a-f]{64}$",
              description="the version the change was prepared from: refuse it if the publication changed since then")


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
    except doi.LookupFailed as e:
        logger.warning("Crossref error: %s", e)
        raise HTTPException(status_code=502, detail="Crossref error")
    except HTTPException:
        raise
    except (LakeFSException, Urllib3Error, OSError) as e:      # lakeFS refused or cannot be reached
        logger.warning("lakeFS error: %s", e)
        raise HTTPException(status_code=502, detail="lakeFS error")
    except Exception:
        log.exception("publication request failed")
        raise HTTPException(status_code=500, detail="Internal error; see the server log.")


@router.post("", response_model=PublicationChange, status_code=201)
def create_publication(request: PublicationCreate, dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Add a publication from a hand-made record. The QID comes from ``publication.id``; with a DOI the id is the
    DOI, so a DOI can be added once. Keywords must be ids from ``GET /publications/keywords``. With a DOI the
    server then looks for the full text in the background and keeps it in lakeFS only."""
    return _run(lambda: actions.create(user, request.publication, request.keywords, request.license, dry_run=dry_run))


@router.post("/import-doi", response_model=PublicationChange, status_code=201)
def import_publication(request: PublicationImport, dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Add a publication from its DOI: title, authors, year, venue and abstract come from Crossref. Add keywords
    now or later with ``PUT /publications/{qid}/keywords``. The server then looks for the full text in the
    background and keeps it in lakeFS only."""
    return _run(lambda: actions.import_doi(user, request.doi, request.keywords, request.license, dry_run=dry_run))


@router.get("/{qid}/document", response_model=dict)
def get_publication_document(qid: str = _QID, version: str | None = Query(
        None, pattern="^[0-9a-f]{64}$", description="lakeFS commit (default: the newest)"),
        user: User | None = Depends(optional_user)):
    """The record and its metadata record as stored, by default at the newest version (which the catalog may not
    show yet). Use it to edit a publication: change the record, then PUT it with ``base`` = ``version``."""
    stored = _run(lambda: actions.document(qid, version))
    if stored["fdo"].get("profile", {}).get("accessRights") == "restricted" and not (user and user.can("publications")):
        raise HTTPException(status_code=403, detail="access to this publication is restricted")
    return stored


@router.put("/{qid}/document", response_model=PublicationChange)
def replace_publication(qid: str = _QID, record: dict = Body(..., description="the whole edited record"),
                        base: str = Query(..., pattern="^[0-9a-f]{64}$",
                                          description="the version the record was downloaded at"),
                        dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Replace the record by an edited copy. publication.id cannot change; the version is set by the server."""
    return _run(lambda: actions.change(qid, user, lambda r, f: actions.replace(r, f, record), base=base,
                                       dry_run=dry_run))


@router.put("/{qid}/keywords", response_model=PublicationChange)
def set_publication_keywords(request: PublicationKeywords, qid: str = _QID, base: str | None = _BASE,
                             dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Replace the keywords of a publication (ids from ``GET /publications/keywords``; an empty list removes them all)."""
    return _run(lambda: actions.change(qid, user, lambda r, f: actions.set_keywords(r, f, request.keywords),
                                       base=base, dry_run=dry_run))


@router.delete("/{qid}", response_model=PublicationChange)
def delete_publication(qid: str = _QID, force: bool = Query(False, description="delete it although catalog entries cite it"),
                       dry_run: bool = _DRY_RUN, user: User = Depends(_writer)):
    """Remove a publication. Its files are deleted in one lakeFS commit (earlier versions stay in the history) and
    the sync removes its catalog entry. Refused with 409 while catalog entries cite it, unless ``force``."""
    return _run(lambda: actions.delete(qid, user, force=force, dry_run=dry_run))


@router.get("/{qid}/history", response_model=list[PublicationHistoryEntry])
def get_publication_history(qid: str = _QID, user: User = Depends(_writer)):
    """Who changed the publication, when and in which version; newest first."""
    return _run(lambda: actions.history(qid))
