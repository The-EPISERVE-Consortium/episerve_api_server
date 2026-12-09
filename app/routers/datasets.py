import logging
from fastapi import APIRouter, HTTPException, Response
from app.clients import ckan as ckan_client
from app.clients.ckan import CATALOG_CACHE_CONTROL
from app.schemas import ProcessedDataset

logger = logging.getLogger(__name__)

router = APIRouter(tags=["datasets"])


@router.get("/datasets", response_model=list[ProcessedDataset])
def get_processed_datasets(response: Response):
    try:
        datasets = ckan_client.list_processed_datasets()
        response.headers["Cache-Control"] = CATALOG_CACHE_CONTROL
        return datasets
    except Exception as e:
        logger.warning("CKAN error: %s", e)
        raise HTTPException(status_code=502, detail="CKAN error")
