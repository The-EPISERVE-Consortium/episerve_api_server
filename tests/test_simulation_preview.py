"""Tests of the simulation-run preview: model lookup, output layout, replicate summary and endpoint."""

import json

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from app.forecast_preview import cache, service, simulation
from app.main import app
from tests.test_forecast_preview_data import parquet

COMMIT = 'a' * 64
OUTPUTS = [{'file': 'states.parquet', 'columns': [
    {'name': 'replicate', 'role': 'replicate'},
    {'name': 'day', 'role': 'time', 'description': 'Day since the start.'},
    {'name': 'S', 'role': 'state', 'description': 'Susceptible persons.'},
    {'name': 'I', 'role': 'state', 'description': 'Infectious persons.'},
    {'name': 'new_infections', 'role': 'flow', 'description': 'New infections.'},
]}]


def states(replicates=3, days=4):
    """A small simulation output: replicate k has k more infectious persons every day."""
    rows = [{'replicate': k, 'day': d, 'S': 100 - d - k, 'I': d + k, 'new_infections': k}
            for k in range(replicates) for d in range(days + 1)]
    return pd.DataFrame(rows)


@pytest.fixture
def world(monkeypatch):
    """A public simulation run with its model entry, artifacts and an in-memory cache."""
    state = {'downloads': [], 'stored': {}, 'task': {'type': 'simulation', 'stochastic': True},
             'output': parquet(states()), 'config': {'r0': 2.5, 'days': 4}}
    packages = {
        'q1': {'extras': [{'key': 'model_qid', 'value': 'Q9'}], 'groups': [{'name': 'type-model-run'}]},
    }

    def get(action, params):
        if params['id'] == 'q9':
            return {'title': 'model__simulation__generic__seir-epiworld', 'extras': [
                {'key': 'model_task', 'value': json.dumps(state['task'])},
                {'key': 'model_outputs', 'value': json.dumps(OUTPUTS)}]}
        return packages[params['id']]

    def download(url, base, limit):
        state['downloads'].append(url)
        assert f'version={COMMIT}' in url
        if '/input/config.json?' in url:
            return json.dumps(state['config']).encode()
        assert '/output/states.parquet?' in url
        return state['output']

    def cached(qid, commit, build, format_version=cache.FORMAT_VERSION):
        key = (qid, commit, format_version)
        if key in state['stored']:
            return {**state['stored'][key], 'cached': True}
        state['stored'][key] = build()
        return {**state['stored'][key], 'cached': False}

    monkeypatch.setattr(service.settings, 'doip_url', 'https://doip.example')
    monkeypatch.setattr(service.ckan, '_get', get)
    monkeypatch.setattr(service.doip, 'latest_version', lambda qid: COMMIT)
    monkeypatch.setattr(service.doip, 'fetch_fdo', lambda qid, version=None: {'profile': {'accessRights': 'open'}})
    monkeypatch.setattr(simulation, 'download_preview_bytes', download)
    monkeypatch.setattr(cache, 'get_or_create', cached)
    return state


def test_preview_summarises_every_state_and_flow_across_replicates(world):
    result = simulation.preview('q1')
    assert result['artifact_commit'] == COMMIT and result['kind'] == 'simulation'
    assert result['model'] == 'model__simulation__generic__seir-epiworld' and result['stochastic'] is True
    assert result['config'] == {'r0': 2.5, 'days': 4}
    assert result['time'] == {'name': 'day', 'description': 'Day since the start.', 'values': [0, 1, 2, 3, 4]}
    assert result['replicates'] == 3 and result['rows'] == 15 and result['sampled'] is False
    series = {s['name']: s for s in result['series']}
    assert list(series) == ['S', 'I', 'new_infections']
    assert series['I']['role'] == 'state' and series['new_infections']['role'] == 'flow'
    assert series['I']['median'] == [1, 2, 3, 4, 5]  # replicates 0..2 add 0, 1, 2
    assert series['I']['lower'] == [0.1, 1.1, 2.1, 3.1, 4.1] and series['I']['upper'] == [1.9, 2.9, 3.9, 4.9, 5.9]
    assert result['format_version'] == simulation.FORMAT_VERSION != cache.FORMAT_VERSION


def test_preview_is_cached_per_artifact_version(world):
    assert not simulation.preview('Q1')['cached']
    assert simulation.preview('Q1')['cached']
    assert len(world['downloads']) == 2


def test_forecast_runs_are_not_previewed_as_simulations(world):
    world['task'] = {'type': 'forecast'}
    with pytest.raises(service.PreviewError, match='not made by a simulation model') as error:
        simulation.preview('Q1')
    assert error.value.status == 404 and world['downloads'] == []


def test_restricted_runs_are_denied_before_any_download(world, monkeypatch):
    monkeypatch.setattr(service.doip, 'fetch_fdo', lambda qid, version=None: {'profile': {'accessRights': 'restricted'}})
    with pytest.raises(service.PreviewError) as error:
        simulation.preview('Q1')
    assert error.value.status == 403 and world['downloads'] == []


def test_a_run_without_its_model_cannot_be_previewed(world, monkeypatch):
    monkeypatch.setattr(service.ckan, '_get', lambda action, params: {'extras': [], 'groups': [{'name': 'type-model-run'}]})
    with pytest.raises(service.PreviewError, match='does not name its model'):
        simulation.preview('Q1')


def test_missing_declared_columns_are_reported(world):
    world['output'] = parquet(states().drop(columns=['I']))
    with pytest.raises(service.PreviewError, match="lacks the declared column\\(s\\): I"):
        simulation.preview('Q1')


def test_a_single_run_without_replicate_column_has_no_spread():
    layout = {'time': {'name': 'day'}, 'replicate': None, 'series': [{'name': 'I', 'role': 'state'}]}
    result = simulation.summarise(parquet(pd.DataFrame({'day': [0, 1, 2], 'I': [1, 3, 2]})), layout)
    assert result['replicates'] == 1
    assert result['series'][0]['median'] == result['series'][0]['lower'] == result['series'][0]['upper'] == [1, 3, 2]


def test_long_runs_are_thinned_but_keep_both_ends():
    layout = {'time': {'name': 'day'}, 'replicate': None, 'series': [{'name': 'I', 'role': 'state'}]}
    days = 3650
    result = simulation.summarise(parquet(pd.DataFrame({'day': range(days + 1), 'I': range(days + 1)})), layout)
    assert result['sampled'] is True and len(result['time']['values']) <= simulation.MAX_POINTS
    assert result['time']['values'][0] == 0 and result['time']['values'][-1] == days
    assert result['series'][0]['median'] == result['time']['values']


@pytest.mark.parametrize('outputs', [
    [],
    [{'file': 'predictions.tsv', 'columns': [{'name': 'day', 'role': 'time'}, {'name': 'I', 'role': 'state'}]}],
    [{'file': 'states.parquet', 'columns': [{'name': 'I', 'role': 'state'}]}],
    [{'file': 'states.parquet', 'columns': [{'name': 'day', 'role': 'time'}, {'name': 'x', 'role': 'value'}]}],
    'nope',
])
def test_outputs_without_a_simulation_table_are_rejected(outputs):
    with pytest.raises(service.PreviewError, match='no simulation output'):
        simulation.simulation_output(outputs)


def test_endpoint_returns_the_preview_and_maps_errors(world):
    client = TestClient(app)
    response = client.get('/model-runs/Q1/simulation-preview')
    assert response.status_code == 200 and response.json()['replicates'] == 3
    assert response.headers['cache-control'] == 'no-store'
    world['task'] = {'type': 'forecast'}
    world['stored'].clear()
    assert client.get('/model-runs/Q1/simulation-preview').status_code == 404
    assert client.get('/model-runs/Q1/simulation-preview?version=nope').status_code == 400
