"""Previews of simulation runs: the spread of each state and flow across the replicates.

A simulation model's card names its output file and the role of every column
(``time``, ``replicate``, ``state``, ``flow``). The preview reads that file from
the run at an exact artifact version and summarises, per time step, the median
and the 5 % and 95 % quantiles across replicates. Nothing is model-specific: an
SEIR model and any other compartment model are previewed alike.
"""

from io import BytesIO
import json

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from app.clients import ckan
from app.config import settings
from app.dataset_preview import download_preview_bytes
from app.forecast_preview import cache
from app.forecast_preview.service import PreviewError, public_run

# Separate from the forecast preview's format so the two never share cache entries.
FORMAT_VERSION = 1001
QUANTILES = (0.05, 0.5, 0.95)
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
MAX_ROWS = 5_000_000
MAX_POINTS = 750  # time steps sent to the browser; longer runs are evenly thinned, keeping both ends
MAX_SERIES = 12


def _json(value: str | None, default):
    """Decode a JSON catalog extra, falling back on missing or malformed values."""
    try:
        return json.loads(value) if value else default
    except (TypeError, ValueError):
        return default


def model_card(run_extras: dict) -> dict:
    """Read the task and outputs of the model that produced a run.

    Args:
        run_extras: Catalog extras of the run; ``model_qid`` names the model entry.

    Returns:
        ``{"name", "task", "outputs"}`` from the model's catalog entry.

    Raises:
        PreviewError: The run names no model, or the model entry is missing.
    """
    model_qid = run_extras.get('model_qid') or ''
    if not model_qid:
        raise PreviewError('The run does not name its model.', 404)
    try:
        package = ckan._get('package_show', {'id': model_qid.lower()})
    except Exception as exc:
        raise PreviewError('The model of this run is not in the catalog.', 404) from exc
    extras = {e['key']: e['value'] for e in package.get('extras', [])}
    return {'name': package.get('title') or package.get('name') or model_qid,
            'task': _json(extras.get('model_task'), {}),
            'outputs': _json(extras.get('model_outputs'), [])}


def simulation_output(outputs: list) -> tuple[str, dict]:
    """Choose the output file to preview and the columns of each role.

    Args:
        outputs: ``episerve:outputs`` of the model card.

    Returns:
        The file name and ``{"time": column, "replicate": column or None, "series": [column, ...]}``,
        where every column is its card entry (name, role, description).

    Raises:
        PreviewError: No Parquet output has a time column and at least one state or flow column.
    """
    for output in outputs if isinstance(outputs, list) else []:
        if not isinstance(output, dict) or not str(output.get('file', '')).endswith('.parquet'):
            continue
        columns = [c for c in output.get('columns') or [] if isinstance(c, dict) and c.get('name')]
        time = next((c for c in columns if c.get('role') == 'time'), None)
        replicate = next((c for c in columns if c.get('role') == 'replicate'), None)
        series = [c for c in columns if c.get('role') in ('state', 'flow')][:MAX_SERIES]
        if time and series:
            return output['file'], {'time': time, 'replicate': replicate, 'series': series}
    raise PreviewError('The model card declares no simulation output that can be previewed.')


def _thin(count: int) -> np.ndarray:
    """Indexes of at most MAX_POINTS evenly spaced time steps, always including the first and last."""
    if count <= MAX_POINTS:
        return np.arange(count)
    return np.unique(np.linspace(0, count - 1, MAX_POINTS).round().astype(int))


def _values(series: pd.Series) -> list:
    """JSON-safe numbers: integers stay integers, missing values become null."""
    return [None if pd.isna(v) else (int(v) if float(v).is_integer() else round(float(v), 6)) for v in series]


def summarise(data: bytes, layout: dict) -> dict:
    """Summarise a simulation output across its replicates.

    Args:
        data: Bounded Parquet bytes of the output file.
        layout: Columns by role, from ``simulation_output``.

    Returns:
        Time values and, per state and flow column, the median and the 5 % and 95 % quantiles.

    Raises:
        PreviewError: Declared columns are missing or the file is too large.
    """
    source = pq.ParquetFile(BytesIO(data))
    if source.metadata.num_rows > MAX_ROWS:
        raise PreviewError('The simulation output exceeds the preview row limit.')
    time, replicate = layout['time']['name'], (layout['replicate'] or {}).get('name')
    names = [c['name'] for c in layout['series']]
    wanted = [time] + ([replicate] if replicate else []) + names
    missing = [name for name in wanted if name not in source.schema_arrow.names]
    if missing:
        raise PreviewError('The output lacks the declared column(s): ' + ', '.join(missing) + '.')
    frame = source.read(columns=wanted).to_pandas()
    for name in names:
        if not pd.api.types.is_numeric_dtype(frame[name]):
            raise PreviewError(f'The declared column {name!r} is not numeric.')
    grouped = frame.groupby(time, sort=True)[names]
    bands = {q: grouped.quantile(q) for q in QUANTILES}
    keep = _thin(len(bands[0.5]))
    replicates = int(frame[replicate].nunique()) if replicate else 1
    return {
        'time': {'name': time, 'description': layout['time'].get('description', ''),
                 'values': _values(bands[0.5].index.to_series().iloc[keep])},
        'replicates': replicates,
        'rows': int(len(frame)),
        'sampled': len(keep) < len(bands[0.5]),
        'quantiles': [QUANTILES[0], QUANTILES[-1]],
        'series': [{'name': c['name'], 'role': c['role'], 'description': c.get('description', ''),
                    'median': _values(bands[0.5][c['name']].iloc[keep]),
                    'lower': _values(bands[QUANTILES[0]][c['name']].iloc[keep]),
                    'upper': _values(bands[QUANTILES[-1]][c['name']].iloc[keep])}
                   for c in layout['series']],
    }


def preview(qid: str, version: str | None = None) -> dict:
    """Resolve a public simulation run and fetch or populate its preview cache.

    Args:
        qid: Run QID from the request.
        version: Optional exact run artifact commit; otherwise resolve its newest version.

    Returns:
        The run's configuration and the summary of its simulation output.

    Raises:
        PreviewError: Invalid identifier, denied access, no simulation model, or unreadable output.
        cache.PreviewBusy: Another process is building the same preview.
        Exception: Upstream services or the database are unavailable.
    """
    qid = qid.upper()
    extras, commit = public_run(qid, version)
    model = model_card(extras)
    if (model['task'] or {}).get('type') != 'simulation':
        raise PreviewError('This run was not made by a simulation model.', 404)
    file, layout = simulation_output(model['outputs'])

    def build() -> dict:
        base = f'{settings.doip_url.rstrip("/")}/doip/retrieve/{qid}'
        try:
            config = json.loads(download_preview_bytes(f'{base}/input/config.json?version={commit}',
                                                       settings.doip_url, 1024 * 1024))
        except Exception as exc:
            raise PreviewError('The saved run configuration could not be read.') from exc
        try:
            data = download_preview_bytes(f'{base}/output/{file}?version={commit}', settings.doip_url, MAX_OUTPUT_BYTES)
        except Exception as exc:
            raise PreviewError(f'The simulation output {file} could not be read.') from exc
        return {'run_qid': qid, 'artifact_commit': commit, 'format_version': FORMAT_VERSION, 'kind': 'simulation',
                'model': model['name'], 'stochastic': bool(model['task'].get('stochastic')),
                'config': config if isinstance(config, dict) else {}, 'file': file,
                **summarise(data, layout), 'cacheable': True}

    return cache.get_or_create(qid, commit, build, FORMAT_VERSION)
