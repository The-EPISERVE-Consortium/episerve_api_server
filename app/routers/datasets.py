import logging
from fastapi import APIRouter, HTTPException, Response
from app.clients import ckan as ckan_client
from app.clients.ckan import CACHE_SECONDS, CATALOG_CACHE_CONTROL
from app.http_cache import cached_json
from app.schemas import ProcessedDataset

logger = logging.getLogger(__name__)

router = APIRouter(tags=["datasets"])


@router.get("/datasets", response_model=list[ProcessedDataset])
def get_processed_datasets():
    try:
        return cached_json("datasets", ckan_client.list_processed_datasets, list[ProcessedDataset], CACHE_SECONDS,
                           {"Cache-Control": CATALOG_CACHE_CONTROL})
    except Exception as e:
        logger.warning("CKAN error: %s", e)
        raise HTTPException(status_code=502, detail="CKAN error")
