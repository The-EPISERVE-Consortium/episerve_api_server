"""The abstract comes from PubMed when Crossref has none."""

import httpx
import pytest

from app.publications import doi

DOI = "10.1000/flu.1"
WORK = {"title": ["A study"], "type": "journal-article", "issued": {"date-parts": [[2024]]},
        "author": [{"given": "Alex", "family": "Example"}]}


def article(doi_value=DOI, sections=(("BACKGROUND", "Flu <i>matters</i>."), ("METHODS", "We counted."))):
    texts = "".join(f'<AbstractText Label="{l}">{t}</AbstractText>' if l else f"<AbstractText>{t}</AbstractText>"
                    for l, t in sections)
    return (f"<PubmedArticleSet><PubmedArticle><MedlineCitation><Article><Abstract>{texts}</Abstract></Article>"
            f'</MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType="doi">{doi_value}</ArticleId>'
            f"</ArticleIdList></PubmedData></PubmedArticle></PubmedArticleSet>").encode()


class Answer:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code, self._body, self.content = status, body, content

    def json(self):
        return self._body


def fake(ids=("111",), xml=None, status=200):
    asked = []

    def get(url, **kwargs):
        asked.append((url, kwargs.get("params")))
        if url.endswith("esearch.fcgi"):
            return Answer(status, {"esearchresult": {"idlist": list(ids)}})
        return Answer(status, content=article() if xml is None else xml)
    get.asked = asked
    return get


def test_the_sections_are_joined_and_the_doi_is_searched(monkeypatch):
    monkeypatch.undo()          # the shared fixture stubs the lookup
    get = fake()
    assert doi.pubmed_abstract(DOI, get=get) == "BACKGROUND: Flu matters. METHODS: We counted."
    search, fetch = get.asked
    assert search[1]["term"] == f'"{DOI}"[AID]' and fetch[1]["id"] == "111"
    assert "email" not in search[1] and search[1]["tool"] == "episerve-api-server"


def test_an_unlabelled_abstract_is_one_text(monkeypatch):
    monkeypatch.undo()
    assert doi.pubmed_abstract(DOI, get=fake(xml=article(sections=((None, "Plain text."),)))) == "Plain text."


@pytest.mark.parametrize("get", [
    fake(ids=()), fake(ids=("1", "2")),                                  # not in PubMed, or ambiguous
    fake(xml=article("10.9999/other")),                                  # another article's DOI: not ours
    fake(xml=article(sections=())), fake(xml=b"<not xml"), fake(status=503),
    fake(xml=b"<a>" + b"x" * 2_100_000 + b"</a>"),
])
def test_nothing_is_taken_when_it_is_not_sure(get, monkeypatch):
    monkeypatch.undo()
    assert doi.pubmed_abstract(DOI, get=get) is None


def test_a_pubmed_that_is_down_does_not_fail(monkeypatch):
    monkeypatch.undo()
    def down(url, **kwargs):
        raise httpx.ConnectError("down")
    assert doi.pubmed_abstract(DOI, get=down) is None


def _lookup(crossref_work, pubmed_get):
    def get(url, **kwargs):
        if url.startswith(doi.CROSSREF):
            return Answer(200, {"message": crossref_work})
        return pubmed_get(url, **kwargs)
    return doi.lookup(DOI, get=get)


def test_lookup_asks_pubmed_only_without_a_crossref_abstract(monkeypatch):
    monkeypatch.undo()          # the shared fixture stubs the PubMed lookup
    assert _lookup(WORK, fake())["abstract"] == "BACKGROUND: Flu matters. METHODS: We counted."
    asked = []
    monkeypatch.setattr(doi, "pubmed_abstract", lambda d, get=None: asked.append(d))
    assert _lookup({**WORK, "abstract": "<p>From Crossref.</p>"}, fake())["abstract"] == "From Crossref." and asked == []
    assert "abstract" not in _lookup(WORK, fake(ids=()))
