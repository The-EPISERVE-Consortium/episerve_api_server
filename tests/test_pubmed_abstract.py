"""PubMed is the second source: the abstract when Crossref has none, the whole record when Crossref does not know the DOI."""

import httpx
import pytest

from app.publications import doi

DOI = "10.1000/flu.1"
WORK = {"title": ["A study"], "type": "journal-article", "issued": {"date-parts": [[2024]]},
        "author": [{"given": "Alex", "family": "Example"}]}


def article(doi_value=DOI, sections=(("BACKGROUND", "Flu <i>matters</i>."), ("METHODS", "We counted.")), meta=""):
    texts = "".join(f'<AbstractText Label="{l}">{t}</AbstractText>' if l else f"<AbstractText>{t}</AbstractText>"
                    for l, t in sections)
    return (f"<PubmedArticleSet><PubmedArticle><MedlineCitation><Article>{meta}<Abstract>{texts}</Abstract></Article>"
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


def test_the_sections_stay_paragraphs_of_their_own_and_the_doi_is_searched(monkeypatch):
    monkeypatch.undo()          # the shared fixture stubs the lookup
    get = fake()
    assert doi.pubmed_abstract(DOI, get=get) == "BACKGROUND: Flu matters.\n\nMETHODS: We counted."
    search, fetch = get.asked
    assert search[1]["term"] == f'"{DOI}"[AID]' and fetch[1]["id"] == "111"
    assert "email" not in search[1] and search[1]["tool"] == "episerve-api-server"


def test_the_unlabelled_label_of_pubmed_is_not_shown(monkeypatch):
    monkeypatch.undo()
    xml = article(sections=(("UNLABELLED", "Background Flu. Methods We counted."),))
    assert doi.pubmed_abstract(DOI, get=fake(xml=xml)) == "Background Flu. Methods We counted."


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
    assert _lookup(WORK, fake())["abstract"] == "BACKGROUND: Flu matters.\n\nMETHODS: We counted."
    asked = []
    monkeypatch.setattr(doi, "pubmed_abstract", lambda d, get=None: asked.append(d))
    assert _lookup({**WORK, "abstract": "<p>From Crossref.</p>"}, fake())["abstract"] == "From Crossref." and asked == []
    assert "abstract" not in _lookup(WORK, fake(ids=()))


# ── the whole record, when Crossref does not know the DOI ─────────────────────

META = ("<Journal><JournalIssue><PubDate><Year>2009</Year><Month>Dec</Month></PubDate></JournalIssue>"
        "<Title>The New England journal of medicine</Title></Journal><ArticleTitle>Outbreak at a <i>school</i>.</ArticleTitle>"
        '<AuthorList><Author><LastName>Lessler</LastName><ForeName>Justin</ForeName>'
        '<Identifier Source="ORCID">https://orcid.org/0000-0002-1825-0097</Identifier></Author>'
        "<Author><CollectiveName>The Investigation Team</CollectiveName></Author><Author></Author></AuthorList>"
        "<PublicationTypeList><PublicationType>Journal Article</PublicationType></PublicationTypeList>")


def with_crossref(status, body=None):
    def get(url, **kwargs):
        if url.startswith(doi.CROSSREF):
            return Answer(status, body)
        return PUBMED(url, **kwargs)
    return get


PUBMED = fake(xml=article(meta=META))


def test_pubmed_supplies_the_record_when_crossref_does_not_know_the_doi(monkeypatch):
    monkeypatch.undo()
    publication = doi.lookup(DOI, get=with_crossref(404))
    assert publication == {
        "title": "Outbreak at a school", "year": 2009, "type": "article", "doi": DOI, "url": f"https://doi.org/{DOI}",
        "venue": "The New England journal of medicine",
        "authors": [{"name": "Lessler, Justin", "orcid": "0000-0002-1825-0097"}, {"name": "The Investigation Team"}],
        "abstract": "BACKGROUND: Flu matters.\n\nMETHODS: We counted."}


def test_pubmed_also_fills_in_what_crossref_lacks(monkeypatch):
    monkeypatch.undo()
    incomplete = {"message": {"title": ["Only a title"], "type": "journal-article"}}
    assert doi.lookup(DOI, get=with_crossref(200, incomplete))["year"] == 2009


def test_a_medline_date_gives_the_year_and_a_preprint_is_one(monkeypatch):
    monkeypatch.undo()
    meta = META.replace("<Year>2009</Year><Month>Dec</Month>", "<MedlineDate>2009 Dec-2010 Jan</MedlineDate>")
    meta = meta.replace("Journal Article", "Preprint")

    def get(url, **kwargs):
        return Answer(404) if url.startswith(doi.CROSSREF) else fake(xml=article(meta=meta))(url, **kwargs)
    publication = doi.lookup(DOI, get=get)
    assert publication["year"] == 2009 and publication["type"] == "preprint"


def test_the_original_problem_is_reported_when_pubmed_has_nothing(monkeypatch):
    monkeypatch.undo()

    def get(url, **kwargs):
        return Answer(404) if url.startswith(doi.CROSSREF) else fake(ids=())(url, **kwargs)
    with pytest.raises(doi.EditError, match="Crossref does not know the DOI.*PubMed has no article"):
        doi.lookup(DOI, get=get)


def test_a_pubmed_article_without_authors_is_refused(monkeypatch):
    monkeypatch.undo()
    meta = "<ArticleTitle>T.</ArticleTitle><Journal><JournalIssue><PubDate><Year>2020</Year></PubDate></JournalIssue></Journal>"

    def get(url, **kwargs):
        return Answer(404) if url.startswith(doi.CROSSREF) else fake(xml=article(meta=meta))(url, **kwargs)
    with pytest.raises(doi.EditError, match="PubMed has no authors"):
        doi.lookup(DOI, get=get)


def test_a_crossref_that_is_down_is_not_replaced_by_pubmed(monkeypatch):
    monkeypatch.undo()
    with pytest.raises(doi.LookupFailed):
        doi.lookup(DOI, get=with_crossref(500))
