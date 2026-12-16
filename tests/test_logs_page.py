"""The process logs page: access is re-checked on every read, and reads do not block the server."""

import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from nicegui import ui

from app.clients import process_logs as client_module
from app.ui import logs_page, session
from tests.ui_harness import labels, render


def rows(level, limit, offset):
    return [{"id": i, "logged_at": "t", "process_name": "p", "level": level or "INFO", "message": f"m{i}",
             "context": None} for i in range(offset, offset + limit)]


@pytest.fixture
def reads(monkeypatch):
    calls = []

    def list_recent(level, limit, offset):
        calls.append((level, offset))
        return rows(level, limit, offset)

    monkeypatch.setattr(session, "current_user", lambda: SimpleNamespace(can=lambda right: True))
    monkeypatch.setattr(logs_page.process_logs, "count", lambda level: 120)
    monkeypatch.setattr(logs_page.process_logs, "list_recent", list_recent)
    return calls


def _render(monkeypatch, after=None):
    monkeypatch.setattr(logs_page, "_is_logged_in", None, raising=False)    # the harness patches this name
    return render(monkeypatch, logs_page, "/ui/logs", logged_in=True, after=after)


def test_the_newest_page_is_shown(monkeypatch, reads):
    def after(out, client, find, drain):
        assert [row["id"] for row in find(ui.table)[0].rows] == list(range(50))
        assert "120 matching entries" in labels(find)

    _render(monkeypatch, after)
    assert reads == [(None, 0)]


def test_filter_and_page_changes_read_the_matching_rows(monkeypatch, reads):
    async def after(out, client, find, drain):
        find(ui.select)[0].set_value("ERROR")
        await drain()
        find(ui.pagination)[0].set_value(2)
        await drain()

    _render(monkeypatch, after)
    assert reads == [(None, 0), ("ERROR", 0), ("ERROR", 50)]


@pytest.mark.parametrize("action", ["filter", "page"])
def test_nothing_is_read_or_shown_once_the_user_is_logged_out(monkeypatch, reads, action):
    async def after(out, client, find, drain):
        monkeypatch.setattr(session, "current_user", lambda: None)
        if action == "filter":
            find(ui.select)[0].set_value("ERROR")
        else:
            find(ui.pagination)[0].set_value(2)
        await drain()
        assert find(ui.table) == []

    _render(monkeypatch, after)
    assert reads == [(None, 0)]


def test_rows_are_not_shown_if_access_is_lost_while_the_query_runs(monkeypatch, reads):
    async def after(out, client, find, drain):
        def revoke_then_count(level):
            monkeypatch.setattr(session, "current_user", lambda: None)
            return 120

        monkeypatch.setattr(logs_page.process_logs, "count", revoke_then_count)
        find(ui.select)[0].set_value("ERROR")
        await drain()
        assert find(ui.table) == []

    _render(monkeypatch, after)


def test_a_slow_query_does_not_block_the_event_loop(monkeypatch, reads):
    async def after(out, client, find, drain):
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        def slow_count(level):
            time.sleep(0.6)
            return 120

        task = asyncio.create_task(ticker())
        await asyncio.sleep(0.05)
        monkeypatch.setattr(logs_page.process_logs, "count", slow_count)
        before = ticks
        find(ui.select)[0].set_value("ERROR")
        await drain()
        task.cancel()
        assert ticks - before >= 5

    _render(monkeypatch, after)


def test_a_failing_query_shows_a_message_and_is_logged(monkeypatch, reads, caplog):
    def fail(level):
        raise RuntimeError("SELECT command denied")

    monkeypatch.setattr(logs_page.process_logs, "count", fail)

    def after(out, client, find, drain):
        assert "⚠ Could not load process logs." in labels(find)
        assert "SELECT command denied" not in " ".join(str(text) for text in labels(find))

    with caplog.at_level(logging.ERROR, logger="app.ui.logs_page"):
        _render(monkeypatch, after)
    assert any(r.exc_info and "SELECT command denied" in str(r.exc_info[1]) for r in caplog.records)


def test_the_ip_has_its_own_column(monkeypatch, reads):
    monkeypatch.setattr(logs_page.process_logs, "list_recent",
                        lambda level, limit, offset: [{**rows(level, 1, 0)[0], "ip": "198.51.100.4"}])

    def after(out, client, find, drain):
        table = find(ui.table)[0]
        assert "ip" in [column["field"] for column in table.columns]
        assert table.rows[0]["ip"] == "198.51.100.4"

    _render(monkeypatch, after)


def test_columns_do_not_offer_sorting_of_a_single_page(monkeypatch, reads):
    def after(out, client, find, drain):
        assert not any(column.get("sortable") for column in find(ui.table)[0].columns)

    _render(monkeypatch, after)


@pytest.mark.parametrize("call", [lambda: client_module.list_recent(), lambda: client_module.count()],
                         ids=["list_recent", "count"])
def test_queries_have_a_read_timeout(monkeypatch, call):
    connect = MagicMock()
    cursor = connect.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = []
    cursor.fetchone.return_value = (0,)
    monkeypatch.setattr(client_module.pymysql, "connect", connect)
    call()
    assert connect.call_args.kwargs["read_timeout"] == 5


def test_a_logged_in_user_without_any_rights_sees_the_logs(monkeypatch, reads):
    monkeypatch.setattr(session, "current_user", lambda: SimpleNamespace(can=lambda right: right is None))

    def after(out, client, find, drain):
        assert len(find(ui.table)[0].rows) == 50

    _render(monkeypatch, after)
    assert reads == [(None, 0)]
