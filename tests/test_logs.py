"""POST /logs: token check, validation and the insert; no database needed."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import logs

GOOD = {"Authorization": "Bearer secret"}
ENTRY = {"level": "info", "message": "started", "context": {"port": 3567}}


@pytest.fixture
def connect(monkeypatch):
    monkeypatch.setattr(logs, "settings", SimpleNamespace(
        process_log_token="secret", mariadb_host="db", process_logs_user="u",
        process_logs_password="p", process_logs_db="episerve_logs"))
    mock = MagicMock()
    monkeypatch.setattr(logs.pymysql, "connect", mock)
    return mock


@pytest.fixture
def client(connect):
    app = FastAPI()
    app.include_router(logs.router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("header", [None, b"Bearer wrong", b"secret", b"Bearer ", "Bearer \xe9".encode("latin-1")])
def test_a_missing_or_wrong_token_is_refused(client, connect, header):
    headers = {"Authorization": header} if header is not None else {}
    assert client.post("/logs", json=ENTRY, headers=headers).status_code == 401
    connect.assert_not_called()


def test_nothing_is_accepted_when_no_token_is_configured(client, monkeypatch):
    logs.settings.process_log_token = ""
    assert client.post("/logs", json=ENTRY, headers={"Authorization": "Bearer "}).status_code == 401


@pytest.mark.parametrize("body", [b"{}", b"not json", b""])
def test_the_token_is_checked_before_the_body(client, body):
    assert client.post("/logs", content=body).status_code == 401


@pytest.mark.parametrize("body", [b"{}", b"not json", b"", b"[1]", b'{"level":"info","message":"x","extra":1}'])
def test_an_invalid_body_with_a_valid_token_is_a_422(client, connect, body):
    assert client.post("/logs", content=body, headers=GOOD).status_code == 422
    connect.assert_not_called()


def test_an_oversized_context_is_refused(client, connect):
    entry = {**ENTRY, "context": {"x": "a" * 17000}}
    assert client.post("/logs", json=entry, headers=GOOD).status_code == 413
    connect.assert_not_called()


def test_a_valid_entry_is_inserted(client, connect):
    response = client.post("/logs", json=ENTRY, headers=GOOD)
    assert response.status_code == 201 and response.json() == {"status": "stored"}
    cursor = connect.return_value.cursor.return_value.__enter__.return_value
    assert cursor.execute.call_args.args[1] == ("doip-server", "INFO", None, "started", '{"port": 3567}')
    connect.return_value.close.assert_called_once()


def test_the_ip_is_stored_in_its_own_column(client, connect):
    assert client.post("/logs", json={**ENTRY, "ip": "198.51.100.4"}, headers=GOOD).status_code == 201
    cursor = connect.return_value.cursor.return_value.__enter__.return_value
    sql, values = cursor.execute.call_args.args
    assert "(process_name, level, ip, message, context)" in sql
    assert values == ("doip-server", "INFO", "198.51.100.4", "started", '{"port": 3567}')


def test_an_unavailable_database_is_a_503_without_details(client, connect):
    connect.side_effect = RuntimeError("access denied for user u")
    response = client.post("/logs", json=ENTRY, headers=GOOD)
    assert response.status_code == 503 and response.json() == {"detail": "Log storage unavailable"}


def test_the_endpoint_is_not_in_the_public_schema(client):
    assert "/logs" not in client.get("/openapi.json").json()["paths"]
