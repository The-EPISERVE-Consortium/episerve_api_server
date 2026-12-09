"""The citation index is rebuilt a few minutes after a pathogen card or a publication changed."""

import json
from datetime import datetime, timezone

import httpx
import pytest

from app.clients import prefect
from app.config import settings
from app.pathogen_cards import actions as card_actions
from app.publications import actions as publication_actions

NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)


class Fake:
    def __init__(self, due=()):
        self.calls, self.due = [], list(due)

    def get(self, url, headers=None):
        self.calls.append(("GET", url))
        return httpx.Response(200, json={"id": "dep-1"}, request=httpx.Request("GET", url))

    def post(self, url, headers=None, content=None):
        body = json.loads(content)
        self.calls.append(("POST", url, body))
        answer = self.due if url.endswith("/flow_runs/filter") else {"id": "run-1"}
        return httpx.Response(200, json=answer, request=httpx.Request("POST", url))


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(prefect.httpx, "get", f.get)
    monkeypatch.setattr(prefect.httpx, "post", f.post)
    monkeypatch.setattr(settings, "prefect_api_url", "http://prefect.test/api")
    return f


def test_a_run_is_scheduled_after_the_delay(fake):
    answer = prefect.trigger_citations_sync(NOW)
    assert answer == {"status": "scheduled", "prefect_flow_run_id": "run-1"}
    create = fake.calls[-1]
    assert create[1].endswith("/deployments/dep-1/create_flow_run")
    assert create[2]["state"]["type"] == "SCHEDULED"
    assert create[2]["state"]["state_details"]["scheduled_time"] == "2026-12-09T12:03:00+00:00"


def test_a_run_already_due_is_not_added(fake):
    fake.due = [{"id": "queued"}]
    assert prefect.trigger_citations_sync(NOW) == {"status": "already scheduled", "prefect_flow_run_id": "queued"}
    assert not any(c[1].endswith("create_flow_run") for c in fake.calls if c[0] == "POST")
    window = fake.calls[1][2]["flow_runs"]["expected_start_time"]
    assert window == {"after_": "2026-12-09T12:00:30+00:00", "before_": "2026-12-09T12:04:30+00:00"}


@pytest.mark.parametrize("module", [card_actions, publication_actions])
def test_a_change_schedules_the_citations_and_survives_a_failure(monkeypatch, module):
    monkeypatch.setattr(settings, "prefect_api_url", "http://prefect.test")
    seen = []
    for name in ("trigger_pathogen_card_sync", "trigger_publication_sync"):
        monkeypatch.setattr(module.prefect_client, name, lambda: {})
    monkeypatch.setattr(module.prefect_client, "trigger_citations_sync", lambda: seen.append(1) or {})
    assert module._start_sync() == "started" and seen == [1]

    def broken():
        raise RuntimeError("prefect is down")
    monkeypatch.setattr(module.prefect_client, "trigger_citations_sync", broken)
    assert module._start_sync() == "started"                       # the change stands


def test_no_citations_deployment_means_no_run(monkeypatch):
    monkeypatch.setattr(settings, "prefect_citations_sync_deployment", "")
    monkeypatch.setattr(card_actions.prefect_client, "trigger_citations_sync", lambda: pytest.fail("started"))
    card_actions._start_citations()
