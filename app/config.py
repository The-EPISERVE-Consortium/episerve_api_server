import os


class Settings:
    # lakeFS
    lakefs_url: str = os.environ.get("LAKEFS_URL", "https://lake-episerve.zib.de")
    lakefs_access_key: str = os.environ.get("LAKEFS_ACCESS_KEY", "")
    lakefs_secret_key: str = os.environ.get("LAKEFS_SECRET_KEY", "")
    lakefs_raw_repo: str = os.environ.get("LAKEFS_RAW_REPO", "data-raw")
    lakefs_processed_repo: str = os.environ.get("LAKEFS_PROCESSED_REPO", "data-processed")
    lakefs_model_runs_repo: str = os.environ.get("LAKEFS_MODEL_RUNS_REPO", "model-runs")
    lakefs_models_repo: str = os.environ.get("LAKEFS_MODELS_REPO", "models")
    # the repository for the generated input and reference files of benchmarks with covariates
    lakefs_benchmarks_repo: str = os.environ.get("LAKEFS_BENCHMARKS_REPO", "benchmarks")
    # the repository of the pathogen cards (written by the pathogen card endpoints)
    lakefs_pathogen_cards_repo: str = os.environ.get("LAKEFS_PATHOGEN_CARDS_REPO") or "pathogen-cards"
    # the repository of the publications (written by the publication endpoints)
    lakefs_publications_repo: str = os.environ.get("LAKEFS_PUBLICATIONS_REPO") or "publications"
    # the repository of the scenario cards (written by the scenario card endpoints)
    lakefs_scenario_cards_repo: str = os.environ.get("LAKEFS_SCENARIO_CARDS_REPO") or "scenario-cards"
    lakefs_branch: str = os.environ.get("LAKEFS_BRANCH", "main")

    # contact address sent to Unpaywall when looking for the full text of a publication; empty: Unpaywall is not asked
    unpaywall_email: str = os.environ.get("UNPAYWALL_EMAIL", "")

    # CKAN
    ckan_url: str = os.environ.get("CKAN_URL") or "https://data.episerve.zib.de"

    # Prefect
    prefect_api_url: str = os.environ.get("PREFECT_API_URL", "")
    prefect_api_key: str = os.environ.get("PREFECT_API_KEY", "")
    prefect_model_runner_deployment: str = (
        os.environ.get("PREFECT_MODEL_RUNNER_DEPLOYMENT") or "model-pipeline/model-runner"
    )
    prefect_orchestrator_deployment: str = (
        os.environ.get("PREFECT_ORCHESTRATOR_DEPLOYMENT")
        or "blackboard-orchestrator/blackboard-orchestrator"
    )
    # started after a pathogen card changed, so the catalog shows the change at once; empty: not started
    prefect_pathogen_card_sync_deployment: str = os.environ.get(
        "PREFECT_PATHOGEN_CARD_SYNC_DEPLOYMENT",
        "sync-ckan-with-lakefs-pathogencards/sync-ckan-with-lakefs-pathogen-cards",
    )
    # started after a scenario card changed; empty: not started
    prefect_scenario_card_sync_deployment: str = os.environ.get(
        "PREFECT_SCENARIO_CARD_SYNC_DEPLOYMENT",
        "sync-ckan-with-lakefs-scenariocards/sync-ckan-with-lakefs-scenario-cards",
    )
    # started after a benchmark object changed in lakeFS (a draft created, edited, published or deleted); empty: not started
    prefect_benchmark_sync_deployment: str = os.environ.get(
        "PREFECT_BENCHMARK_SYNC_DEPLOYMENT",
        "sync-ckan-with-lakefs-benchmarks/sync-ckan-with-lakefs-benchmarks",
    )
    # started after a publication changed; empty: not started
    prefect_publication_sync_deployment: str = os.environ.get(
        "PREFECT_PUBLICATION_SYNC_DEPLOYMENT",
        "sync-ckan-with-lakefs-publications/sync-ckan-with-lakefs-publications",
    )
    # started a few minutes after a pathogen card or a publication changed, once the entry is in the catalog:
    # it rebuilds the citation index (who cites which publication); empty: not started
    prefect_citations_sync_deployment: str = os.environ.get(
        "PREFECT_CITATIONS_SYNC_DEPLOYMENT",
        "sync-ckan-with-lakefs-citations/sync-ckan-with-lakefs-citations",
    )
    # how long after the change the citation run starts: the sync of the entry itself must be done first
    citations_sync_delay_seconds: int = int(os.environ.get("CITATIONS_SYNC_DELAY_SECONDS") or 180)
    # Public UI base for linking to a flow run: <base>/runs/flow-run/<id>.
    # NOT derived from PREFECT_API_URL -- in-cluster that's an internal
    # service address, and this deployment serves its UI under "/v2".
    prefect_ui_url: str = (
        os.environ.get("PREFECT_UI_URL") or "https://prefect.episerve.zib.de/v2"
    ).rstrip("/")

    # DOIP server
    doip_url: str = os.environ.get("DOIP_URL") or "https://doip.episerve.zib.de"

    # Blackboard (agent_blackboard.task_runs -- same MariaDB instance as
    # dataset-downloader's episerve-raw-data, separate DB + scoped user)
    mariadb_host: str = os.environ.get("MARIADB_HOST", "")
    blackboard_db: str = os.environ.get("BLACKBOARD_DB", "agent_blackboard")
    blackboard_user: str = os.environ.get("BLACKBOARD_USER", "")
    blackboard_password: str = os.environ.get("BLACKBOARD_PASSWORD", "")

    # Benchmarks (leaderboard) -- own database on the same MariaDB instance. Until a
    # dedicated user exists, the blackboard credentials are used.
    benchmarks_db: str = os.environ.get("BENCHMARKS_DB") or "benchmarks"
    benchmarks_user: str = os.environ.get("BENCHMARKS_USER") or os.environ.get("BLACKBOARD_USER", "")
    benchmarks_password: str = os.environ.get("BENCHMARKS_PASSWORD") or os.environ.get("BLACKBOARD_PASSWORD", "")

    # Optional bearer token for process log ingestion.
    process_log_token: str = os.environ.get("EPISERVE_LOG_TOKEN", "")
    process_logs_db: str = os.environ.get("PROCESS_LOGS_DB", "episerve_logs")
    process_logs_user: str = os.environ.get("PROCESS_LOGS_USER", "")
    process_logs_password: str = os.environ.get("PROCESS_LOGS_PASSWORD", "")

    # Mail (AgentMail): the API key and the inbox (its address) mails are sent from
    agentmail_api_key: str = os.environ.get("AGENTMAIL_API_KEY", "")
    agentmail_inbox: str = os.environ.get("AGENTMAIL_INBOX", "")
    agentmail_url: str = os.environ.get("AGENTMAIL_URL") or "https://api.agentmail.to"

    # Public base URL of this server, used for links in mails
    public_url: str = (os.environ.get("PUBLIC_URL") or "https://api.episerve.zib.de").rstrip("/")

    # Server
    port: int = int(os.environ.get("PORT", "8000"))

    # Web pages on other origins whose scripts may read this API (CORS), comma-separated: the
    # EPISERVE website and local development servers of its pages. Only reading and JSON
    # requests without login; a call that needs a token cannot come from such a page.
    cors_origins: list[str] = [o.strip().rstrip("/") for o in (
        os.environ.get("CORS_ORIGINS")
        or "https://episerve.zib.de,http://localhost:1313,http://localhost:5173").split(",") if o.strip()]

    # Auth: AUTH_MASTER_SECRET (signs tokens and reset links) is read by app.users.master_secret(),
    # which refuses an unset value or the shipped placeholder.


settings = Settings()
