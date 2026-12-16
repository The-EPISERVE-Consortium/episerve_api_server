"""Authenticated view of recent process log entries."""

import json

from nicegui import ui
from starlette.requests import Request

from app.clients import process_logs
from app.ui.components.messages import error_label
from app.ui.layout import header
from app.ui.session import require_login


def register_logs_page() -> None:
    @ui.page("/ui/logs")
    def logs_page(request: Request):
        if not require_login("blackboard"):
            return
        header("/ui/logs")
        with ui.column().classes("epi-page-padding w-full"):
            ui.label("Process Logs").classes("text-2xl font-semibold")
            state = {"level": None, "page": 1, "page_size": 50}
            columns = [
                {"name": "logged_at", "label": "Time", "field": "logged_at", "align": "left", "sortable": True},
                {"name": "process_name", "label": "Process", "field": "process_name", "align": "left", "sortable": True},
                {"name": "level", "label": "Level", "field": "level", "align": "left", "sortable": True},
                {"name": "message", "label": "Message", "field": "message", "align": "left"},
                {"name": "context", "label": "Context", "field": "context", "align": "left"},
            ]
            count_label = ui.label("").classes("text-sm text-gray-500")

            @ui.refreshable
            def render_rows():
                try:
                    total = process_logs.count(state["level"])
                    pages = max(1, (total + state["page_size"] - 1) // state["page_size"])
                    state["page"] = min(state["page"], pages)
                    rows = process_logs.list_recent(
                        state["level"], state["page_size"], (state["page"] - 1) * state["page_size"]
                    )
                except Exception:
                    error_label("Could not load process logs.")
                    return
                count_label.set_text(f"{total} matching entries")
                table_rows = []
                for row in rows:
                    context = row.get("context")
                    if isinstance(context, (dict, list)):
                        context = json.dumps(context, ensure_ascii=False)
                    table_rows.append({**row, "logged_at": str(row.get("logged_at") or ""), "context": context or ""})
                ui.table(columns=columns, rows=table_rows, row_key="id").classes("w-full")
                ui.pagination(1, pages, value=state["page"], on_change=lambda e: change_page(e.value))

            def change_page(page: int):
                state["page"] = page
                render_rows.refresh()

            def change_level(event):
                state["level"] = event.value or None
                state["page"] = 1
                render_rows.refresh()

            ui.select(
                {"": "All severities", "DEBUG": "DEBUG", "INFO": "INFO", "WARNING": "WARNING",
                 "ERROR": "ERROR", "CRITICAL": "CRITICAL"},
                value="", label="Severity", on_change=change_level,
            ).classes("w-56")
            render_rows()
