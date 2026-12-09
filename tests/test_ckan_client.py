"""Tests for CKAN client helpers that need no network."""

import json

import pytest

from app.clients import ckan


@pytest.mark.parametrize(("list_packages", "group", "qid_extra"), [
    (ckan.list_models, "type-model", "model_qid"),
    (ckan.list_processed_datasets, "type-raw-data", "qid"),
    (ckan.list_model_runs, "type-model-run", "qid"),
])
def test_catalog_search_paginates_even_if_ckan_returns_short_pages(monkeypatch, list_packages, group, qid_extra):
    calls = []

    def fake_get(action, params):
        assert action == "package_search"
        assert params["fq"] == f"groups:{group}"
        calls.append((params["start"], params["sort"]))
        return {"count": 2, "results": [{"extras": [{"key": qid_extra, "value": f"Q{len(calls)}"}]}]}

    monkeypatch.setattr(ckan, "_get", fake_get)
    assert [package["qid"] for package in list_packages()] == ["Q1", "Q2"]
    assert [start for start, _ in calls] == [0, 1]
    assert calls[0][1] == calls[1][1] and calls[0][1].endswith("name asc")


def test_list_model_runs_exposes_predictions_resource_id(monkeypatch):
    package = {
        "extras": [{"key": "qid", "value": "Q1"}, {"key": "status", "value": "success"}],
        "resources": [
            {"id": "cfg", "name": "config.json", "description": "Input file", "url": "u"},
            {"id": "pred-1", "name": "predictions.tsv", "description": "Output file", "url": "u2"},
        ],
    }
    monkeypatch.setattr(ckan, "_get", lambda action, params: {"results": [package]})
    run = ckan.list_model_runs()[0]
    assert run["predictions_resource_id"] == "pred-1"
    assert run["executed_by"] == ""                                           # older runs have none


def test_list_model_runs_exposes_who_started_the_run(monkeypatch):
    package = {"extras": [{"key": "qid", "value": "Q1"}, {"key": "executed_by", "value": "episerve_user_18"}],
               "resources": []}
    monkeypatch.setattr(ckan, "_get", lambda action, params: {"results": [package]})
    assert ckan.list_model_runs()[0]["executed_by"] == "episerve_user_18"


def test_get_datastore_records_paginates_and_strips_ids(monkeypatch):
    pages = {
        0: [{"_id": 1, "datum": "a"}, {"_id": 2, "datum": "b"}],
        2: [{"_id": 3, "datum": "c"}],
    }
    calls = []

    def fake_get(action, params):
        calls.append((action, params["offset"]))
        return {"records": pages[params["offset"]]}

    monkeypatch.setattr(ckan, "_get", fake_get)
    rows = ckan.get_datastore_records("res", page_size=2)
    assert rows == [{"datum": "a"}, {"datum": "b"}, {"datum": "c"}]
    assert calls == [("datastore_search", 0), ("datastore_search", 2)]


def test_list_model_runs_exposes_everything_the_run_read(monkeypatch):
    sources = ["https://doip.example/doip/retrieve/Q1791000000001/input.parquet?version=" + "ee" * 32]
    package = {"extras": [{"key": "qid", "value": "Q1"}, {"key": "input_sources", "value": json.dumps(sources)}],
               "resources": []}
    monkeypatch.setattr(ckan, "_get", lambda action, params: {"results": [package]})
    assert ckan.list_model_runs()[0]["input_sources"] == sources
    ckan.clear_cache()
    bad = {"extras": [{"key": "input_sources", "value": "not json"}], "resources": []}
    monkeypatch.setattr(ckan, "_get", lambda action, params: {"results": [bad]})
    assert ckan.list_model_runs()[0]["input_sources"] == []
