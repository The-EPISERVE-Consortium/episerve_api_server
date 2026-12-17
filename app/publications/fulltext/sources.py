"""Find the PDF and the HTML of a paper by its DOI: Europe PMC, arXiv, Unpaywall, then the publisher's page."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from urllib.parse import quote, urlencode

from app.config import settings
from app.publications.fulltext.checks import is_article_html, is_pdf, pdf_links
from app.publications.fulltext.fetch import Fetched, Refused, fetch

log = logging.getLogger(__name__)

EUROPE_PMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
UNPAYWALL = "https://api.unpaywall.org/v2/"
PMC = "https://pmc.ncbi.nlm.nih.gov/articles/"
_PMCID = re.compile(r"^PMC\d+$")
_ARXIV = re.compile(r"^10\.48550/arxiv\.(.+)$", re.IGNORECASE)

# A candidate is (kind, url): "pdf" or "html" is a file to check; "archive" is an open archive's page, taken as
# the HTML if it is the article; "page" is read for the PDF it declares.
Candidates = Iterator[tuple[str, str]]


def _europe_pmc(doi: str, load) -> Candidates:
    answer = load(f"{EUROPE_PMC}?" + urlencode({"query": f'DOI:"{doi}"', "format": "json", "resultType": "core"}))
    if answer is None:
        return
    for result in json.loads(answer.data)["resultList"]["result"]:
        if str(result.get("doi", "")).lower() != doi.lower():
            continue
        if _PMCID.match(str(result.get("pmcid", ""))):      # Europe PMC's own links can be refused; the archive's page is not
            yield "archive", f"{PMC}{result['pmcid']}/"
        for link in (result.get("fullTextUrlList") or {}).get("fullTextUrl") or []:
            style = link.get("documentStyle")
            if link.get("availabilityCode") in ("OA", "F") and style in ("pdf", "html") and link.get("url"):
                yield style, link["url"]


def _arxiv(doi: str, load) -> Candidates:
    match = _ARXIV.match(doi)
    if match:
        yield "pdf", f"https://arxiv.org/pdf/{match[1]}"
        yield "html", f"https://arxiv.org/html/{match[1]}"


def _unpaywall(doi: str, load) -> Candidates:
    if not settings.unpaywall_email:
        return
    answer = load(UNPAYWALL + quote(doi, safe="/") + "?" + urlencode({"email": settings.unpaywall_email}))
    if answer is None:
        return
    for location in json.loads(answer.data).get("oa_locations") or []:
        if location.get("url_for_pdf"):
            yield "pdf", location["url_for_pdf"]
        if location.get("url_for_landing_page"):
            yield "html", location["url_for_landing_page"]
            yield "page", location["url_for_landing_page"]


def _publisher(doi: str, load) -> Candidates:
    url = "https://doi.org/" + quote(doi, safe="/")
    yield "html", url
    yield "page", url


def find(doi: str, title: str, *, get=fetch) -> dict[str, Fetched]:
    """The first acceptable file per format, as ``{"pdf": ..., "html": ...}``; a format not found is left out."""
    seen: dict[str, Fetched | None] = {}

    def load(url: str) -> Fetched | None:
        if url not in seen:
            try:
                seen[url] = get(url)
            except Refused as e:
                log.info("fulltext %s: %s", doi, e)
                seen[url] = None
        return seen[url]

    found: dict[str, Fetched] = {}

    def offer(kind: str, url: str) -> None:
        if kind == "page":
            if "pdf" not in found and (page := load(url)) is not None:
                for link in pdf_links(page.data, page.url):
                    offer("pdf", link)
        elif kind == "archive":
            if "html" not in found and (file := load(url)) is not None and is_article_html(file.data, title, sections=False):
                found["html"] = file
        elif kind not in found and (file := load(url)) is not None:
            if is_pdf(file.data) if kind == "pdf" else is_article_html(file.data, title):
                found[kind] = file

    for source in (_europe_pmc, _arxiv, _unpaywall, _publisher):
        if len(found) == 2:
            break
        try:
            for kind, url in source(doi, load):
                offer(kind, url)
                if len(found) == 2:
                    break
        except (ValueError, KeyError, TypeError, AttributeError) as e:      # an answer in an unexpected shape
            log.warning("fulltext %s: %s gave an unexpected answer: %s", doi, source.__name__.strip("_"), e)
    return found
