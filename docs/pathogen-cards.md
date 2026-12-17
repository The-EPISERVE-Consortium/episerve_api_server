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

To cite a version give the QID, the version and the commit, e.g. `Q8256210769484`, version `1.1`, commit `c3d4…`.

## Reading

| Endpoint | What it returns |
|---|---|
| `GET /pathogen-cards?status=` | the cards in the catalog: `published` (at least one version that is not withdrawn; default), `draft` (none) or `all` |
| `GET /pathogen-cards/{qid}?release=` or `?version=` | one card, read through DOIP, with its validation result, its `releases` and the parameter `categories` |
| `GET /pathogen-cards/{qid}/evidence` | its records in use, with filters `parameter`, `category`, `subtype` (`none` = records without a subtype), `age`, `sex`, `population`, `include_excluded` (also excluded and superseded records), `version`; and the parameter `categories` |
| `GET /pathogen-cards/{qid}/diff?from=1.0&to=1.1` | what changed between two versions: records added, excluded, superseded, included again or changed (with old and new values), and changes to the notes and the rest of the card's content. Without parameters the latest published version against the one before it; `to=working` compares with the card as it is now |
| `GET /pathogen-cards/{qid}/model-parameters?version=` | which models the card can feed: each formalism, its inputs and, per subtype, which are ready (see below) |
| `GET /pathogen-cards/{qid}/model-parameters/{formalism}?subtype=&version=` | the inputs of a formalism from the card, per subtype |
| `GET /pathogen-cards/{qid}/document?version=` | the card and its FDO as stored in lakeFS, by default at the newest commit, which the catalog may not show yet; for editing. A restricted card (`accessRights = restricted`) answers `403` unless the user has the `pathogen-cards` right, at every version |

The card, evidence and model-parameters endpoints read the latest published version that is not withdrawn, and
before the first one the working state. `release=1.1` reads that version, `release=working` the card as it is now and
`version=<commit>` an exact commit. `status` and `card_version` of the answer describe what was read: `published`,
`withdrawn` or `draft`.

These need no login (a restricted card is closed to anonymous readers). `age` selects records of an age group (`context.age_min`..`age_max`) that
contains it. `age_max` is inclusive in whole years: the group 0–4 contains 4.5.

`category` is one of `transmission`, `infection_course`, `clinical_course` and `severity`. The
category follows from the parameter (spec `pathogen-card`, since `episerve_specs` 0.12.0); the
evidence answer lists them in display order under `categories`, each with its `label`,
`grepi_class` (the parameter class of WHO grEPI) and `parameters`.

## Model parameters

A compartmental model needs a few numbers from a card: for example SEIR needs the basic
reproduction number R0, the latent period D_E and the infectious period D_I. The two
`model-parameters` endpoints show which records of a card can supply them
(`app/pathogen_cards/model_parameters.py`). They are computed from the card on every request
and nothing is stored, so the answer for the same `version` is always the same.

| Formalism | Inputs (means) | Rates |
|---|---|---|
| `sir` | R0 (`reproduction_number`, `basic`), D_I (`infectious_period`, days) | β = R0 / D_I, γ = 1 / D_I |
| `seir` | R0, D_E (`latent_period`, days), D_I | β = R0 / D_I, σ = 1 / D_E, γ = 1 / D_I |

`GET …/model-parameters` lists the formalisms with their inputs, rates and the `url` of each,
and per subtype which inputs are `ready`, `missing`, `ambiguous` or `invalid` (`complete`: all
ready).

`GET …/model-parameters/{formalism}` answers per subtype (`?subtype=` for one; `none` for the
records without a subtype). For each input it lists the `candidates`: the records of that
parameter and subtype in use, each with its `value` (the mean in the unit of the input), whether
it is `usable`, the `problems` that prevent it and `warnings`. The input's `status`:

| Status | Meaning |
|---|---|
| `ready_from_evidence` | exactly one record can be used; it is the `suggestion`, with its `value` |
| `ambiguous` | several records can be used; the user chooses one. Records are never averaged |
| `invalid` | there are records, but none can be used (see their `problems`) |
| `missing` | the card has no record of this parameter for the subtype |

The rules:

- only records in use (neither excluded nor superseded), and only of the subtype asked for: no
  falling back to `ancestral` or between `beta`, `gamma` and `beta-gamma`;
- only a mean; a record with only a median is not used;
- R0 only from a record with `reproduction_type: basic`;
- the unit must be the input's (`%` becomes a proportion); a duration must be greater than 0, a
  value finite and not negative;
- warnings for a record that is unchecked or lacks location or study dates; for the subtype, when
  suggestions come from the same data (`data_group`) or from different studies.

`derived` holds the rates computed from the suggestions, `null` while an input has none.
`unused` lists the subtype's other records in use (e.g. incubation period), which the
formalism does not take. `rules` is the version of these rules; it goes up when a rule
changes, because the same card version may then give a different answer. An unknown formalism
is `404`, an unknown subtype `422`; both answers name the known ones.

From these values to a model's `config.json`: the model card links its parameters to card
parameters (`pathogenParameter`, see `GET /models`); the remaining settings (population,
initial states, days, replicates) come from the user, and `POST /models/{model}/check-config`
checks the result.

## Changing

Every change needs the right `pathogen-cards`. The endpoints are listed in the
[API reference](api-reference.md#pathogen-cards). Each one applies the change to the card at
the head of `main`, then the same rules (`app/pathogen_cards/edit.py`):

- new records get the next free `ev-NNNN` id; ids are never reused or renumbered;
- a new record, and a record whose content changed, becomes `unchecked`;
- a change of the card's content, including review marks, makes the card `draft`; `card_version` changes
  only by publishing;
- publishing is refused while a record in use (neither excluded nor superseded) is unchecked;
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
