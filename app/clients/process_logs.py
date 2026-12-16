"""Read access to the process log table for the authenticated logs UI."""

import pymysql
import pymysql.cursors

from app.config import settings


def list_recent(level: str | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
    """Return one page of newest log records."""
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    conn = pymysql.connect(
        host=settings.mariadb_host,
        user=settings.process_logs_user,
        password=settings.process_logs_password,
        database=settings.process_logs_db,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=3, read_timeout=5,
    )
    try:
        with conn.cursor() as cur:
            where = " WHERE level = %s" if level else ""
            params = (level, limit, offset) if level else (limit, offset)
            cur.execute("SELECT id, logged_at, process_name, level, ip, message, context "
                        "FROM process_logs" + where + " ORDER BY id DESC LIMIT %s OFFSET %s", params)
            return cur.fetchall()
    finally:
        conn.close()


def count(level: str | None = None) -> int:
    """Count records matching the selected severity."""
    conn = pymysql.connect(host=settings.mariadb_host, user=settings.process_logs_user,
                           password=settings.process_logs_password, database=settings.process_logs_db,
                           charset="utf8mb4", connect_timeout=3, read_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM process_logs" + (" WHERE level = %s" if level else ""),
                        (level,) if level else ())
            return int(cur.fetchone()[0])
    finally:
        conn.close()
