"""Create and change publications: read the head, apply a change, validate, commit, start the sync.

Every write either commits a valid publication or changes nothing. Valid means: the record follows the
spec ``publication`` (including its keywords, which must be terms of the controlled vocabulary) and the FDO,
which holds it in its schema.org profile (spec ``fdo``, 0.25.0), has ``profile.name`` = ``publication-<publication.id>``.
The operations work on the record view of the FDO (:func:`episerve_specs.publication_record`) and the server writes
the result back into the profile (:func:`episerve_specs.apply_publication_record`).

The server keeps these rules: the QID comes from the publication's id, which never changes (with a DOI the
id is the DOI, so a DOI is in the catalog once); a new record has version 0.1.0; a replaced record raises the
minor version, a change of keywords the patch version; the catalog title and description follow the
publication. A publication has no status.

Concurrent writes: one lock in this process (the API server runs one replica) and a check just before the
commit that nobody else (e.g. ``lakectl``) changed the record meanwhile. A request may name the ``base``
version it was prepared from: a change of the record since then is refused with :class:`Conflict`.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
import unicodedata
from dataclasses import dataclass

from episerve_specs import apply_publication_record, doi_id, publication_qid, publication_record, validate

from app.clients import prefect as prefect_client
from app.clients import ckan as ckan_client
from app.config import settings
from app.pathogen_cards.edit import Conflict, EditError, NotFound, bump, now
from app.publications import doi as doi_lookup
from app.publications import store
from app.publications.fulltext import job as fulltext_job
from app.qid import check_free

log = logging.getLogger(__name__)

CONFORMS_TO = "https://api.episerve.zib.de/schemas/publication/v1.json"
FDO_CONFORMS_TO = "https://api.episerve.zib.de/schemas/fdo/v1.json"
FIRST_VERSION = "0.1.0"
NAME_PREFIX = "publication-"

_lock = threading.Lock()


class Invalid(EditError):
    """The publication would not be valid; nothing was written (HTTP 422)."""

    def __init__(self, issues: list[dict]):
        errors = [i for i in issues if i.get("severity") == "error"]
        super().__init__(f"The publication would be invalid ({len(errors)} error(s)); nothing was written.")
        self.issues = issues


@dataclass
class Change:
    operation: str
    minor: bool = False         # a replaced record: minor version; False: patch version
    note: str = ""


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _parse(data: bytes | None, what: str) -> dict:
    try:
        value = json.loads(data) if data is not None else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        value = None
    if not isinstance(value, dict):
        raise EditError(f"The stored {what} is not a JSON object; fix it by hand first.")
    return value


def _load(qid: str, commit: str) -> tuple[dict, dict, bytes]:
    """The record view, the FDO and the FDO's bytes of a publication at a commit."""
    fdo_raw = store.read_raw(qid, commit)
    if fdo_raw is None:
        raise NotFound(f"There is no publication '{qid}'.")
    fdo = _parse(fdo_raw, "metadata record")
    return publication_record(fdo), fdo, fdo_raw


def _publication_id(record: dict) -> str:
    value = _dict(record.get("publication")).get("id")
    if not isinstance(value, str) or not value:
        raise EditError("The record needs publication.id; it gives the QID and never changes.")
    return value


# --- validation ---

_CONTENT = {"headline", "author", "datePublished", "genre", "isPartOf", "identifier", "url", "abstract", "keywords",
            "version", "publication"}


def _is_content(path) -> bool:
    """An FDO issue about the content of the profile: the record validation reports it with the record's own path."""
    head = str(path or "").split("/")
    return len(head) > 1 and head[0] == "profile" and head[1] in _CONTENT


def _validate(record: dict, fdo: dict) -> tuple[bool, list[dict]]:
    issues = validate(record, spec="publication").to_dict()["issues"]
    issues += [{**i, "path": f"fdo:{i.get('path', '')}"} for i in validate(fdo, spec="fdo").to_dict()["issues"]
               if not _is_content(i.get("path"))]
    issues.sort(key=lambda i: i.get("severity") != "error")
    return not any(i.get("severity") == "error" for i in issues), issues


# --- the documents ---

def _slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def derive_id(publication: dict) -> str:
    """The id of a publication without DOI: first author's family name, year and the first words of the title."""
    if isinstance(publication.get("doi"), str) and publication["doi"].strip():
        return doi_id(publication["doi"])
    authors = publication.get("authors")
    first = _dict(authors[0] if isinstance(authors, list) and authors else None).get("name")
    words = _slug(str(publication.get("title") or "")).split("-")[:6]
    parts = [_slug(str(first or "").split(",")[0]), str(publication.get("year") or ""), *words]
    ident = "-".join(p for p in parts if p)[:120].strip("-")
    if not ident:
        raise EditError("Give publication.id, or at least a title, authors and a year to derive it from.")
    return ident


def citation(publication: dict) -> str:
    """A short reference line for the catalog description."""
    authors = [_dict(a).get("name") for a in publication.get("authors") or [] if isinstance(a, dict)]
    names = "; ".join(a for a in authors[:3] if a) + (" et al." if len(authors) > 3 else "")
    parts = [f"{names} ({publication.get('year')})." if names else f"({publication.get('year')}).",
             f"{publication.get('venue')}." if publication.get("venue") else "",
             f"doi:{publication['doi']}" if publication.get("doi") else ""]
    return " ".join(p for p in parts if p)


def _title_and_description(fdo: dict, publication: dict) -> None:
    profile = fdo.setdefault("profile", {})
    title = publication.get("title")
    profile["display_name"] = title if isinstance(title, str) and title.strip() else profile.get("name", "")
    profile["description"] = citation(publication)


def _settle(record: dict, fdo: dict) -> None:
    """Write the record into the FDO's profile and derive the display name and description from it."""
    apply_publication_record(fdo, record)
    _title_and_description(fdo, _dict(record.get("publication")))


def _content(publication, keywords) -> tuple[dict, list]:
    if not isinstance(publication, dict):
        raise EditError("publication must be a JSON object.")
    content = {k: copy.deepcopy(v) for k, v in publication.items() if v is not None}
    if isinstance(content.get("doi"), str):
        content["doi"] = doi_lookup.normalise(content["doi"])
    if not isinstance(keywords, list):
        raise EditError("keywords must be a list (it may be empty).")
    return content, list(keywords)


def new_publication(publication: dict, keywords: list, license_id: str = "cc-zero",
                    at: str | None = None) -> tuple[str, dict, dict]:
    """A new record and its metadata record: QID from ``publication-<publication.id>``, version 0.1.0."""
    if not isinstance(license_id, str) or not license_id.strip():
        raise EditError("license is required.")
    content, keywords = _content(publication, keywords)
    content.setdefault("id", derive_id(content))
    name = f"{NAME_PREFIX}{_publication_id({'publication': content})}"
    qid = publication_qid(name)
    at = at or now()
    record = {"conformsTo": CONFORMS_TO, "version": FIRST_VERSION, "publication": content, "keywords": keywords}
    fdo = {
        "@context": ["https://w3id.org/fdo/context/v1",
                     {"schema": "https://schema.org/", "prov": "http://www.w3.org/ns/prov#",
                      "fdo": "https://w3id.org/fdo/vocabulary/"}],
        "@id": qid,
        "@type": "DigitalObject",
        "conformsTo": FDO_CONFORMS_TO,
        "kernel": {
            "@id": qid, "digitalObjectType": "https://schema.org/ScholarlyArticle", "primaryIdentifier": qid,
            "kernelVersion": "v1", "immutable": False, "modified": at, "fdo:hasComponent": [],
        },
        "profile": {
            "@context": "https://schema.org/", "@type": "ScholarlyArticle", "@id": qid, "name": name,
            "additionalType": "publication", "license": license_id.strip(), "accessRights": "open",
        },
        "provenance": {"prov:generatedAtTime": at, "prov:wasAttributedTo": "EPISERVE Consortium"},
    }
    _settle(record, fdo)
    return qid, record, fdo


def replace(record: dict, fdo: dict, new: dict) -> tuple[dict, Change]:
    """The record replaced by an edited copy; publication.id and the version stay the server's."""
    if not isinstance(new, dict):
        raise EditError("The record must be a JSON object.")
    content, keywords = _content(new.get("publication"), new.get("keywords", record.get("keywords", [])))
    if content.get("id", _publication_id(record)) != _publication_id(record):
        raise EditError(f"publication.id cannot change (it is '{_publication_id(record)}'); "
                        "a different publication needs a new record.")
    content["id"] = _publication_id(record)
    document = {"conformsTo": CONFORMS_TO, "version": record.get("version", FIRST_VERSION),
                "publication": content, "keywords": keywords}
    return document, Change("replace", minor=True)


def set_keywords(record: dict, fdo: dict, keywords: list) -> Change:
    """Replace the keywords; the vocabulary check happens with the validation."""
    if not isinstance(keywords, list):
        raise EditError("keywords must be a list (it may be empty).")
    if list(keywords) == record.get("keywords"):
        raise EditError("The keywords are the same already.")
    record["keywords"] = list(keywords)
    return Change("keywords")


# --- writing ---

def _start_citations() -> None:
    """Rebuild the citation index a few minutes later (the hourly run does it anyway); never fails the change."""
    if not settings.prefect_citations_sync_deployment:
        return
    try:
        prefect_client.trigger_citations_sync()
    except Exception as e:
        log.warning("Could not schedule the citations sync: %s", e)


def _start_sync() -> str:
    if not settings.prefect_api_url or not settings.prefect_publication_sync_deployment:
        return "not configured"
    try:
        prefect_client.trigger_publication_sync()
        _start_citations()
        return "started"
    except Exception as e:      # the commit stands; the hourly sync picks it up
        log.warning("Could not start the publication sync: %s", e)
        return "not started (the hourly sync will pick the change up)"


def _commit(qid: str, fdo: dict, change: Change, user, fdo_raw_read: bytes | None) -> str:
    if store.read_raw(qid, store.head()) != fdo_raw_read:
        raise Conflict("The publication was changed by someone else meanwhile. Try again.")
    message = f"{qid}: {change.operation}" + (f": {change.note}" if change.note else "") + f" ({user.name})"
    metadata = {"episerve_user": user.name, "episerve_user_id": str(user.id), "operation": change.operation}
    return store.write(qid, fdo, message, metadata)


def _answer(qid, record, fdo, operation, version, issues, dry_run, sync) -> dict:
    answer = {"qid": qid, "version": version, "record_version": record.get("version", ""), "operation": operation,
              "valid": not any(i.get("severity") == "error" for i in issues), "issues": issues,
              "dry_run": dry_run, "sync": sync}
    if dry_run:
        answer["record"], answer["fdo"] = record, fdo
    return answer


def create(user, publication: dict, keywords: list, license_id: str = "cc-zero", *, dry_run: bool = False) -> dict:
    """Create a publication; its QID comes from ``publication-<publication.id>``."""
    qid, record, fdo = new_publication(publication, keywords, license_id)
    with _lock:
        head = store.head()
        if store.read_raw(qid, head) is not None:
            raise Conflict(f"The publication {qid} ({NAME_PREFIX}{_publication_id(record)}) exists already; "
                           "change it instead.")
        check_free(qid, "publication")
        valid, issues = _validate(record, fdo)
        if not valid:
            raise Invalid(issues)
        if dry_run:
            return _answer(qid, record, fdo, "create", head, issues, True, "not started (dry run)")
        version = _commit(qid, fdo, Change("create"), user, None)
    publication_block = _dict(record.get("publication"))
    if publication_block.get("doi"):
        fulltext_job.enqueue(qid, publication_block["doi"], publication_block.get("title", ""), user)
    return _answer(qid, record, fdo, "create", version, issues, False, _start_sync())


def import_doi(user, doi: str, keywords: list, license_id: str = "cc-zero", *, dry_run: bool = False, get=None) -> dict:
    """Create a publication from the metadata Crossref holds for a DOI (title, authors, year, venue, abstract)."""
    publication = doi_lookup.lookup(doi, get=get)
    return create(user, publication, keywords, license_id, dry_run=dry_run)


def change(qid: str, user, operation, *, base: str | None = None, dry_run: bool = False) -> dict:
    """Apply ``operation(record, fdo)`` to the record at the head of the branch, with the rules above.

    ``operation`` changes the documents in place and returns a :class:`Change`, or returns a new record
    and the change. Raises NotFound, EditError, Invalid, Conflict.
    """
    qid = qid.upper()
    with _lock:
        head = store.head()
        record, fdo, record_raw = _load(qid, head)
        if base and base != head:
            then_fdo = store.read_raw(qid, base)
            if then_fdo is None:
                raise Conflict(f"The publication is not there at version {base}.")
            if _parse(then_fdo, "metadata record") != fdo:
                raise Conflict(f"The publication changed since version {base}. Download it again.")
        record, fdo = copy.deepcopy(record), copy.deepcopy(fdo)
        result = operation(record, fdo)
        if isinstance(result, tuple):
            record, result = result
        record["version"] = bump(record.get("version"), minor=result.minor)
        fdo.setdefault("kernel", {})["modified"] = now()
        _settle(record, fdo)
        valid, issues = _validate(record, fdo)
        if not valid:
            raise Invalid(issues)
        if dry_run:
            return _answer(qid, record, fdo, result.operation, head, issues, True, "not started (dry run)")
        version = _commit(qid, fdo, result, user, record_raw)
    return _answer(qid, record, fdo, result.operation, version, issues, False, _start_sync())


def document(qid: str, version: str | None = None) -> dict:
    """The record and its FDO as stored at ``version`` (default: the head, which may be ahead of the catalog)."""
    qid = qid.upper()
    version = version or store.head()
    record, fdo, _ = _load(qid, version)
    return {"qid": qid, "version": version, "record_version": record.get("version", ""), "record": record, "fdo": fdo}


def history(qid: str) -> list[dict]:
    """Who changed the publication, when and in which version, newest first."""
    return store.history(qid.upper())


_DOI = re.compile(r"10\.[0-9]{4,9}/\S+")


def qid_of(reference: str) -> str:
    """The QID of a publication named by its QID or its DOI (also as a doi.org link).

    Raises:
        EditError: ``reference`` is neither a QID nor a DOI.
    """
    text = str(reference).strip()
    if re.fullmatch(r"[Qq][0-9]+", text):
        return text.upper()
    text = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", text, flags=re.IGNORECASE)
    if _DOI.fullmatch(text):
        return publication_qid(NAME_PREFIX + doi_id(text))
    raise EditError(f"'{reference}' is neither a QID nor a DOI.")


def source_of(reference: str) -> dict:
    """The ``source`` block of a pathogen card record for a publication in the catalog: doi, year and title.

    Raises:
        NotFound: The publication is not in the catalog; import it first (``publication import-doi``).
    """
    qid = qid_of(reference)
    try:
        stored = document(qid)
    except NotFound:
        raise NotFound(f"There is no publication '{reference}' ({qid}) in the catalog; add it first "
                       f"(episerve publication import-doi <DOI>), or give the source by hand.") from None
    publication = _dict(stored["record"].get("publication"))
    source = {key: publication[key] for key in ("doi", "year", "title")
              if publication.get(key) not in (None, "")}
    if "doi" not in source and isinstance(publication.get("url"), str) and publication["url"]:
        source["url"] = publication["url"]
    if not source:
        raise EditError(f"The publication {qid} has no DOI, URL, year or title to take a source from.")
    return source


def with_source(records, source: dict):
    """The records with ``source`` set to a copy of ``source`` (a record that is not an object is left to the checks)."""
    def one(record):
        return {**record, "source": dict(source)} if isinstance(record, dict) else record
    return [one(r) for r in records] if isinstance(records, list) else one(records)


def delete(qid: str, user, *, force: bool = False, dry_run: bool = False) -> dict:
    """Remove a publication from lakeFS (its history stays); the sync then removes its catalog entry.

    Refused (Conflict) while catalog entries cite it, unless ``force``: a card that cites the paper by its
    DOI would show it as "not in the catalog yet". Raises NotFound, Conflict, EditError.
    """
    qid = qid.upper()
    with _lock:
        head = store.head()
        record, fdo, record_raw = _load(qid, head)
        citing = []
        if not force:
            try:
                citing = ckan_client.citing_entries(qid)
            except Exception as e:     # noqa: BLE001 -- the catalog is only asked, a failure must not allow a delete
                log.warning("Could not ask the catalog who cites %s: %s", qid, e)
                raise EditError("Cannot check which entries cite the publication (the catalog did not answer). "
                                "Try again, or give force to delete it anyway.") from None
            if citing:
                names = ", ".join(f"{c['qid']} ({c['title']})" if c["title"] else c["qid"] for c in citing[:5])
                more = f" and {len(citing) - 5} more" if len(citing) > 5 else ""
                raise Conflict(f"{len(citing)} catalog entries cite this publication: {names}{more}. "
                               "Remove those citations first, or give force to delete it anyway.")
        if dry_run:
            answer = _answer(qid, record, fdo, "delete", head, [], True, "not started (dry run)")
            return answer
        if store.read_raw(qid, store.head()) != record_raw:
            raise Conflict("The publication was changed by someone else meanwhile. Try again.")
        title = _dict(record.get("publication")).get("title", "")
        message = f"{qid}: delete ({user.name})" + (f": {title[:80]}" if title else "")
        metadata = {"episerve_user": user.name, "episerve_user_id": str(user.id), "operation": "delete"}
        version = store.delete(qid, message, metadata)
    return _answer(qid, record, fdo, "delete", version, [], False, _start_sync())
