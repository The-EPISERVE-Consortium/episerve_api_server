import logging
from episerve_specs import InvalidParameterSchema
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError
from app.clients import ckan as ckan_client
from app.clients.ckan import CACHE_SECONDS, CATALOG_CACHE_CONTROL
from app.http_cache import cached_json
from app.routers.specs import read_json_body
from app.model_config import config_defaults, config_problems
from app.schemas import ConfigCheckRequest, ConfigCheckResult, Model

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/models", tags=["models"])


def _models_for_answer() -> list[dict]:
    return [model if isinstance(model.get("parameters"), dict) else {**model, "parameters": None}
            for model in ckan_client.list_models()]


@router.get("", response_model=list[Model])
def get_models():
    try:
        return cached_json("models", _models_for_answer, list[Model], CACHE_SECONDS,
                           {"Cache-Control": CATALOG_CACHE_CONTROL})
    except Exception as e:
        logger.warning("CKAN error: %s", e)
        raise HTTPException(status_code=502, detail="CKAN error")


@router.post(
    "/{model}/check-config",
    response_model=ConfigCheckResult,
    openapi_extra={"requestBody": {"content": {"application/json": {"schema": ConfigCheckRequest.model_json_schema()}}}},
)
async def check_config(model: str, http_request: Request):
    """Check a run config (body: ``{"config": {...}}``) against the parameters in the model's card, without starting anything.

    ``model`` is the model's name or QID. The problems are the ones POST /model-runs would refuse.
    """
    try:
        request = ConfigCheckRequest.model_validate(await read_json_body(http_request))
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=e.errors(include_url=False))
    try:
        models = await run_in_threadpool(ckan_client.list_models)
    except Exception as e:
        logger.warning("CKAN error: %s", e)
        raise HTTPException(status_code=502, detail="CKAN error")
    match = next((m for m in models if model in (m["name"], m["qid"]) or model.upper() == m["qid"].upper()), None)
    if match is None:
        raise HTTPException(status_code=404, detail=f"unknown model '{model}'")
    parameters = match.get("parameters")
    if parameters is None:
        return ConfigCheckResult(model=match["name"], qid=match["qid"], valid=None, config=request.config)
    try:
        problems = config_problems(request.config, parameters)
    except InvalidParameterSchema as exc:
        raise HTTPException(status_code=502, detail=f"Invalid parameter schema for model '{match['name']}': {exc}") from exc
    return ConfigCheckResult(
        model=match["name"],
        qid=match["qid"],
        valid=not problems,
        problems=problems,
        config={**config_defaults(parameters), **request.config},
    )
