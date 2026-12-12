"""Build bounded chart series without model names or internal-model assumptions."""

from io import BytesIO
import json
import math
import numbers
import re
from threading import Timer

import duckdb
import pandas as pd
import pyarrow.parquet as pq

from app.sql_validation import validate_transformation_sql

MAX_ROWS = 250_000
MAX_COLUMNS = 100
MAX_DECODED_BYTES = 128 * 1024 * 1024
MAX_SERIES = 100
MAX_POINTS = 1500


def input_frame(data: bytes, sql: str | None) -> pd.DataFrame:
    """Replay saved workflow SQL on its supplied Parquet table in isolation.

    Args:
        data: Bounded bytes from the pinned source file.
        sql: Saved single SELECT, or None when the workflow applied no SQL.

    Returns:
        Complete transformed input within the preview row and column limits.

    Raises:
        ValueError: Source or result exceeds limits, or SQL is unsuitable.
        Exception: Parquet decoding or isolated query execution failed.
    """
    source = pq.ParquetFile(BytesIO(data))
    if (source.metadata.num_rows > MAX_ROWS or len(source.schema_arrow) > MAX_COLUMNS
            or sum(source.metadata.row_group(i).total_byte_size for i in range(source.metadata.num_row_groups)) > MAX_DECODED_BYTES):
        raise ValueError('Input exceeds the preview row or column limit.')
    table = source.read()
    if not sql:
        return table.to_pandas()
    validate_transformation_sql(sql)
    with duckdb.connect(config={
        'enable_external_access': 'false', 'allow_unsigned_extensions': 'false',
        'autoinstall_known_extensions': 'false', 'autoload_known_extensions': 'false',
        'memory_limit': '256MB', 'threads': '1', 'temp_directory': '',
    }) as connection:
        connection.register('df', table)
        connection.execute('SET lock_configuration = true')
        timer = Timer(15, connection.interrupt)
        timer.daemon = True
        timer.start()
        try:
            result = connection.execute(sql)
            columns = [item[0] for item in result.description]
            if len(columns) > MAX_COLUMNS or len(set(columns)) != len(columns):
                raise ValueError('Input has too many or duplicate result columns.')
            rows = result.fetchmany(MAX_ROWS + 1)
            if len(rows) > MAX_ROWS:
                raise ValueError('Transformed input exceeds the preview row limit.')
            return pd.DataFrame(rows, columns=columns)
        finally:
            timer.cancel()


def predictions_frame(data: bytes) -> pd.DataFrame:
    """Decode bounded TSV predictions without guessing numeric dates.

    Args:
        data: Recorded predictions.tsv bytes.

    Returns:
        Output table retaining original axis labels.

    Raises:
        ValueError: Predictions are empty or exceed the preview limits.
    """
    frame = pd.read_csv(BytesIO(data), sep='\t', nrows=MAX_ROWS + 1)
    if frame.empty or len(frame) > MAX_ROWS or len(frame.columns) > MAX_COLUMNS:
        raise ValueError('Predictions are empty or exceed the preview limits.')
    return frame


def _number(value) -> float | None:
    """Convert a chart value to a finite JSON number or a gap.

    Args:
        value: Numeric or missing cell.

    Returns:
        Finite number, or None when the value is missing or nonnumeric.
    """
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError):
        return None


def _axis(value) -> str:
    """Preserve dates, step positions, and categorical axis values as labels.

    Args:
        value: Original axis cell.

    Returns:
        Readable stable axis label, without converting integers to timestamps.
    """
    if pd.isna(value):
        raise ValueError('The time or position column contains missing values.')
    if isinstance(value, (pd.Timestamp,)):
        return value.date().isoformat() if value == value.normalize() else value.isoformat()
    if isinstance(value, numbers.Real) and float(value).is_integer():
        return str(int(value))
    text = str(value)
    return text[:10] if re.fullmatch(r'\d{4}-\d{2}-\d{2}[ T]00:00:00(?:\.0+)?', text) else text


def series(frame: pd.DataFrame, *, forecast: bool) -> list[dict]:
    """Identify generic numeric series, optional groups, and reported quantiles.

    Args:
        frame: Transformed supplied input or recorded prediction table.
        forecast: Whether matching _q10/_q90 columns represent output bounds.

    Returns:
        Series with original x labels, grouping values, and explicit sampling counts.

    Raises:
        ValueError: Columns or grouping cannot yield bounded unambiguous series.
    """
    if frame.empty or len(frame.columns) < 2 or not frame.columns.is_unique:
        raise ValueError('A preview needs an axis and at least one numeric value column.')
    frame = frame.reset_index(drop=True)
    columns = list(frame.columns)
    date_columns = []
    for column in columns:
        sample = frame[column].dropna().head(100)
        if (pd.api.types.is_datetime64_any_dtype(sample) or (len(sample) and sample.map(str).str.fullmatch(
                r'\d{4}-(?:W\d{2}|\d{2}-\d{2}(?:[ T].*)?)').all())):
            date_columns.append(column)
    if len(date_columns) > 1:
        raise ValueError('Multiple time columns were found; use the data table to inspect this output.')
    axis = date_columns[0] if date_columns else columns[0]
    remaining = [column for column in columns if column != axis]
    position_axis = (forecast and 'x_auto_converted' in columns
                     and pd.api.types.is_numeric_dtype(frame[axis])
                     and frame[axis].equals(frame['x_auto_converted'])
                     and bool(((frame[axis] > 0) & (frame[axis] % 1 == 0)).all()))
    numeric = [c for c in remaining if pd.api.types.is_numeric_dtype(frame[c]) and c != 'x_auto_converted']
    if forecast:
        numeric = [c for c in numeric if not (str(c).endswith(('_q10', '_q90')) and str(c)[:-4] in columns)]
    group_columns = [c for c in remaining if c not in numeric and c != 'x_auto_converted'
                     and not pd.api.types.is_numeric_dtype(frame[c]) and not frame[c].isna().all()]
    if len(group_columns) > 6:
        raise ValueError('Too many categorical columns to identify preview series.')
    # Labels determined entirely by the axis (for example a season) do not
    # distinguish simultaneous series. Keep constant labels as provenance.
    constants = {str(c): str(frame[c].iloc[0]) for c in group_columns if frame[c].nunique(dropna=False) == 1}
    group_columns = [c for c in group_columns if c not in constants
                     and frame.groupby(axis, dropna=False)[c].nunique(dropna=False).max() > 1]
    grouped = frame.groupby(group_columns, sort=False, dropna=False) if group_columns else [((), frame)]
    out = []
    for key, group in grouped:
        values = key if isinstance(key, tuple) else (key,)
        labels = {**constants, **{str(c): str(v) for c, v in zip(group_columns, values)}}
        for column in numeric:
            if len(out) >= MAX_SERIES:
                raise ValueError('Too many series; use the source file to explore these data.')
            points = []
            positions = sorted({round(i * (len(group) - 1) / (min(len(group), MAX_POINTS) - 1))
                                for i in range(min(len(group), MAX_POINTS))}) if len(group) > 1 else [0]
            for _, row in group.iloc[positions].iterrows():
                point = {'x': _axis(row[axis]), 'value': _number(row[column])}
                if forecast:
                    point.update(q10=_number(row.get(str(column) + '_q10')), q90=_number(row.get(str(column) + '_q90')))
                points.append(point)
            out.append({'column': str(column), 'axis': str(axis), 'groups': labels,
                        'label': str(column) + (' · ' + ', '.join(f'{k}={v}' for k, v in labels.items()) if labels else ''),
                        'points': points, 'rows': len(group), 'sampled': len(group) > MAX_POINTS,
                        'row_positions': [int(index) + 1 for index in group.index[positions]],
                        'position_axis': position_axis,
                        'duplicate_x': group[axis].duplicated().any().item()})
    if not out:
        raise ValueError('No numeric series could be identified.')
    return out


def _calendar_column(frame: pd.DataFrame) -> tuple[str, list[pd.Timestamp], bool] | None:
    """The one date or ISO-week column of a table, as timestamps.

    Args:
        frame: Supplied input table.

    Returns:
        Column name, its values as timestamps (ISO weeks as their Mondays) and whether they are ISO weeks;
        None when the table has no such column, several, or gaps in it.
    """
    found = []
    for column in frame.columns:
        values = frame[column]
        if values.isna().any() or values.empty:
            continue
        if pd.api.types.is_datetime64_any_dtype(values):
            found.append((str(column), list(pd.to_datetime(values)), False))
            continue
        text = values.map(lambda v: v.isoformat() if hasattr(v, 'isoformat') else str(v))
        if text.str.fullmatch(r'\d{4}-W\d{2}').all():
            found.append((str(column), [pd.Timestamp.fromisocalendar(int(t[:4]), int(t[6:]), 1) for t in text], True))
        elif text.str.fullmatch(r'\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?').all():
            found.append((str(column), list(pd.to_datetime(text, format='ISO8601')), False))
    return found[0] if len(found) == 1 else None


def dated_positions(output: pd.DataFrame, supplied: pd.DataFrame) -> pd.DataFrame:
    """Give predictions that carry row positions the dates of those rows.

    Some models write the 1-indexed row position of the supplied input instead of a date when the input's date
    column is text (with an ``x_auto_converted`` column equal to the axis). When the supplied input has one date
    column with evenly spaced, increasing dates, position p is the date of row p, and positions after the last row
    continue at that spacing. Anything else is returned unchanged.

    Args:
        output: Recorded predictions.
        supplied: The supplied input the model read (after its SQL).

    Returns:
        Predictions with dates (ISO weeks for weekly ISO-week input) in the axis column and no
        ``x_auto_converted``, or ``output`` unchanged.
    """
    if 'x_auto_converted' not in output.columns or len(supplied) < 2:
        return output
    calendar = _calendar_column(supplied)
    if not calendar or calendar[0] not in output.columns or calendar[0] == 'x_auto_converted':
        return output
    column, dates, weeks = calendar
    positions = output[column]
    if (not pd.api.types.is_numeric_dtype(positions) or not positions.equals(output['x_auto_converted'])
            or not ((positions > 0) & (positions % 1 == 0)).all()):
        return output
    steps = {later - earlier for earlier, later in zip(dates, dates[1:])}
    if len(steps) != 1 or next(iter(steps)) <= pd.Timedelta(0):
        return output
    step, last = next(iter(steps)), len(dates)

    def label(position: int) -> str:
        moment = dates[position - 1] if position <= last else dates[-1] + step * (position - last)
        if weeks:
            year, week, _ = moment.isocalendar()
            return f'{year}-W{week:02d}'
        return moment.date().isoformat() if moment == moment.normalize() else moment.isoformat()

    return output.drop(columns=['x_auto_converted']).assign(**{column: [label(int(p)) for p in positions]})


def table(frame: pd.DataFrame) -> dict:
    """Provide a small escaped-by-the-client table for ambiguous chart mappings.

    Args:
        frame: Supplied input or predictions with original columns.

    Returns:
        String cells for the first one hundred rows, plus the total row count.
    """
    return {'columns': [str(column) for column in frame.columns], 'rows': [
        ['' if pd.isna(value) else str(value) for value in row]
        for row in frame.head(100).itertuples(index=False, name=None)], 'total': len(frame)}



def manual_table(frame: pd.DataFrame) -> dict:
    """Provide bounded, aligned column samples for explicit X/Y selection.

    Args:
        frame: Complete readable input after workflow SQL, or recorded predictions.

    Returns:
        Column types, duplicate-coordinate flags, original row numbers, and an
        evenly spaced sample covering the full file within 192 KiB. Missing
        cells remain null; long text cells are explicitly marked as truncated.
    """
    columns = []
    for name in frame.columns:
        values = frame[name].dropna()
        numeric = pd.api.types.is_numeric_dtype(values) or (
            not values.empty and pd.to_numeric(values, errors='coerce').notna().all())
        columns.append({'name': str(name), 'numeric': bool(numeric),
                        'duplicate': bool(values.duplicated().any())})
    count = min(len(frame), MAX_POINTS, max(2, 12000 // max(1, len(columns))))
    positions = sorted({round(i * (len(frame) - 1) / (count - 1)) for i in range(count)}) if count > 1 else list(range(count))
    rows, truncated = [], False
    for row in frame.iloc[positions].itertuples(index=False, name=None):
        cells = []
        for value, column in zip(row, columns):
            if pd.isna(value):
                cells.append(None)
            elif column['numeric']:
                cells.append(_number(value))
            else:
                text = _axis(value)
                encoded = text.encode('utf-8')
                truncated = truncated or len(encoded) > 128
                cells.append(encoded[:128].decode('utf-8', errors='ignore'))
        rows.append(cells)
    payload = {'columns': columns, 'rows': rows, 'row_numbers': [index + 1 for index in positions],
               'total': len(frame), 'sampled': len(rows) < len(frame), 'truncated': truncated}
    while len(json.dumps(payload).encode()) > 192 * 1024 and len(payload['rows']) > 2:
        indices = sorted(set(range(0, len(payload['rows']), 2)) | {len(payload['rows']) - 1})
        payload['rows'] = [payload['rows'][i] for i in indices]
        payload['row_numbers'] = [payload['row_numbers'][i] for i in indices]
        payload['sampled'] = True
    return payload
