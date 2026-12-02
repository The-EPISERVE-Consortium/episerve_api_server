"""Tests for the fail-closed secret loading."""

import pytest

from app.secrets import INSECURE_DEFAULTS, require_secret


def test_rejects_unset(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.delenv("ALLOW_INSECURE_DEFAULT_SECRETS", raising=False)
    with pytest.raises(RuntimeError):
        require_secret("SESSION_SECRET")


def test_rejects_shipped_default(monkeypatch):
    for value in INSECURE_DEFAULTS:
        monkeypatch.setenv("SESSION_SECRET", value)
        monkeypatch.delenv("ALLOW_INSECURE_DEFAULT_SECRETS", raising=False)
        with pytest.raises(RuntimeError):
            require_secret("SESSION_SECRET")


def test_tokens_need_a_real_master_secret(monkeypatch):
    from app import users
    monkeypatch.delenv("ALLOW_INSECURE_DEFAULT_SECRETS", raising=False)
    for value in ("", *INSECURE_DEFAULTS):
        monkeypatch.setenv("AUTH_MASTER_SECRET", value)
        with pytest.raises(RuntimeError, match="AUTH_MASTER_SECRET"):
            users.master_secret()
    monkeypatch.setenv("AUTH_MASTER_SECRET", "a-real-secret-for-the-test")
    assert users.master_secret() == "a-real-secret-for-the-test"


def test_tokens_are_signed_with_the_configured_secret(monkeypatch):
    from app import users
    monkeypatch.setenv("AUTH_MASTER_SECRET", "first-secret-value")
    first = users._sign(1, "20261202", "hash")
    monkeypatch.setenv("AUTH_MASTER_SECRET", "second-secret-value")
    assert users._sign(1, "20261202", "hash") != first
