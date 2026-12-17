"""Telling a paper from a login page or an abstract page."""

from app.publications.fulltext.checks import is_article_html, is_pdf, pdf_links

T = "A SEIR model of influenza"
body = "<p>" + "word " * 3000 + "</p>"


def test_is_pdf():
    assert is_pdf(b"%PDF-1.7\n...")
    assert not is_pdf(b"<html>Please log in")
    assert not is_pdf(b"")


def test_an_article():
    assert is_article_html(f"<title>{T}</title>{body}".encode(), T)


def test_a_paywall_page_with_the_right_title():
    assert not is_article_html(f"<title>{T}</title><p>Abstract. Purchase access.</p>".encode(), T)


def test_scripts_and_chrome_do_not_count_as_text():
    for tag in ("script", "style", "nav", "header", "footer"):
        page = f"<h1>{T}</h1><{tag}>{'word ' * 4000}</{tag}><p>{'a' * 200}</p>"
        assert not is_article_html(page.encode(), T), tag


def test_another_paper():
    assert not is_article_html(f"<title>Malaria in rivers</title>{body}".encode(), T)


def test_title_from_the_citation_meta_tag():
    assert is_article_html(f'<meta name="citation_title" content="{T}">{body}'.encode(), T)


def test_title_compares_without_case_spacing_and_entities():
    page = f"<h1>Masks &amp;   schools\n in BERLIN</h1>{body}"
    assert is_article_html(page.encode(), "Masks & schools in Berlin")


def test_no_title_to_compare_with():
    assert not is_article_html(body.encode(), "")


def test_pdf_links():
    page = b'''<link rel="alternate" type="application/pdf" href="https://x.org/alt.pdf">
               <meta name="citation_pdf_url" content="/files/paper.pdf">
               <meta name="citation_pdf_url" content="/files/paper.pdf">'''
    assert pdf_links(page, "https://journal.org/a/1") == ["https://journal.org/files/paper.pdf", "https://x.org/alt.pdf"]


def test_a_supplement_link_is_not_the_paper():
    assert pdf_links(b'<a href="supplement.pdf">Supplement</a>', "https://journal.org/a/1") == []
