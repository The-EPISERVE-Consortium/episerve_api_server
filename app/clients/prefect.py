import json
from datetime import datetime, timedelta, timezone

import httpx
from app.config import settings


def _headers() -> dict:
    headers = {"Content-Type": "application/json"}
    if settings.prefect_api_key:
        headers["Authorization"] = f"Bearer {settings.prefect_api_key}"
    return headers


def _deployment_id(deployment_name: str) -> str:
    """Resolve 'flow-name/deployment-name' to a Prefect deployment UUID."""
    flow_name, dep_name = deployment_name.split("/", 1)
    url = f"{settings.prefect_api_url}/deployments/name/{flow_name}/{dep_name}"
    response = httpx.get(url, headers=_headers())
    response.raise_for_status()
    return response.json()["id"]


def trigger_model_run(
    input_data_files: list,
    model_image: str,
    config_json: str,
    data_transformation_sql: list = None,
    model_tag: str = "latest",
    executed_by: str | None = None,
    model_digest: str | None = None,
) -> dict:
    """Create a Prefect flow run for the model-runner deployment.

    Args:
        input_data_files: Source URLs and target filenames.
        model_image: Model repository, optionally with an embedded digest.
        config_json: Serialized model configuration.
        data_transformation_sql: Optional per-input SQL transformations.
        model_tag: Tag to resolve when no digest is supplied.
        executed_by: User pseudonym recorded in provenance.
        model_digest: Exact image digest taking precedence over the tag.

    Returns:
        Prefect flow run identifier and scheduled status.
    """
    deployment_id = _deployment_id(settings.prefect_model_runner_deployment)
    url = f"{settings.prefect_api_url}/deployments/{deployment_id}/create_flow_run"
    payload = {
        "parameters": {
            "input_data_files": input_data_files,
            "model_image": model_image,
            "model_tag": model_tag,
            "config_json": config_json,
            "data_transformation_sql": data_transformation_sql,
        }
    }
    if model_digest is not None:
        payload["parameters"]["model_digest"] = model_digest
    if executed_by:
        payload["parameters"]["executed_by"] = executed_by
    response = httpx.post(url, headers=_headers(), content=json.dumps(payload))
    response.raise_for_status()
    data = response.json()
    return {
        "prefect_flow_run_id": data["id"],
        "status": data.get("state", {}).get("type", "SCHEDULED"),
    }


def trigger_orchestrator_run() -> dict:
    """Manually trigger an out-of-cycle run of the blackboard orchestrator.

    Same deployment the hourly cron schedule triggers -- takes no
    parameters, so this just runs pass 1 (reconcile) + pass 2 (dispatch)
    immediately instead of waiting for the next poll.
    """
    deployment_id = _deployment_id(settings.prefect_orchestrator_deployment)
    url = f"{settings.prefect_api_url}/deployments/{deployment_id}/create_flow_run"
    response = httpx.post(url, headers=_headers(), content=json.dumps({}))
    response.raise_for_status()
    data = response.json()
    return {
        "prefect_flow_run_id": data["id"],
        "status": data.get("state", {}).get("type", "SCHEDULED"),
    }


def trigger_pathogen_card_sync() -> dict:
    """Start the sync of the pathogen cards into the catalog now, instead of at its next scheduled run."""
    deployment_id = _deployment_id(settings.prefect_pathogen_card_sync_deployment)
    url = f"{settings.prefect_api_url}/deployments/{deployment_id}/create_flow_run"
    response = httpx.post(url, headers=_headers(), content=json.dumps({}))
    response.raise_for_status()
    data = response.json()
    return {
        "prefect_flow_run_id": data["id"],
        "status": data.get("state", {}).get("type", "SCHEDULED"),
    }


def trigger_scenario_card_sync() -> dict:
    """Start the sync of the scenario cards into the catalog now, instead of at its next scheduled run."""
    deployment_id = _deployment_id(settings.prefect_scenario_card_sync_deployment)
    url = f"{settings.prefect_api_url}/deployments/{deployment_id}/create_flow_run"
    response = httpx.post(url, headers=_headers(), content=json.dumps({}))
    response.raise_for_status()
    data = response.json()
    return {"prefect_flow_run_id": data["id"], "status": data.get("state", {}).get("type", "SCHEDULED")}


def trigger_benchmark_sync() -> dict:
    """Start the sync of the benchmark objects into the catalog now, instead of at its next scheduled run."""
    deployment_id = _deployment_id(settings.prefect_benchmark_sync_deployment)
    url = f"{settings.prefect_api_url}/deployments/{deployment_id}/create_flow_run"
    response = httpx.post(url, headers=_headers(), content=json.dumps({}))
    response.raise_for_status()
    data = response.json()
    return {"prefect_flow_run_id": data["id"], "status": data.get("state", {}).get("type", "SCHEDULED")}


def trigger_publication_sync() -> dict:
    """Start the sync of the publications into the catalog now, instead of at its next scheduled run."""
    deployment_id = _deployment_id(settings.prefect_publication_sync_deployment)
    url = f"{settings.prefect_api_url}/deployments/{deployment_id}/create_flow_run"
    response = httpx.post(url, headers=_headers(), content=json.dumps({}))
    response.raise_for_status()
    data = response.json()
    return {"prefect_flow_run_id": data["id"], "status": data.get("state", {}).get("type", "SCHEDULED")}


def trigger_citations_sync(now: datetime | None = None) -> dict:
    """Schedule the rebuild of the citation index a few minutes from now, unless one is due about then anyway.

    It runs after the sync of the changed entry (``citations_sync_delay_seconds``), so the entry is in the
    catalog. A run that is already scheduled to start in that window reads lakeFS when it starts, so it sees
    the change too: then nothing is added, which keeps a series of writes from queueing a run each.
    """
    now = now or datetime.now(timezone.utc)
    delay = timedelta(seconds=settings.citations_sync_delay_seconds)
    deployment_id = _deployment_id(settings.prefect_citations_sync_deployment)
    window = {"after_": (now + timedelta(seconds=30)).isoformat(), "before_": (now + delay + timedelta(seconds=90)).isoformat()}
    due = httpx.post(f"{settings.prefect_api_url}/flow_runs/filter", headers=_headers(), content=json.dumps({
        "flow_runs": {"state": {"type": {"any_": ["SCHEDULED"]}}, "expected_start_time": window},
        "deployments": {"id": {"any_": [deployment_id]}}, "limit": 1}))
    due.raise_for_status()
    if due.json():
        return {"status": "already scheduled", "prefect_flow_run_id": due.json()[0]["id"]}
    body = {"state": {"type": "SCHEDULED", "state_details": {"scheduled_time": (now + delay).isoformat()}}}
    response = httpx.post(f"{settings.prefect_api_url}/deployments/{deployment_id}/create_flow_run",
                          headers=_headers(), content=json.dumps(body))
    response.raise_for_status()
    return {"status": "scheduled", "prefect_flow_run_id": response.json()["id"]}
