# Publications

A publication is bibliographic metadata of a paper (title, authors, year, venue, DOI, abstract) with
**keywords** from a controlled vocabulary, so that publications on a topic can be found. The catalog
holds metadata only; a copy of the paper may be kept in lakeFS (see *Full text*). A publication has no status: once it is valid it is in the
catalog. The format is the spec `publication` of
[episerve_specs](https://github.com/The-EPISERVE-Consortium/episerve_specs/blob/main/src/episerve_specs/specs/publication/README.md).
Links to pathogen cards, models and datasets are planned and will only add fields.

## Where publications are stored

A publication is one file on the branch `main` of the lakeFS repository `publications`
(`LAKEFS_PUBLICATIONS_REPO`):

```text
pp/qq/rr/<QID>/<QID>.fdo.json    the metadata record (spec fdo)
```

Its content (title, authors, year, venue, DOI, abstract, keywords, record version) is in the
schema.org profile of the FDO (`@type: ScholarlyArticle`); there is no component. What you read, export and
upload with the API and the client is the record of the `publication` spec (`version`, `publication`,
`keywords`): the server maps it to the profile and back, keeps the display name, the description and the
modified time, and validates both.

The record's `profile.name` is `publication-<publication.id>` and the QID is derived from it, so an
id never changes. With a DOI the id is the DOI in lower case with every run of other characters
replaced by one hyphen (`10.1016/S0140-6736(20)30183-5` is `10-1016-s0140-6736-20-30183-5`): a DOI
can be added once. Without a DOI the server derives the id from the first author, the year and the
first words of the title, unless you give `publication.id`. The sync flow
`sync-ckan-with-lakefs-publications` copies publications into CKAN (group `type-publication`); it
runs every hour, and the API server starts it after each change. Each keyword becomes a CKAN tag.

## Full text

After a publication with a DOI is added, the server looks for the paper as PDF and as HTML in the
background and commits what it finds next to the record:

```text
pp/qq/rr/<QID>/fulltext/<QID>_fulltext.pdf
pp/qq/rr/<QID>/fulltext/<QID>_fulltext.html
```

These files are **not listed in the FDO**: DOIP does not serve them, the catalog does not show them and no
endpoint returns them. They can only be read with direct access to lakeFS. The commit
(`operation: fulltext`) names the URL each file came from.

Per format the first acceptable file is taken from: Europe PMC, arXiv, Unpaywall (only when
`UNPAYWALL_EMAIL` is set), the publisher's page behind doi.org. A copy found through Unpaywall can be another
version of the paper, such as its preprint. A PDF must have the PDF signature; HTML must name the title, have an article's sections
and, without references, the length of an article; a file may have at most 50 MB; only public addresses are fetched.

Downloads run one at a time in the API server process and are not retried. A failure is logged and changes
nothing about the publication. Deleting the publication removes the files in the same commit; earlier
versions stay in the lakeFS history.

## Keywords

The keywords of a publication are ids from a fixed vocabulary, which is part of the specs package
(`keywords.json` of the spec). A keyword that is not in it is refused, and the error names close
matches, synonyms included. `GET /publications/keywords` lists the terms, each with an English and
a German label, synonyms and an optional broader term. A new term needs a new release of the specs.

## Reading

| Endpoint | What it returns |
|---|---|
| `GET /publications` | the publications in the catalog; filter with `keyword=` (repeat it to require several; a broader term also finds the publications tagged with a term below it), `year=` and `q=` (text in title or authors) |
| `GET /publications/keywords` | the keyword vocabulary |
| `GET /publications/{qid}?version=` | one publication, read through DOIP, with its validation result |

## Writing

Writing needs the right `publications` (or `admin`). Every write either commits a valid publication
or changes nothing, and accepts `dry_run=true`: the answer then shows the record and nothing is stored.

| Endpoint | What it does |
|---|---|
| `POST /publications` | adds a publication from a hand-made record: `{"publication": {...}, "keywords": [...], "license": "cc-zero"}` |
| `POST /publications/import-doi` | adds a publication from a DOI: `{"doi": "10.…", "keywords": [...]}`; title, authors, year, venue and type come from Crossref, and so does the abstract. When Crossref has no abstract, PubMed (NCBI E-utilities, found by DOI) is asked for it; its labelled sections ("BACKGROUND: …") stay paragraphs of their own, as in the source. When Crossref does not know the DOI, or lacks the title, authors or year, PubMed supplies the whole record. Only the article whose own DOI is exactly the one given is used. A PubMed that does not answer never fails the import. The DOI may be written as a `https://doi.org/` link |
| `PUT /publications/{qid}/keywords` | replaces the keywords (`{"keywords": [...]}`; an empty list removes them) |
| `GET /publications/{qid}/document` | the record and its metadata record as stored, at the newest version |
| `PUT /publications/{qid}/document?base=` | replaces the record by an edited copy; `base` is the version it was downloaded at, and a change since then is refused with `409` |
| `DELETE /publications/{qid}?force=` | removes the publication: its record and its full-text files are deleted in one lakeFS commit (earlier versions stay in the history) and the sync then removes the catalog entry. Refused with `409` while catalog entries cite it (named in the answer), unless `force=true`; `422` when the catalog cannot be asked who cites it, so a delete never goes ahead blind |
| `GET /publications/{qid}/history` | who changed the publication, when and in which version |

The version of a record is set by the server: `0.1.0` for a new one, a patch step for a change of
keywords, a minor step for a replaced record. The catalog title and description follow the title,
authors, year and venue.

```bash
episerve publication import-doi "10.1016/S0140-6736(20)30183-5" --keyword sars-cov-2 --keyword epidemiological-parameters
episerve publication add paper.json
episerve publication list --keyword forecasting
```
