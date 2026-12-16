"""Authenticated process log ingestion."""
import hmac
import json
import logging

import pymysql
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.config import settings

router = APIRouter(tags=["logs"])
logger = logging.getLogger(__name__)


class LogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: str = Field(min_length=1, max_length=16)
    message: str = Field(min_length=1, max_length=8000)
    context: dict | None = None


@router.post("/logs", status_code=201)
def create_log(entry: LogEntry, authorization: str = Header(default="")):
    token = settings.process_log_token
    supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
    if not token or not hmac.compare_digest(supplied, token):
        raise HTTPException(status_code=401, detail="Invalid bearer token")
    if len(json.dumps(entry.context, ensure_ascii=False)) > 16000:
        raise HTTPException(status_code=413, detail="context too large")
    conn = None
    try:
        conn = pymysql.connect(host=settings.mariadb_host, user=settings.process_logs_user,
                               password=settings.process_logs_password,
                               database=settings.process_logs_db, charset="utf8mb4",
                               connect_timeout=3, autocommit=True)
        with conn.cursor() as cur:
            cur.execute("INSERT INTO process_logs (process_name, level, message, context) VALUES (%s,%s,%s,%s)",
                        ("doip-server", entry.level.upper(), entry.message,
                         json.dumps(entry.context, ensure_ascii=False) if entry.context is not None else None))
    except Exception as exc:
        logger.exception("process log insert failed")
        raise HTTPException(status_code=503, detail="Log storage unavailable") from exc
    finally:
        if conn:
            conn.close()
    return {"status": "stored"}
