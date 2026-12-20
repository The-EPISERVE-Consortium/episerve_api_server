from datetime import date
from pydantic import BaseModel, Field, model_validator
from typing import Any, Literal


class ProcessedDataset(BaseModel):
    qid: str
    name: str
    description: str
    source_url: str
    data_path: str
    last_modified: str
    metadata_created: str
    doip_url: str


class Model(BaseModel):
    qid: str = ""
    name: str
    docker_image: str
    docker_tag: str
    description: str
    doip_url: str = ""
    git_repo: str = ""
    docker_image_created: str = ""
    # Sections of the model card (spec model-card v1 of episerve_specs); None when the card has none.
    task: dict[str, Any] | None = None
    parameters: dict[str, Any] | None = None   # JSON Schema of config.json
    inputs: list[dict[str, Any]] | None = None
    outputs: list[dict[str, Any]] | None = None
    resources: dict[str, Any] | None = None
    documentation: dict[str, Any] | None = None
    card_valid: bool | None = None             # None: not checked
    card_issues: list[dict[str, Any]] = []


class PathogenCard(BaseModel):
    """A pathogen card as the catalog lists it: its latest published version, or its working state before the first one."""

    qid: str
    name: str
    description: str = ""
    status: str                          # draft, published or (a version read by number or commit) withdrawn
    card_version: str = ""               # the published version, e.g. 1.1; empty for a draft that was never published
    releases: list[dict[str, Any]] = []  # the published versions, oldest first: version, commit, sha256, published_at, withdrawn
    unpublished_changes: bool = False    # the card was changed after its latest published version
    species: str = ""
    ncbi_taxon: str = ""
    subtypes: list[str] = []
    parameters: list[str] = []           # covered by the records that are not excluded
    record_count: int = 0
    license: str = ""
    access: str = ""
    card_valid: bool | None = None       # None: not checked
    last_modified: str = ""
    version: str = ""                    # lakeFS commit the catalog links to
    card_url: str = ""
    doip_url: str = ""


class PathogenCardDocument(PathogenCard):
    """A card with its document (spec pathogen-card of episerve_specs) at ``version``."""

    card: dict[str, Any]
    valid: bool
    issues: list[dict[str, Any]] = []
    categories: list[dict[str, Any]] = []    # the parameter categories, in display order


class ScenarioCard(BaseModel):
    """A scenario card as the catalog lists it: its latest published version, or its working state before the first one."""

    qid: str
    name: str
    description: str = ""
    status: str                          # draft, published or (a version read by number or commit) withdrawn
    card_version: str = ""               # the published version, e.g. 1.1; empty for a draft that was never published
    releases: list[dict[str, Any]] = []  # the published versions, oldest first: version, commit, sha256, published_at, withdrawn
    unpublished_changes: bool = False    # the card was changed after its latest published version
    scenario_id: str = ""
    start_date: str = ""
    data_cutoff: str = ""
    purpose: str = ""
    location: str = ""                   # scheme:code
    pathogen: str = ""
    pathogen_card_qid: str = ""          # empty for a scenario without a pathogen card
    pathogen_card_commit: str = ""
    subtype: str = ""
    parameters: list[str] = []
    population: int | None = None
    age_groups: int = 0                  # number of age groups; 0: none
    initial_states: list[str] = []
    license: str = ""
    access: str = ""
    card_valid: bool | None = None       # None: not checked
    last_modified: str = ""
    version: str = ""                    # lakeFS commit the catalog links to
    card_url: str = ""
    doip_url: str = ""


class ScenarioCardDocument(ScenarioCard):
    """A scenario card with its document (spec scenario-card of episerve_specs) at ``version``.

    ``issues`` holds the issues of the document and, for a scenario that pins a pathogen card, those of
    checking it against that card at the pinned commit (``pathogen_card_checked``).
    """

    card: dict[str, Any]
    valid: bool
    issues: list[dict[str, Any]] = []
    pathogen_card_checked: bool = False
    resolved: dict[str, dict[str, Any]] = {}   # parameter -> the pinned card's record it takes (unit, summary, source ...)
    document: dict[str, Any] | None = None     # the card's PDF, if it has one: title and url (informal, see the docs)


class PathogenCardEvidence(BaseModel):
    qid: str
    status: str
    card_version: str = ""
    version: str = ""
    records: list[dict[str, Any]]
    categories: list[dict[str, Any]] = []    # the parameter categories, in display order


class CardDiffSide(BaseModel):
    """One of the two compared states of a card."""

    release: str                         # the version, e.g. 1.0, or "working"
    status: str                          # published, withdrawn or draft
    commit: str


class PathogenCardDiff(BaseModel):
    qid: str
    from_: CardDiffSide = Field(alias="from")
    to: CardDiffSide
    fields: list[dict[str, Any]]         # changes outside the records: {field, old, new}
    records: list[dict[str, Any]]        # {id, change, about, fields} or, for added and removed ones, {id, change, record}


class ModelInput(BaseModel):
    """A card parameter a formalism needs."""

    parameter: str
    symbol: str                          # e.g. R0, D_E
    statistic: Literal["mean"]
    reproduction_type: str | None = None
    unit: str                            # days or 1


class ModelRate(BaseModel):
    name: str                            # e.g. beta
    formula: str                         # e.g. R0 / D_I


class ModelParameterCandidate(BaseModel):
    """A record of the card that matches an input, and whether it can fill it."""

    id: str | None
    value: float | None                  # the mean in the unit of the input; None if not usable
    usable: bool
    problems: list[str] = []             # why it cannot be used
    warnings: list[str] = []             # what to know before using it
    data_group: str | None = None
    record: dict[str, Any]


class ModelParameter(ModelInput):
    status: Literal["missing", "ambiguous", "invalid", "ready_from_evidence"]
    suggestion: str | None = None        # the record id, when exactly one record can be used
    value: float | None = None           # its value
    warnings: list[str] = []
    candidates: list[ModelParameterCandidate] = []


class ModelParametersOfSubtype(BaseModel):
    subtype: str                         # a subtype id of the card, or none
    name: str = ""                       # its name in the card
    complete: bool                       # every input has a suggestion
    parameters: list[ModelParameter]
    derived: dict[str, float | None]     # the rates from the suggestions; None while an input is missing
    warnings: list[str] = []             # about the suggestions together, e.g. from the same data
    unused: list[dict[str, Any]] = []    # records of the subtype the formalism does not use


class ModelParametersReadiness(BaseModel):
    subtype: str
    name: str = ""
    complete: bool
    ready: list[str] = []
    missing: list[str] = []
    ambiguous: list[str] = []
    invalid: list[str] = []


class _Formalism(BaseModel):
    formalism: str                       # e.g. seir
    rules: str                           # version of the selection rules
    description: str
    inputs: list[ModelInput]
    rates: list[ModelRate]


class _CardAt(BaseModel):
    qid: str
    status: str                          # draft or published
    card_version: str = ""
    version: str = ""                    # lakeFS commit the card was read at


class PathogenCardFormalism(_Formalism):
    url: str                             # its model-parameters endpoint
    subtypes: list[ModelParametersReadiness]


class PathogenCardModelOverview(_CardAt):
    formalisms: list[PathogenCardFormalism]


class PathogenCardModelParameters(_CardAt, _Formalism):
    subtypes: list[ModelParametersOfSubtype]


class ScenarioModelParameter(ModelInput):
    status: Literal["ready", "ready_manual", "invalid", "missing"]
    value: float | None = None
    source: dict[str, Any] | None = None  # {type: record, record, doi} or {type: manual, text}
    problems: list[str] = []             # why the value cannot be used (status invalid or missing)
    warnings: list[str] = []


class ScenarioModelStart(BaseModel):
    population: int | None = None
    age_groups: int | None = None        # the number of age groups, when there is more than one
    initial: dict[str, float] = {}       # fraction of the population in each state other than susceptible
    effective_susceptible: float         # the fraction that can be infected, from protection or vaccination
    effective_susceptible_basis: str
    vaccination: dict[str, Any] | None = None   # {coverage, efficacy, basis}: the protection as one vaccinated share
    not_used: list[str] = []             # what a compartmental model leaves out


class ScenarioCardModelParameters(_CardAt, _Formalism):
    pathogen_card: dict[str, Any] | None = None   # the pinned card: qid, version, commit
    subtype: str | None = None
    complete: bool                       # every input has a value
    parameters: list[ScenarioModelParameter]
    derived: dict[str, float | None]     # the rates from the values; None while an input has none
    warnings: list[str] = []
    start: ScenarioModelStart


class PathogenCardCreate(BaseModel):
    """A new card: its name gives the QID; the server adds status, version, record ids and the FDO."""

    name: str                            # pathogen-card-<pathogen>, never changes
    display_name: str                    # the title in the catalog
    description: str = ""
    license: str                         # a catalog licence id, e.g. cc-by
    card: dict[str, Any]                 # pathogen, diseases, subtypes, records, notes


class PathogenCardReason(BaseModel):
    reason: str


class CardWithdraw(BaseModel):
    version: str                         # the published version to withdraw, e.g. 1.0
    reason: str


class PathogenCardSupersede(BaseModel):
    by: str                              # the id of the record that replaces it


class PathogenCardReview(BaseModel):
    records: list[str]
    result: Literal["checked", "unchecked"] = "checked"


class PathogenCardSubtype(BaseModel):
    id: str
    name: str


class PathogenCardSubtypeName(BaseModel):
    name: str


class PathogenCardChange(BaseModel):
    """The result of a write: the same ``version``, ``status``, ``valid`` and ``issues`` as a read."""

    qid: str
    version: str                         # the lakeFS commit with the change (the head, if nothing changed)
    card_version: str = ""
    status: str
    status_changed: str | None = None    # e.g. "published -> draft"
    releases: list[dict[str, Any]] = []  # the published versions of the card
    release: dict[str, Any] | None = None    # with publish: the version; cite it as qid + version + commit
    operation: str
    changed: list[str] = []              # ids of the records added or changed ("card", "subtypes" for others)
    valid: bool
    issues: list[dict[str, Any]] = []    # errors, and the warnings of the card and of the records changed
    other_warnings: int = 0              # warnings of the other records (all listed by GET /pathogen-cards/{qid})
    dry_run: bool = False
    sync: str = ""                       # whether the catalog sync was started
    card: dict[str, Any] | None = None   # with dry_run: the card as it would be stored
    fdo: dict[str, Any] | None = None


class PathogenCardStored(BaseModel):
    """A card and its metadata record as stored in lakeFS, for editing."""

    qid: str
    version: str                         # pass it as base when uploading the edited card
    status: str
    card_version: str = ""
    card: dict[str, Any]
    fdo: dict[str, Any]


class PathogenCardHistoryEntry(BaseModel):
    version: str
    at: int                              # Unix time
    message: str
    user: str
    operation: str = ""
    records: list[str] = []


class ScenarioCardCreate(BaseModel):
    """A new scenario card: the QID comes from its scenario.id; the server adds status, version and the FDO."""

    display_name: str                    # the title in the catalog
    description: str = ""
    license: str = "cc-zero"             # a catalog licence id
    card: dict[str, Any]                 # scenario, pathogen, population (spec scenario-card)


class ScenarioCardChange(BaseModel):
    """The result of a write: the same ``version``, ``status``, ``valid`` and ``issues`` as a read."""

    qid: str
    version: str                         # the lakeFS commit with the change (with dry_run: the head)
    card_version: str = ""
    status: str
    status_changed: str | None = None    # e.g. "draft -> published"
    releases: list[dict[str, Any]] = []  # the published versions of the card
    release: dict[str, Any] | None = None    # with publish: the version; cite it as qid + version + commit
    operation: str
    valid: bool
    issues: list[dict[str, Any]] = []    # warnings (a change with errors is refused)
    dry_run: bool = False
    sync: str = ""                       # whether the catalog sync was started
    card: dict[str, Any] | None = None   # with dry_run: the card as it would be stored
    fdo: dict[str, Any] | None = None


class ScenarioCardHistoryEntry(BaseModel):
    version: str
    at: int                              # Unix time
    message: str
    user: str
    operation: str = ""


class Publication(BaseModel):
    """A publication as the catalog lists it."""

    qid: str
    title: str
    authors: list[str] = []
    year: int | None = None
    publication_type: str = ""
    venue: str = ""
    doi: str = ""
    keywords: list[str] = []             # ids of the keyword vocabulary (GET /publications/keywords)
    record_version: str = ""
    license: str = ""
    access: str = ""
    valid: bool | None = None            # None: not checked
    last_modified: str = ""
    version: str = ""                    # lakeFS commit the catalog links to
    record_url: str = ""
    doip_url: str = ""


class PublicationDocument(Publication):
    """A publication with its record (spec publication of episerve_specs) at ``version``."""

    record: dict[str, Any]
    issues: list[dict[str, Any]] = []


class Keyword(BaseModel):
    """A term of the controlled keyword vocabulary."""

    id: str
    label: dict[str, str]                # en, de
    synonyms: list[str] = []
    broader: str | None = None           # id of the wider term


class PublicationCreate(BaseModel):
    """A new publication: the QID comes from ``publication.id`` (with a DOI: the DOI), the server adds the version and the FDO."""

    publication: dict[str, Any]          # title, authors, year, ... (spec publication); id is derived when left out
    keywords: list[str] = []             # ids from GET /publications/keywords
    license: str = "cc-zero"             # a catalog licence id for the metadata


class PublicationImport(BaseModel):
    """A new publication from the metadata Crossref holds for a DOI."""

    doi: str                             # 10.xxxx/yyyy, or a doi.org link
    keywords: list[str] = []
    license: str = "cc-zero"


class PublicationKeywords(BaseModel):
    keywords: list[str]                  # replaces the keywords of the publication


class PublicationChange(BaseModel):
    """The result of a write."""

    qid: str
    version: str                         # the lakeFS commit with the change (with dry_run: the head)
    record_version: str = ""
    operation: str
    valid: bool
    issues: list[dict[str, Any]] = []    # warnings (a change with errors is refused)
    dry_run: bool = False
    sync: str = ""                       # whether the catalog sync was started
    record: dict[str, Any] | None = None  # with dry_run: the record as it would be stored
    fdo: dict[str, Any] | None = None     # (for a delete: as it is stored now)


class PublicationHistoryEntry(BaseModel):
    version: str
    at: int                              # Unix time
    message: str
    user: str
    operation: str = ""


class ConfigCheckRequest(BaseModel):
    config: dict[str, Any]


class ConfigCheckResult(BaseModel):
    model: str
    qid: str = ""
    valid: bool | None              # None: the model card declares no parameters, so nothing was checked
    problems: list[str] = []        # same messages as POST /model-runs
    config: dict[str, Any]          # the config with the declared defaults filled in


class SpecInfo(BaseModel):
    versions: list[str]
    schemas: dict[str, str]         # version -> schema URL (the value of a document's conformsTo)


class ValidationIssue(BaseModel):
    severity: str                   # error | warning
    path: str                       # where in the document, "/"-separated; "" = the whole document
    message: str


class ValidationResult(BaseModel):
    spec: str
    version: str
    schema_: str = Field(alias="schema", serialization_alias="schema")
    valid: bool                     # no errors (warnings are allowed)
    validator: str
    issues: list[ValidationIssue]


class ModelRunRequest(BaseModel):
    """Parameters for a tagged or digest-pinned model run."""

    model_image: str
    model_tag: str = "latest"
    model_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    input_data_files: list[list[str]]
    config: dict[str, Any]
    data_transformation_sql: list[str] | None = None

    @model_validator(mode="after")
    def validate_image_digest(self):
        """Reject malformed embedded digests and conflicting snapshot selections.

        Returns:
            Validated run request.

        Raises:
            ValueError: The embedded digest is invalid or conflicts with the field.
        """
        import re

        if "@" in self.model_image:
            embedded = self.model_image.split("@", 1)[1]
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", embedded):
                raise ValueError("Invalid embedded image digest")
            if self.model_digest is not None and self.model_digest != embedded:
                raise ValueError("Embedded image digest conflicts with model_digest")
        return self


class ModelRunResponse(BaseModel):
    run_id: str
    prefect_flow_run_id: str
    status: str


class ModelRunDryRunResponse(BaseModel):
    dry_run: bool = True
    valid: bool = True
    config_checked: bool
    warnings: list[str]


class ModelRunStatus(BaseModel):
    model_image: str = ""
    model_digest: str | None = None
    model_source_revision: str | None = None
    executed_by: str = ""  # pseudonym ``episerve_user_<id>`` of who executed the run (empty for older runs)
    run_id: str
    qid: str
    model_name: str
    docker_tag: str
    status: str
    run_timestamp: str
    computation_time: str
    input_files: list[str]
    output_files: list[str]
    doip_url: str
    input_sources: list[str] = []  # everything the run read, with versions (from its provenance)


class FilterIn(BaseModel):
    """One equality filter of a benchmark's series: ``column = value``."""

    column: str
    value: str


class CovariateIn(BaseModel):
    """A further data source of a benchmark; its columns are added to the model input."""

    name: str
    dataset_qid: str
    date_column: str
    columns: list[str]
    filters: list[FilterIn] = []
    aggregation: str = "mean"   # mean | sum | last


class BenchmarkOut(BaseModel):
    created_by: str | None = None  # the display name of the user who created it, if known
    id: int
    qid: str | None = None  # the QID of its object in lakeFS (a draft's from creation on); null: a private draft
    name: str
    state: str
    description: str | None = None
    dataset_qid: str
    target_column: str
    date_column: str
    filter_column: str | None  # the first filter (kept for older clients); all of them are in ``filters``
    filter_value: str | None
    filters: list[FilterIn] = []
    covariates: list[CovariateIn] = []
    generated_files: dict | None = None  # with covariates, once final: the generated input and reference files
    test_start: str
    test_end: str
    history_start: str | None = None
    history_end: str | None = None
    input_filename: str = "input.parquet"
    prediction_length: int | None = None
    truth_points: int | None = None
    data_commit: str | None = None
    entry_count: int | None = None
    created_at: str
    finalized_at: str | None = None
    retired_at: str | None


class BenchmarkCreate(BaseModel):
    name: str
    description: str | None = None
    dataset_qid: str
    target_column: str
    date_column: str
    test_start: date
    test_end: date
    filter_column: str | None = None
    filter_value: str | None = None
    filters: list[FilterIn] | None = None  # any number; when given it is used instead of filter_column / filter_value
    covariates: list[CovariateIn] = []
    history_start: date | None = None
    history_end: date | None = None
    input_filename: str = "input.parquet"


class DescriptionIn(BaseModel):
    description: str | None = Field(default=None, max_length=4000)


class BenchmarkPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    dataset_qid: str | None = None
    target_column: str | None = None
    date_column: str | None = None
    test_start: date | None = None
    test_end: date | None = None
    filter_column: str | None = None
    filter_value: str | None = None
    filters: list[FilterIn] | None = None  # replaces all filters (an empty list removes them)
    covariates: list[CovariateIn] | None = None  # replaces all covariates (an empty list removes them)
    history_start: date | None = None
    history_end: date | None = None
    input_filename: str | None = None


class CheckReportOut(BaseModel):
    ok: bool
    problems: list[str]
    warnings: list[str]
    data_commit: str | None = None
    component_name: str | None = None
    truth_points: int | None = None
    history_end: str | None = None
    last_history_date: str | None = None
    prediction_length: int | None = None
    frequency_days: int | None = None
    columns: list[str] | None = None          # with covariates: the columns of the generated input file
    missing: dict[str, float] | None = None   # share of empty values per covariate column
    input_rows: int | None = None


class RunSpecOut(BaseModel):
    benchmark_id: int
    dataset_qid: str
    data_commit: str
    input_data_files: list[list[str]]
    data_transformation_sql: list[str]
    config: dict[str, Any]
    test_start: str
    test_end: str
    input_columns: list[str] | None = None    # with covariates: the columns of the generated input file
    date_column: str | None = None
    target_column: str | None = None
    covariate_columns: list[str] | None = None


class EntryCreate(BaseModel):
    run_qid: str


class EntryCreated(BaseModel):
    entry_id: int


class BenchmarkEntryOut(BaseModel):
    rank: int
    entry_id: int | None
    run_qid: str
    model_name: str
    docker_tag: str
    params: dict[str, Any]
    used_columns: list[str] | None = None   # the input columns the model got to see (null: not recorded)
    history_start: str | None
    history_end: str
    run_timestamp: str
    n_scored: int
    n_expected: int
    metrics: dict[str, float | None]
    points: list[dict[str, Any]]
    truth_commit: str
    truth_as_of: str
    scored_at: str


class BenchmarkLeaderboardOut(BaseModel):
    benchmark: BenchmarkOut
    rank_by: str
    best: str | None
    entries: list[BenchmarkEntryOut]
