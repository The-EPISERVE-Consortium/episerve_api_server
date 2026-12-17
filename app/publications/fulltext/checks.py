"""Is a downloaded file the paper? No network here."""

from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import urljoin

MIN_ARTICLE_CHARS = 8000
# what does not count as the text of an article; a paywall page has lists of references and boxes too
_CHROME = {"script", "style", "nav", "header", "footer", "aside", "form", "li"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_SECTION = re.compile(r"\b(introduction|methods?|results|discussion)\b")
_REFERENCES = re.compile(r"^(references|bibliography|literature cited|works cited)$")


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.all_text: list[str] = []
        self.body_text: list[str] = []
        self.citation_title = ""
        self.citation_pdf: list[str] = []
        self.alternate_pdf: list[str] = []
        self._chrome = 0
        self._code = 0
        self._heading: list[str] | None = None
        self._in_references = False
        self.has_sections = False

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag in _HEADINGS:
            self._heading = []
        if tag in _CHROME:
            self._chrome += 1
            self._code += tag in ("script", "style")
        elif tag == "meta" and a.get("name", "").lower() == "citation_title":
            self.citation_title = a.get("content", "")
        elif tag == "meta" and a.get("name", "").lower() == "citation_pdf_url" and a.get("content"):
            self.citation_pdf.append(a["content"])
        elif (tag == "link" and "alternate" in a.get("rel", "").lower().split()
              and a.get("type", "").lower() == "application/pdf" and a.get("href")):
            self.alternate_pdf.append(a["href"])

    def handle_endtag(self, tag):
        if tag in _HEADINGS and self._heading is not None:
            heading = _normal(" ".join(self._heading))
            self._heading = None
            if _REFERENCES.match(heading):
                self._in_references = True      # everything from here on is not the article's text
            elif _SECTION.search(heading):
                self.has_sections = True
        if tag in _CHROME and self._chrome:
            self._chrome -= 1
            if tag in ("script", "style") and self._code:
                self._code -= 1

    def handle_data(self, data):
        if not self._code:
            self.all_text.append(data)      # an article's title often stands in its <header>
        if self._heading is not None:
            self._heading.append(data)
        if not self._chrome and not self._in_references:
            self.body_text.append(data)


def _parse(data: bytes) -> _Page:
    page = _Page()
    page.feed(data.decode("utf-8", errors="replace"))
    page.close()
    return page


def _normal(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(c if c.isalnum() else " " for c in folded).split())


def is_pdf(data: bytes) -> bool:
    return data.startswith(b"%PDF-")


def is_article_html(data: bytes, title: str, *, sections: bool = True) -> bool:
    """True if the page names ``title``, has an article's sections and, without references and lists, an article's length.

    ``sections=False`` is for an open archive's page, which is the article whatever its headings (a perspective has none
    of the usual ones); the title and the length are still checked."""
    wanted = _normal(title)
    if not wanted:
        return False
    page = _parse(data)
    if (sections and not page.has_sections) or len(" ".join("".join(page.body_text).split())) < MIN_ARTICLE_CHARS:
        return False
    return wanted in _normal(" ".join(page.all_text)) or wanted in _normal(page.citation_title)


def pdf_links(data: bytes, base_url: str) -> list[str]:
    """The PDFs a page declares as this paper. Ordinary links are left out: they are often the supplement."""
    page = _parse(data)
    return list(dict.fromkeys(urljoin(base_url, href) for href in page.citation_pdf + page.alternate_pdf))
