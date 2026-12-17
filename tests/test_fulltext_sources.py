"""Where the full text of a DOI is looked for, and in which order."""

import json

from app.config import settings
from app.publications.fulltext.fetch import Fetched, Refused
from app.publications.fulltext.sources import find

DOI = "10.1234/abc"
T = "A SEIR model of influenza"
PDF = b"%PDF-1.7 paper"
ARTICLE = (f"<h1>{T}</h1><h2>Introduction</h2><p>" + "word " * 3000 + "</p>").encode()
EPMC = 'https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=DOI%3A%2210.1234%2Fabc%22&format=json&resultType=core'
UNPAYWALL = "https://api.unpaywall.org/v2/10.1234/abc?email=episerve%40zib.de"
PUBLISHER = "https://doi.org/10.1234/abc"


class Web:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, url):
        self.calls.append(url)
        if url not in self.pages:
            raise Refused(url)
        value = self.pages[url]
        return value if isinstance(value, Fetched) else Fetched(url, "", value)


def epmc(*links, doi=DOI, pmcid=None):
    urls = [{"url": u, "documentStyle": s, "availabilityCode": c} for u, s, c in links]
    result = {"doi": doi, "fullTextUrlList": {"fullTextUrl": urls}}
    if pmcid:
        result["pmcid"] = pmcid
    return json.dumps({"resultList": {"result": [result]}}).encode()


def test_both_from_europe_pmc_and_nobody_else_is_asked(monkeypatch):
    monkeypatch.setattr(settings, "unpaywall_email", "episerve@zib.de")
    web = Web({EPMC: epmc(("https://e/p", "pdf", "OA"), ("https://e/h", "html", "F")),
               "https://e/p": PDF, "https://e/h": ARTICLE})
    assert set(find(DOI, T, get=web)) == {"pdf", "html"}
    assert web.calls == [EPMC, "https://e/p", "https://e/h"]


def test_subscription_links_are_not_tried():
    web = Web({EPMC: epmc(("https://e/p", "pdf", "S"))})
    find(DOI, T, get=web)
    assert "https://e/p" not in web.calls


def test_formats_can_come_from_different_sources():
    web = Web({EPMC: epmc(("https://e/p", "pdf", "OA")), "https://e/p": PDF,
               PUBLISHER: Fetched("https://journal/a", "text/html", ARTICLE)})
    found = find(DOI, T, get=web)
    assert found["pdf"].url == "https://e/p" and found["html"].url == "https://journal/a"


def test_a_login_page_is_skipped_for_the_next_candidate():
    web = Web({EPMC: epmc(("https://e/1", "pdf", "OA"), ("https://e/2", "pdf", "OA")),
               "https://e/1": b"<html>Please log in", "https://e/2": PDF})
    assert find(DOI, T, get=web)["pdf"].url == "https://e/2"


def test_a_failing_source_does_not_stop_the_others():
    page = b'<meta name="citation_pdf_url" content="https://journal/a.pdf">'
    for broken in ({}, {EPMC: b"not json"}, {EPMC: b"[]"}):
        web = Web({**broken, PUBLISHER: Fetched("https://journal/a", "", page), "https://journal/a.pdf": PDF})
        assert find(DOI, T, get=web)["pdf"].url == "https://journal/a.pdf"


def test_a_europe_pmc_result_for_another_doi_is_ignored():
    web = Web({EPMC: epmc(("https://e/p", "pdf", "OA"), doi="10.1234/abcd"), "https://e/p": PDF})
    assert find(DOI, T, get=web) == {}
    assert "https://e/p" not in web.calls


def test_unpaywall_is_skipped_without_an_email(monkeypatch):
    monkeypatch.setattr(settings, "unpaywall_email", "")
    web = Web({})
    find(DOI, T, get=web)
    assert not [u for u in web.calls if "unpaywall" in u]


def test_unpaywall_pdf_landing_page_and_declared_pdf(monkeypatch):
    monkeypatch.setattr(settings, "unpaywall_email", "episerve@zib.de")
    answer = json.dumps({"oa_locations": [
        {"url_for_pdf": "https://repo/dead.pdf", "url_for_landing_page": "https://repo/item"}]}).encode()
    page = ARTICLE + b'<meta name="citation_pdf_url" content="https://repo/real.pdf">'
    web = Web({UNPAYWALL: answer, "https://repo/item": page, "https://repo/real.pdf": PDF})
    found = find(DOI, T, get=web)
    assert found["pdf"].url == "https://repo/real.pdf" and found["html"].url == "https://repo/item"
    assert web.calls.count("https://repo/item") == 1 and PUBLISHER not in web.calls


def test_arxiv():
    web = Web({"https://arxiv.org/pdf/2401.01234": PDF, "https://arxiv.org/html/2401.01234": ARTICLE})
    assert set(find("10.48550/arXiv.2401.01234", T, get=web)) == {"pdf", "html"}


def test_nothing_anywhere():
    assert find(DOI, T, get=Web({})) == {}


PMC = "https://pmc.ncbi.nlm.nih.gov/articles/PMC123/"
PERSPECTIVE = f"<h1>{T}</h1><h2>Promise</h2><p>" + "word " * 3000 + "</p>"


def test_a_pmc_page_is_tried_when_europe_pmc_names_a_pmcid():
    web = Web({EPMC: epmc(("https://europepmc.org/x", "html", "OA"), pmcid="PMC123"),
               "https://europepmc.org/x": b"<html>Verify you are human", PMC: PERSPECTIVE.encode()})
    assert find(DOI, T, get=web)["html"].url == PMC


def test_a_pmc_page_that_is_not_the_article_is_skipped():
    web = Web({EPMC: epmc(pmcid="PMC123"), PMC: b"<html><h1>Preparing to download</h1>",
               PUBLISHER: Fetched("https://journal/a", "text/html", ARTICLE)})
    assert find(DOI, T, get=web)["html"].url == "https://journal/a"


def test_no_pmc_page_without_a_pmcid():
    web = Web({EPMC: epmc(("https://e/p", "pdf", "OA"))})
    find(DOI, T, get=web)
    assert not any("pmc.ncbi" in url for url in web.calls)


def test_a_pmcid_that_is_not_a_pmcid_is_not_put_into_a_url():
    web = Web({EPMC: epmc(pmcid="../evil?x=")})
    find(DOI, T, get=web)
    assert not any("evil" in url for url in web.calls)
