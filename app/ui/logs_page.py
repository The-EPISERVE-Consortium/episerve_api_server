"""Authenticated view of recent process log entries."""

import json
import logging

from nicegui import run, ui
from starlette.requests import Request

from app.clients import process_logs
from app.ui.components.messages import error_label
from app.ui.layout import header
from app.ui import session
from app.ui.session import require_login


logger = logging.getLogger(__name__)


def _read(level: str | None, page: int, page_size: int) -> dict:
    """One page of rows with the totals; blocking, so it runs in a worker thread."""
    total = process_logs.count(level)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    rows = process_logs.list_recent(level, page_size, (page - 1) * page_size)
    return {"total": total, "pages": pages, "page": page, "rows": rows}


def _table_row(row: dict) -> dict:
    context = row.get("context")
    if isinstance(context, (dict, list)):
        context = json.dumps(context, ensure_ascii=False)
    return {**row, "logged_at": str(row.get("logged_at") or ""), "ip": row.get("ip") or "", "context": context or ""}


def register_logs_page() -> None:
    # the first read is awaited before the page is sent; allow for the database timeouts
    @ui.page("/ui/logs", response_timeout=20)
    async def logs_page(request: Request):
        if not require_login():
            return
        header("/ui/logs")
        with ui.column().classes("epi-page-padding w-full"):
            ui.label("Process Logs").classes("text-2xl font-semibold")
            state = {"level": None, "page": 1, "page_size": 50, "request": 0, "result": None, "error": False}
            columns = [
                {"name": "logged_at", "label": "Time", "field": "logged_at", "align": "left"},
                {"name": "process_name", "label": "Process", "field": "process_name", "align": "left"},
                {"name": "level", "label": "Level", "field": "level", "align": "left"},
                {"name": "ip", "label": "IP", "field": "ip", "align": "left"},
                {"name": "message", "label": "Message", "field": "message", "align": "left"},
                {"name": "context", "label": "Context", "field": "context", "align": "left"},
            ]

            @ui.refreshable
            def render_rows():
                if state["error"]:
                    error_label("Could not load process logs.")
                    return
                result = state["result"]
                if result is None:
                    return
                ui.label(f"{result['total']} matching entries").classes("text-sm text-gray-500")
                ui.table(columns=columns, rows=[_table_row(r) for r in result["rows"]],
                         row_key="id").classes("w-full")
                ui.pagination(1, result["pages"], value=result["page"],
                              on_change=lambda e: change_page(e.value))

            def allowed() -> bool:
                if session.can():
                    return True
                state["result"], state["error"] = None, False
                render_rows.refresh()
                require_login()     # says why and leaves the page
                return False

            async def load():
                if not allowed():
                    return
                state["request"] += 1
                mine = state["request"]
                result, error = None, False
                try:
                    result = await run.io_bound(_read, state["level"], state["page"], state["page_size"])
                except Exception:
                    logger.exception("could not load process logs")
                    error = True
                if mine != state["request"] or not allowed():     # superseded, or access lost meanwhile
                    return
                state["result"], state["error"] = result, error
                if result:
                    state["page"] = result["page"]
                render_rows.refresh()

            async def change_page(page: int):
                state["page"] = page
                await load()

            async def change_level(event):
                state["level"] = event.value or None
                state["page"] = 1
                await load()

            ui.select(
                {"": "All severities", "DEBUG": "DEBUG", "INFO": "INFO", "WARNING": "WARNING",
                 "ERROR": "ERROR", "CRITICAL": "CRITICAL"},
                value="", label="Severity", on_change=change_level,
            ).classes("w-56")
            render_rows()
            await load()
