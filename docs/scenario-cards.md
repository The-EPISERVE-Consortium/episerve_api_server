# Scenario cards

A scenario card describes the world at the start of a simulation (t₀): the pathogen with its
parameter values, the population and the initial state. Each value comes from a record of a
pathogen card, pinned to one commit, or is set by hand with its source. The format is the spec
`scenario-card` of
[episerve_specs](https://github.com/The-EPISERVE-Consortium/episerve_specs/blob/main/src/episerve_specs/specs/scenario_card/README.md).
Runs cannot start from a scenario yet; until then scenario cards are documents.

## Where cards are stored

A card is two files on the branch `main` of the lakeFS repository `scenario-cards`:

```text
pp/qq/rr/<QID>/<QID>.fdo.json                  the metadata record (spec fdo)
pp/qq/rr/<QID>/components/scenario-card.json   the card
```

The record's `profile.name` is `scenario-card-<scenario.id>`, and the QID is derived from it, so a
scenario's id never changes. A scenario that pins a pathogen card names it in the record's
`provenance.prov:wasDerivedFrom` as `{"@id": <QID>, "schema:name": "pathogen-card.json",
"schema:version": <commit>}`, which the lineage shows. Cards are written by hand; the sync flow
`sync-ckan-with-lakefs-scenario-cards` copies them into CKAN (group `type-scenario-card`) every
hour. lakeFS does not collect garbage in `pathogen-cards` and `scenario-cards`, so pinned commits
stay readable.

## Reading

| Endpoint | What it returns |
|---|---|
| `GET /scenario-cards?status=` | the cards in the catalog: `published` (default), `draft` or `all` |
| `GET /scenario-cards/{qid}?version=` | one card, read through DOIP, with its validation result |

The validation of one card has the issues of the document (spec `scenario-card`) and, for a
scenario that pins a pathogen card, those of checking it against that card read at the pinned
commit: the card must be there with the pinned SHA-256, and each record the scenario names must
exist, be about the parameter it fills and fit the scenario's subtype (`pathogen_card_checked`
says whether the card was read). Errors come first.

```bash
curl -s "$API/scenario-cards?status=all"
curl -s "$API/scenario-cards/Q2455992909918" | jq '.valid, .issues'
```
