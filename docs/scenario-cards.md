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

## Versions

A card is edited in place and published in versions.

- **Draft**: the card has never been published. It is visible, with `status=draft` or `all`.
- **Publishing** freezes the card as it is as the next version: `1.0` first, then `1.1` (`?bump=minor`, the
  default) or `2.0` (`?bump=major`). A published version never changes.
- **Editing** a published card changes only the working state. The card file becomes `draft`, the published
  versions stay, and the catalog says `unpublished_changes`. Title, description and licence are not part of a version.
- **Withdrawing** marks one version as not to be used, with a reason (`{"version": "1.0", "reason": "..."}`). It stays
  readable, so references to it keep working. A withdrawal cannot be undone, and a version number is never reused.

The versions are recorded in the card's metadata record as `profile.episerveReleases`: per version `version`, the
lakeFS `commit` that holds it, the `sha256` of the card file there, `published_at` and, if withdrawn, `withdrawn`
(`at`, `reason`). Publishing makes two commits: the card marked `published` with its `card_version`, then this entry
naming that commit. If the second one fails, publishing again completes it. The list is read from the record at the
head. Both kinds of card use the same code, `app/card_releases.py`.

To cite a version give the QID, the version and the commit, e.g. `Q2455992909918`, version `1.1`, commit `c3d4…`.

A scenario is published only if the pathogen card it pins is pinned at a published version that is not withdrawn:
`pathogen.card` then names `version`, and `commit` and `sha256` are those of that version. If the pinned version is
withdrawn later, the scenario stays readable and its `issues` carry a warning with the reason.

## Reading

| Endpoint | What it returns |
|---|---|
| `GET /scenario-cards?status=` | the cards in the catalog: `published` (at least one version that is not withdrawn; default), `draft` (none) or `all` |
| `GET /scenario-cards/{qid}?release=` or `?version=` | one card with its validation result and its `releases`: by default the latest published version, before the first one the working state; `release=1.1`, `release=working` or `version=<commit>` for another one. `document` holds the title and URL of its PDF, if it has one |
| `GET /scenario-cards/{qid}/model-parameters/{formalism}?release=` or `?version=` | the inputs of `sir` or `seir` from the scenario and its starting state, see [Model parameters](#model-parameters) |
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

## Model parameters

`GET /scenario-cards/{qid}/model-parameters/{formalism}` (`sir` or `seir`; `app/scenario_cards/model_parameters.py`)
gives what a compartmental model needs from the scenario: R0, the latent period D_E (SEIR only) and the
infectious period D_I, and the starting state. It is the counterpart of the
[pathogen card endpoint](pathogen-cards.md#model-parameters), with the same inputs, units and rates. A pathogen
card holds many estimates and the user has to choose; a scenario has already chosen, so nothing is suggested or
averaged. It is computed on every request and nothing is stored. `release`/`version` pick the card as for
`GET /scenario-cards/{qid}`; check the card's `status`, a `draft` is not released.

Each entry of `parameters` has the `status`:

| Status | Meaning |
|---|---|
| `ready` | the scenario names a record of the pinned pathogen card (read at the pinned commit) and it can be used; `source` has the record and its DOI |
| `ready_manual` | the value is set by hand; `source.text` is its source, and an "Assumption: ..." gets the warning `an assumption, not an estimate` |
| `invalid` | the value cannot be used; `problems` says why |
| `missing` | the scenario does not give this parameter |

The rules are those of the pathogen card (the unit of the input, `%` becomes a proportion, R0 only
`reproduction_type: basic`, a duration greater than 0), with these differences: a record with only a median is used
as the value, with the warning `the record gives only a median; it is used as the value`, because the author of
the scenario chose that record; a record that is excluded or superseded on the pinned card, is not there or is
about another parameter is `invalid`; without the pinned card every record is `invalid`, while hand-set values
still count. `complete` is true when every input has a value, `derived` holds the rates (`null` while an input has
none) and `rules` is the version of these rules.

`start` is the starting state: `population`, `initial` (fraction of the population in each state, weighted by
`age_shares` when the card has age groups) and `effective_susceptible`, the fraction that can be infected: those not
yet in a state, less the protected. Protection is `population.protection.infection` if the card gives it, otherwise
the coverage times the effectiveness against infection of each vaccination level
(`effective_susceptible_basis` names which). A compartmental model without a protected state cannot use the
vaccination itself. `vaccination` gives the protection as one vaccinated share for a model with a vaccine: `coverage`
(the share vaccinated) and `efficacy` (the share of them fully protected). One vaccination level gives its own
coverage and effectiveness against infection, weighted by `age_shares`; several levels, or `population.protection`,
give the overall protected share as `coverage` with `efficacy` 1, which protects the same number of people. It is
`null` without vaccination or protection. `not_used` lists what a compartmental model leaves out (age groups,
vaccination and protection beyond that one share, severity and hospital stay). An unknown formalism is `404`.

```bash
curl -s "$API/scenario-cards/Q4681400746424/model-parameters/seir" | jq '.complete, .derived, .start'
episerve scenario-card model-parameters Q4681400746424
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
| `POST /scenario-cards/{qid}/publish?bump=` | publish the card as it is as its next version (`minor` or `major`) |
| `POST /scenario-cards/{qid}/withdraw` | withdraw one published version, with `{version, reason}` |
| `GET /scenario-cards/{qid}/history` | who changed it, when, in which version |

The server keeps these rules:

- The QID comes from `scenario-card-<scenario.id>`; `scenario.id` cannot change.
- A new card is a `draft` without a `card_version`; `status` and `card_version` in a sent card are
  ignored.
- A change of the card or of its PDF makes it a `draft`; a change of title, description or licence does not.
  An upload that changes nothing makes no commit.
- Versions are made by publishing. The author decides; there is no review.
- The record's `prov:wasDerivedFrom` follows the pin; `kernel.modified` is the time of the change.
- A `base` older than the head is refused with `409` if the card changed since then.

Commits carry the user and the operation (`create`, `replace`, `update`, `publish`, `withdraw`, `document`,
`document-remove`, `release`).

## The PDF of a card

A card can carry a PDF with a human readable text about the scenario, written elsewhere. It lies in the
folder of the card as `components/scenario-description.pdf` (always this name, one per card), the metadata
record lists it as a component (`mediaType: application/pdf`, `contentSize`, `sha256` of the file), and the card
names it in `scenario.document` (`component`, optional `title`). The server does all three in one commit; a new
card has no PDF, you attach it afterwards. The upload is checked for size (20 MiB), being non-empty and starting
with `%PDF-`, nothing more.

The PDF is informal. It is not pinned and not compared with the card, so it can drift away from it: the author is
responsible for keeping the two in step. A new PDF makes the card a draft; every version of the
card keeps the PDF it had (`GET .../pdf?version=`). Replacing the card with `PUT .../document` must keep
`scenario.document` as it is (the title may change); to drop the PDF use `DELETE .../pdf`.
