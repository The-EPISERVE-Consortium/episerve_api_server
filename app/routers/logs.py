"""Authenticated process log ingestion."""
import hmac
import json
import logging

import pymysql
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import settings

router = APIRouter(tags=["logs"])
logger = logging.getLogger(__name__)


class LogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: str = Field(min_length=1, max_length=16)
    message: str = Field(min_length=1, max_length=8000)
    ip: str | None = Field(default=None, max_length=64)
    context: dict | None = None


def require_token(authorization: str = Header(default="")) -> None:
    token = settings.process_log_token
    supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
    # compared as bytes: compare_digest raises TypeError on non-ASCII strings
    if not token or not hmac.compare_digest(supplied.encode(), token.encode()):
        raise HTTPException(status_code=401, detail="Invalid bearer token")


async def read_entry(request: Request, _: None = Depends(require_token)) -> LogEntry:
    """The body, read and validated only after the token check (a body parameter would be parsed before it)."""
    try:
        return LogEntry.model_validate_json(await request.body())
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid log entry") from exc


@router.post("/logs", status_code=201, include_in_schema=False)
def create_log(entry: LogEntry = Depends(read_entry)):
    if len(json.dumps(entry.context, ensure_ascii=False)) > 16000:
        raise HTTPException(status_code=413, detail="context too large")
    conn = None
    try:
        conn = pymysql.connect(host=settings.mariadb_host, user=settings.process_logs_user,
                               password=settings.process_logs_password,
                               database=settings.process_logs_db, charset="utf8mb4",
                               connect_timeout=3, autocommit=True)
        with conn.cursor() as cur:
            cur.execute("INSERT INTO process_logs (process_name, level, ip, message, context) VALUES (%s,%s,%s,%s,%s)",
                        ("doip-server", entry.level.upper(), entry.ip, entry.message,
                         json.dumps(entry.context, ensure_ascii=False) if entry.context is not None else None))
    except Exception as exc:
        logger.exception("process log insert failed")
        raise HTTPException(status_code=503, detail="Log storage unavailable") from exc
    finally:
        if conn:
            conn.close()
    return {"status": "stored"}
