# Pathogen cards

A pathogen card collects published estimates of epidemiological parameters of one pathogen.
Each estimate is a **record** (`ev-0001`, ...) with its source. The format is the spec
`pathogen-card` of
[episerve_specs](https://github.com/The-EPISERVE-Consortium/episerve_specs/blob/main/src/episerve_specs/specs/pathogen_card/README.md).

## Where cards are stored

A card is two files on the branch `main` of the lakeFS repository `pathogen-cards`
(`LAKEFS_PATHOGEN_CARDS_REPO`):

```text
pp/qq/rr/<QID>/<QID>.fdo.json                  the metadata record (spec fdo)
pp/qq/rr/<QID>/components/pathogen-card.json   the card
```

The QID is derived from the card's name (`pathogen-card-<pathogen>`), which never changes. The
sync flow `sync-ckan-with-lakefs-pathogen-cards` copies the cards into CKAN (group
`type-pathogen-card`); it runs every hour, and the API server starts it after each change.

## Reading

| Endpoint | What it returns |
|---|---|
| `GET /pathogen-cards?status=` | the cards in the catalog: `published` (default), `draft` or `all` |
| `GET /pathogen-cards/{qid}?version=` | one card, read through DOIP, with its validation result and the parameter `categories` |
| `GET /pathogen-cards/{qid}/evidence` | its records in use, with filters `parameter`, `category`, `subtype` (`none` = records without a subtype), `age`, `sex`, `population`, `include_excluded` (also excluded and superseded records), `version`; and the parameter `categories` |
| `GET /pathogen-cards/{qid}/document?version=` | the card and its FDO as stored in lakeFS, by default at the newest commit, which the catalog may not show yet; for editing |

These need no login. `age` selects records of an age group (`context.age_min`..`age_max`) that
contains it. `age_max` is inclusive in whole years: the group 0–4 contains 4.5.

`category` is one of `transmission`, `infection_course`, `clinical_course` and `severity`. The
category follows from the parameter (spec `pathogen-card`, since `episerve_specs` 0.12.0); the
evidence answer lists them in display order under `categories`, each with its `label`,
`grepi_class` (the parameter class of WHO grEPI) and `parameters`.

## Changing

Every change needs the right `pathogen-cards`. The endpoints are listed in the
[API reference](api-reference.md#pathogen-cards). Each one applies the change to the card at
the head of `main`, then the same rules (`app/pathogen_cards/edit.py`):

- new records get the next free `ev-NNNN` id; ids are never reused or renumbered;
- a new record, and a record whose content changed, becomes `unchecked`;
- a card with an unchecked record in use (neither excluded nor superseded) becomes `draft`;
- `card_version` goes up: the minor number when records were added, the patch number otherwise;
  a review alone leaves it;
- `kernel.modified` of the FDO is set to the time of the change.

Then the card and its FDO are validated with `episerve_specs`. An invalid result is refused
with `422` and the issues, and nothing is written. Otherwise both files are committed in one
lakeFS commit whose metadata records the user (`episerve_user`, `episerve_user_id`), the
`operation` and the `records` touched. After that, the sync is started.

`?dry_run=true` applies and validates the change but writes nothing; the answer then also
contains the resulting `card` and `fdo`.

Records are never deleted. A record that must not be used is excluded (`exclude`, with a
reason). A record that reports the same estimate from the same data as another one, e.g. a
preprint and its journal paper, is superseded (`supersede` with `{"by": "ev-0140"}`): it keeps its
review mark and stays in the card, but is no longer used. `include` undoes both, and the
record becomes unchecked. The validation warns about records that probably repeat an earlier
one; the warning appears in `issues` when the repeating record is added.

The answer of every change has `version` (the new commit), `card_version`, `status`,
`status_changed` (e.g. `published -> draft`), `changed` (the ids touched), `valid`, `issues`,
`other_warnings` and `sync`. `issues` holds every error and the warnings of the card itself
and of the records the change touched; `other_warnings` counts the warnings of the other
records.

### Whole-card upload

`PUT /pathogen-cards/{qid}/document?base=<version>` takes a whole edited card and compares it
with the stored one record by record: a record without an id is new, a changed record becomes
unchecked, a missing record is refused (it must be excluded instead), and `review`, `card` and
`conformsTo` of the upload are ignored.

### Concurrent changes

- One lock per card in the server process (the deployment runs one replica), and one lock
  around every commit, because a lakeFS commit takes every uncommitted file of the branch.
- Just before the commit, the server checks that the stored card is still the one it read;
  otherwise `409`.
- The branch must have no uncommitted changes, or the commit would take them along: then the
  change is refused with `409` until an administrator commits or resets them. A failed upload
  or commit is reset.
- A request can name the version it was prepared from (`base`). The change is refused with `409`
  if the card, its title, description or licence, or (for record changes) the named records
  changed since then. `PUT …/document` requires `base`.

### History

`GET /pathogen-cards/{qid}/history?record=` lists the commits that changed the card, newest
first, with user, operation and records, read from the commit metadata. Commits made by hand
(e.g. with `lakectl`) carry no metadata; they are listed with their committer and are included
when a single record is asked for, because they may have changed it.

## Configuration

| Variable | Default |
|---|---|
| `LAKEFS_PATHOGEN_CARDS_REPO` | `pathogen-cards` |
| `PREFECT_PATHOGEN_CARD_SYNC_DEPLOYMENT` | `sync-ckan-with-lakefs-pathogencards/sync-ckan-with-lakefs-pathogen-cards`; empty: the sync is not started |
