# Scenario cards

A scenario card describes the world at the start of a simulation (t₀): the pathogen with its
parameter values, the population and the initial state. Each value comes from a record of a
pathogen card, pinned to one commit, or is set by hand with its source. The format is the spec
`scenario-card` of
[episerve_specs](https://github.com/The-EPISERVE-Consortium/episerve_specs/blob/main/src/episerve_specs/specs/scenario_card/README.md).
Runs cannot start from a scenario yet.

## Where cards are stored

A card is two files on the branch `main` of the lakeFS repository `scenario-cards`
(`LAKEFS_SCENARIO_CARDS_REPO`):

```text
pp/qq/rr/<QID>/<QID>.fdo.json                  the metadata record (spec fdo)
pp/qq/rr/<QID>/components/scenario-card.json   the card
```

The record's `profile.name` is `scenario-card-<scenario.id>`, and the QID is derived from it, so a
scenario's id never changes. A scenario that pins a pathogen card names it in the record's
`provenance.prov:wasDerivedFrom` as `{"@id": <QID>, "schema:name": "pathogen-card.json",
"schema:version": <commit>}`, which the lineage shows. The sync flow
`sync-ckan-with-lakefs-scenario-cards` copies the cards into CKAN (group `type-scenario-card`); it runs
every hour, and the API server starts it after each change. lakeFS does not collect garbage in
`pathogen-cards` and `scenario-cards`, so pinned commits stay readable.

## Reading

| Endpoint | What it returns |
|---|---|
| `GET /scenario-cards?status=` | the cards in the catalog: `published` (default), `draft` or `all` |
| `GET /scenario-cards/{qid}?version=` | one card, read through DOIP, with its validation result; `document` holds the title and URL of its PDF, if it has one |
| `GET /scenario-cards/{qid}/pdf?version=` | the PDF of the card (`404` if it has none) |
| `GET /scenario-cards/{qid}/pdf/preview.png?version=` | the first page of the PDF as a PNG, 600 pixels wide (`422` if it cannot be rendered); the catalog shows it next to the summary |

The validation of one card has the issues of the document (spec `scenario-card`) and, for a
scenario that pins a pathogen card, those of checking it against that card read at the pinned
commit: the card must be there with the pinned SHA-256, and each record the scenario names must
exist, be about the parameter it fills and fit the scenario's subtype (`pathogen_card_checked`
says whether the card was read). Errors come first.

`resolved` shows what the records say, so that a reader sees the values without opening the pathogen
card: for each parameter that takes a record, the record's `unit`, `summary`, `distribution`,
`reproduction_type`, `subtype`, `context` (country and period), `doi` and, if it has them, `excluded_reason`
or `superseded_by`. A record that is not on the pinned card has `found: false`. It is computed when the card is
read and is not stored; without the pinned card, `resolved` is empty.

```bash
curl -s "$API/scenario-cards?status=all"
curl -s "$API/scenario-cards/Q2455992909918" | jq '.valid, .issues'
```

## Writing

Every change needs the right `scenario-cards`, takes `dry_run=true` (check, write nothing, return the
card) and either commits a valid card or writes nothing (`422` with the issues). Valid means: the card
follows the spec, its record the spec `fdo`, and a pinned pathogen card is in `pathogen-cards` at the
pinned commit with the pinned SHA-256 and has the records the scenario names, about the right parameter
and subtype. Pinning a draft pathogen card is a warning.

| Endpoint | What it does |
|---|---|
| `POST /scenario-cards` | create a card from `{display_name, description, license, card}` (licence default `cc-zero`) |
| `GET /scenario-cards/{qid}/document?version=` | the card and its record as stored, by default at the newest commit, for editing; a restricted card answers `403` unless the user has the `scenario-cards` right |
| `PUT /scenario-cards/{qid}/document?base=` | replace the card by an edited copy (`base`: the version it was downloaded at) |
| `PATCH /scenario-cards/{qid}` | change `display_name`, `description` or `license` of the catalog entry |
| `PUT /scenario-cards/{qid}/pdf?title=&base=` | attach a PDF (the request body, `application/pdf`, at most 20 MiB) or replace the one there |
| `DELETE /scenario-cards/{qid}/pdf?base=` | remove the PDF |
| `POST /scenario-cards/{qid}/publish` | release the card for use |
| `POST /scenario-cards/{qid}/withdraw` | set it back to draft, with `{reason}` |
| `GET /scenario-cards/{qid}/history` | who changed it, when, in which version |

The server keeps these rules:

- The QID comes from `scenario-card-<scenario.id>`; `scenario.id` cannot change.
- A new card is a `draft` with `card_version` 0.1.0; `status` and `card_version` in a sent card are
  ignored.
- Only publish and withdraw change the status. The author decides; there is no review.
- A new card document raises the minor version, a change of the catalog entry the patch version;
  publish and withdraw keep it.
- The record's `prov:wasDerivedFrom` follows the pin; `kernel.modified` is the time of the change.
- A `base` older than the head is refused with `409` if the card changed since then.

Commits carry the user and the operation (`create`, `replace`, `update`, `publish`, `withdraw`, `document`,
`document-remove`).

## The PDF of a card

A card can carry a PDF with a human readable text about the scenario, written elsewhere. It lies in the
folder of the card as `components/scenario-description.pdf` (always this name, one per card), the metadata
record lists it as a component (`mediaType: application/pdf`, `contentSize`, `sha256` of the file), and the card
names it in `scenario.document` (`component`, optional `title`). The server does all three in one commit; a new
card has no PDF, you attach it afterwards. The upload is checked for size (20 MiB), being non-empty and starting
with `%PDF-`, nothing more.

The PDF is informal. It is not pinned and not compared with the card, so it can drift away from it: the author is
responsible for keeping the two in step. A new PDF is a new card document (minor version); every version of the
card keeps the PDF it had (`GET .../pdf?version=`). Replacing the card with `PUT .../document` must keep
`scenario.document` as it is (the title may change); to drop the PDF use `DELETE .../pdf`.
