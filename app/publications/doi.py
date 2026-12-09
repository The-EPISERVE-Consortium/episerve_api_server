"""Look up a DOI at Crossref and turn the answer into the ``publication`` block of the spec.

Many publishers do not deposit abstracts at Crossref. When Crossref has none, PubMed is asked for it (NCBI
E-utilities, found by DOI); the abstract is taken only from an article whose own DOI is the one asked for. This
step is best effort: if PubMed does not answer or has no abstract, the import goes on without one.
"""

from __future__ import annotations

import html
import logging
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote

import httpx

from app.pathogen_cards.edit import EditError

log = logging.getLogger(__name__)

CROSSREF = "https://api.crossref.org/works/"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
TIMEOUT = 15
MAX_XML = 2_000_000        # bytes of a PubMed answer we are willing to parse
USER_AGENT = "episerve-api-server (https://api.episerve.zib.de)"
# The Crossref work types we know; everything else is "other".
TYPES = {
    "journal-article": "article", "proceedings-article": "article", "posted-content": "preprint",
    "book": "book", "monograph": "book", "edited-book": "book", "book-chapter": "chapter",
    "report": "report", "dissertation": "thesis",
}
_DOI = re.compile(r"^10\.[0-9]{4,9}/\S+$")
_PREFIX = re.compile(r"^(https?://(dx\.)?doi\.org/|doi:)", re.IGNORECASE)


class LookupFailed(Exception):
    """Crossref could not be reached or answered with an error (HTTP 502)."""


def normalise(doi: str) -> str:
    """The bare DOI: without ``https://doi.org/`` or ``doi:``. EditError if it is not a DOI."""
    bare = _PREFIX.sub("", (doi or "").strip())
    if not _DOI.match(bare):
        raise EditError(f"'{doi}' is not a DOI (expected 10.<registrant>/<suffix>).")
    return bare


def _abstract(text) -> str | None:
    """The abstract without its JATS tags, or None."""
    if not isinstance(text, str):
        return None
    plain = html.unescape(re.sub(r"<[^>]+>", " ", text))
    plain = re.sub(r"\s+", " ", plain).strip()
    plain = re.sub(r"^abstract\s+", "", plain, flags=re.IGNORECASE)
    return plain or None


def _year(work: dict) -> int | None:
    for key in ("issued", "published", "published-print", "published-online", "created"):
        parts = (work.get(key) or {}).get("date-parts") or [[None]]
        year = parts[0][0] if parts and parts[0] else None
        if isinstance(year, int):
            return year
    return None


def _author(entry: dict) -> dict | None:
    family, given = (entry.get("family") or "").strip(), (entry.get("given") or "").strip()
    name = f"{family}, {given}" if family and given else family or given or (entry.get("name") or "").strip()
    if not name:
        return None
    author = {"name": name}
    orcid = re.search(r"[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]$", entry.get("ORCID") or "")
    if orcid:
        author["orcid"] = orcid.group(0)
    return author


def publication_from_work(work: dict, doi: str) -> dict:
    """The ``publication`` block (without ``id``) of a Crossref work. EditError when it lacks title, authors or year."""
    title = " ".join(re.sub(r"<[^>]+>", "", (work.get("title") or [""])[0]).split())
    authors = [a for a in (_author(e) for e in work.get("author") or [] if isinstance(e, dict)) if a]
    year = _year(work)
    missing = [n for n, v in (("title", title), ("authors", authors), ("year", year)) if not v]
    if missing:
        raise EditError(f"Crossref has no {', '.join(missing)} for {doi}; add the publication by hand instead.")
    venue = ((work.get("container-title") or [None])[0] or "").strip() or None
    publication = {"title": title, "authors": authors, "year": year,
                   "type": TYPES.get(work.get("type"), "other"), "doi": doi,
                   "url": f"https://doi.org/{doi}"}
    if venue:
        publication["venue"] = venue
    abstract = _abstract(work.get("abstract"))
    if abstract:
        publication["abstract"] = abstract
    return publication


def _pubmed_abstract_of(xml: bytes, doi: str) -> str | None:
    """The abstract of the PubMed article in ``xml`` whose DOI is ``doi``; its labelled sections ("BACKGROUND: ...") are joined."""
    if len(xml) > MAX_XML:
        return None
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    for article in root.iter("PubmedArticle"):
        dois = {(i.text or "").strip().lower() for i in article.iter("ArticleId") if i.get("IdType") == "doi"}
        dois |= {(e.text or "").strip().lower() for e in article.iter("ELocationID") if e.get("EIdType") == "doi"}
        if doi.lower() not in dois:
            continue
        parts = []
        for section in article.iter("AbstractText"):
            text = " ".join("".join(section.itertext()).split())
            if text:
                label = (section.get("Label") or "").strip()
                parts.append(f"{label}: {text}" if label else text)
        return " ".join(parts) or None
    return None


def pubmed_abstract(doi: str, get=None) -> str | None:
    """The abstract PubMed holds for a DOI, or None (not in PubMed, no abstract, or PubMed did not answer)."""
    get = get or httpx.get
    headers = {"User-Agent": USER_AGENT}
    try:
        found = get(EUTILS + "esearch.fcgi", timeout=TIMEOUT, headers=headers, params={
            "db": "pubmed", "term": f'"{doi}"[AID]', "retmode": "json", "tool": "episerve-api-server"})
        if found.status_code != 200:
            return None
        ids = found.json()["esearchresult"]["idlist"]
        if len(ids) != 1:
            return None            # none, or an ambiguous DOI: do not guess
        article = get(EUTILS + "efetch.fcgi", timeout=TIMEOUT, headers=headers, params={
            "db": "pubmed", "id": ids[0], "retmode": "xml", "tool": "episerve-api-server"})
        if article.status_code != 200:
            return None
        return _pubmed_abstract_of(article.content, doi)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        log.warning("PubMed lookup for %s failed: %s", doi, e)
        return None


def lookup(doi: str, get=None) -> dict:
    """The ``publication`` block for a DOI from Crossref, with the abstract from PubMed when Crossref has none.

    Raises:
        EditError: not a DOI, unknown to Crossref, or without the required fields.
        LookupFailed: Crossref could not be reached or failed.
    """
    bare = normalise(doi)
    get = get or httpx.get
    try:
        response = get(CROSSREF + quote(bare, safe="/"), timeout=TIMEOUT, follow_redirects=True,
                       headers={"User-Agent": "episerve-api-server (https://api.episerve.zib.de)"})
    except httpx.HTTPError as e:
        raise LookupFailed(str(e)) from e
    if response.status_code == 404:
        raise EditError(f"Crossref does not know the DOI {bare}.")
    if response.status_code != 200:
        raise LookupFailed(f"Crossref answered {response.status_code}")
    try:
        work = response.json()["message"]
    except (ValueError, KeyError, TypeError) as e:
        raise LookupFailed("Crossref sent an answer that is not understood") from e
    publication = publication_from_work(work, bare)
    if "abstract" not in publication:
        abstract = pubmed_abstract(bare, get=get)
        if abstract:
            publication["abstract"] = abstract
    return publication
