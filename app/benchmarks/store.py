"""MariaDB storage for benchmark definitions (database ``benchmarks``, table ``benchmarks``).

The database user has no DELETE right: benchmarks are retired by setting ``retired_at``.
A final benchmark (``finalized_at`` set) is immutable: updates re-check the state inside
one transaction (``SELECT … FOR UPDATE``) before changing anything.
"""

import json
from datetime import date, datetime

from app import db
from app.benchmarks.definition import Benchmark, covariates_from_row, covariates_json, filters_from_row
from app.benchmarks.errors import NotDraft


def _connect():
    return db.connect()


_SELECT = (
    "SELECT b.id, b.name, b.description, b.dataset_qid, b.target_column, b.date_column, b.filters, "
    "b.test_start, b.test_end, b.history_start, b.history_end, b.input_filename, "
    "b.component_name, b.prediction_length, b.truth_points, b.data_commit, b.covariates, b.materialized, b.target_preview, b.created_by, "
    "(SELECT u.name FROM users u WHERE u.id = b.created_by) AS created_by_name, "
    "CAST(b.created_at AS CHAR) AS created_at, CAST(b.finalized_at AS CHAR) AS finalized_at, "
    "CAST(b.retired_at AS CHAR) AS retired_at, "
    "(SELECT COUNT(*) FROM entries e WHERE e.benchmark_id = b.id AND e.removed_at IS NULL) AS entry_count "
    "FROM benchmarks b"
)


def state(row: dict) -> str:
    """``"retired"``, ``"final"`` or ``"draft"`` for a benchmark row."""
    if row.get("retired_at"):
        return "retired"
    return "final" if row.get("finalized_at") else "draft"


def is_public(row: dict) -> bool:
    """True once the benchmark was finalized (retired or not); anything never finalized is not public."""
    return bool(row.get("finalized_at"))


def benchmark_from_row(row: dict) -> Benchmark:
    """The definition stored in a benchmark row."""
    return Benchmark(
        dataset_qid=row["dataset_qid"], target_column=row["target_column"], date_column=row["date_column"],
        test_start=row["test_start"], test_end=row["test_end"], filters=tuple(filters_from_row(row)),
        covariates=covariates_from_row(row), history_start=row.get("history_start"),
        history_end=row.get("history_end"), input_filename=row.get("input_filename") or "input.parquet",
        prediction_length=row.get("prediction_length"), data_commit=row.get("data_commit"),
    )


def _definition_params(name: str, description: str | None, b: Benchmark) -> tuple:
    return (name, description, b.dataset_qid, b.target_column, b.date_column,
            json.dumps([list(pair) for pair in b.filters]) if b.filters else None,
            b.test_start, b.test_end, b.history_start, b.history_end, b.input_filename, covariates_json(b.covariates))


def create_draft(name: str, description: str | None, benchmark: Benchmark, created_by: int | None = None) -> int:
    """Insert a draft benchmark (made by the user with id ``created_by``) and return its id."""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO benchmarks (name, description, dataset_qid, target_column, date_column, "
                "filters, test_start, test_end, history_start, history_end, input_filename, covariates, "
                "created_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (*_definition_params(name, description, benchmark), created_by),
            )
            conn.commit()
            return cur.lastrowid
    finally:
        conn.close()


def _lock_draft(cur, conn, benchmark_id: int) -> bool:
    """Lock the row; False if unknown; raise NotDraft if it is final or retired."""
    cur.execute("SELECT finalized_at, retired_at FROM benchmarks WHERE id = %s FOR UPDATE", (benchmark_id,))
    row = cur.fetchone()
    if row is None:
        return False
    if row["finalized_at"] or row["retired_at"]:
        conn.rollback()
        raise NotDraft(f"Benchmark {benchmark_id} is final or retired and cannot be changed.")
    return True


def update_draft(benchmark_id: int, name: str, description: str | None, benchmark: Benchmark) -> bool:
    """Replace the definition of a draft; False if the id is unknown.

    Raises:
        NotDraft: If the benchmark is final or retired.
    """
    conn = _connect()
    try:
        with conn.cursor() as cur:
            if not _lock_draft(cur, conn, benchmark_id):
                return False
            cur.execute(
                "UPDATE benchmarks SET name = %s, description = %s, dataset_qid = %s, target_column = %s, "
                "date_column = %s, filters = %s, test_start = %s, test_end = %s, "
                "history_start = %s, history_end = %s, input_filename = %s, covariates = %s WHERE id = %s",
                (*_definition_params(name, description, benchmark), benchmark_id),
            )
        conn.commit()
        return True
    finally:
        conn.close()


def finalize(
    benchmark_id: int, *, data_commit: str, component_name: str, truth_points: int,
    prediction_length: int, history_end: date, materialized: dict | None = None, target_preview: dict | None = None,
    finalized_at: datetime | None = None,
) -> bool:
    """Freeze a draft and atomically store its generated manifest and target image.

    Args:
        benchmark_id: Draft to finalize.
        data_commit: Pinned source data commit.
        component_name: Target dataset component.
        truth_points: Number of held-out observations.
        prediction_length: Derived forecast horizon.
        history_end: Resolved input window boundary.
        materialized: Generated-file manifest and recipe.
        target_preview: Static images for the dedicated target_preview column.
        finalized_at: Timestamp shared with the descriptor, or database time when omitted.

    Returns:
        Whether a known draft was finalized.

    Raises:
        NotDraft: If the benchmark is already final or retired.
    """
    conn = _connect()
    try:
        with conn.cursor() as cur:
            if not _lock_draft(cur, conn, benchmark_id):
                return False
            cur.execute(
                "UPDATE benchmarks SET data_commit = %s, component_name = %s, truth_points = %s, "
                "prediction_length = %s, history_end = %s, materialized = %s, target_preview = %s, "
                "finalized_at = COALESCE(%s, NOW()) WHERE id = %s",
                (data_commit, component_name, truth_points, prediction_length, history_end,
                 json.dumps(materialized) if materialized else None,
                 json.dumps(target_preview) if target_preview else None, finalized_at, benchmark_id),
            )
        conn.commit()
        return True
    finally:
        conn.close()


def set_materialized(benchmark_id: int, materialized: dict) -> None:
    """Record (or replace, when the files are regenerated) the manifest of a final benchmark's generated objects."""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE benchmarks SET materialized = %s WHERE id = %s AND finalized_at IS NOT NULL", (json.dumps(materialized), benchmark_id))
        conn.commit()
    finally:
        conn.close()


def set_target_preview(benchmark_id: int, preview: dict, *, expected_commit: str) -> bool:
    """Populate the dedicated preview column without changing the frozen manifest.

    Args:
        benchmark_id: Final benchmark to update.
        preview: Static target images and their point counts.
        expected_commit: Generated-file commit read before rendering.

    Returns:
        Whether an image was attached to an unchanged final manifest.
    """
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE benchmarks SET target_preview = %s "
                "WHERE id = %s AND finalized_at IS NOT NULL AND retired_at IS NULL "
                "AND JSON_UNQUOTE(JSON_EXTRACT(materialized, '$.commit')) = %s "
                "AND target_preview IS NULL",
                (json.dumps(preview), benchmark_id, expected_commit),
            )
            updated = cur.rowcount == 1
        conn.commit()
        return updated
    finally:
        conn.close()


def set_definition(benchmark_id: int, definition: dict, *, expected_commit: str) -> bool:
    """Attach a descriptor pointer while preserving frozen data versions.

    Args:
        benchmark_id: Existing final benchmark receiving an export pointer.
        definition: Descriptor component identity, checksum, and containing commit.
        expected_commit: Original generated-data commit guarded by the update.

    Returns:
        Whether a missing pointer was added to the unchanged final manifest.
    """
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE benchmarks SET materialized = JSON_SET(materialized, '$.definition', JSON_EXTRACT(%s, '$')) "
                "WHERE id = %s AND finalized_at IS NOT NULL AND retired_at IS NULL "
                "AND JSON_UNQUOTE(JSON_EXTRACT(materialized, '$.commit')) = %s "
                "AND JSON_EXTRACT(materialized, '$.definition') IS NULL",
                (json.dumps(definition), benchmark_id, expected_commit),
            )
            updated = cur.rowcount == 1
        conn.commit()
        return updated
    finally:
        conn.close()


def replace_definition(benchmark_id: int, definition: dict, *, expected_commit: str, expected_sha256: str) -> bool:
    """Replace the descriptor pointer of a finalized benchmark, if it is still the one that was read.

    Args:
        benchmark_id: Finalized (possibly retired) benchmark whose descriptor was rewritten.
        definition: New descriptor component identity, checksum, and containing commit.
        expected_commit: Generated-data commit that must still be pinned.
        expected_sha256: Checksum of the descriptor that was rewritten.

    Returns:
        Whether the pointer was replaced in the unchanged manifest.
    """
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE benchmarks SET materialized = JSON_SET(materialized, '$.definition', JSON_EXTRACT(%s, '$')) "
                "WHERE id = %s AND finalized_at IS NOT NULL "
                "AND JSON_UNQUOTE(JSON_EXTRACT(materialized, '$.commit')) = %s "
                "AND JSON_UNQUOTE(JSON_EXTRACT(materialized, '$.definition.sha256')) = %s",
                (json.dumps(definition), benchmark_id, expected_commit, expected_sha256),
            )
            updated = cur.rowcount == 1
        conn.commit()
        return updated
    finally:
        conn.close()


def set_description(benchmark_id: int, description: str | None) -> None:
    """Replace the description of a benchmark in any state (it is not part of the frozen definition)."""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE benchmarks SET description = %s WHERE id = %s", (description, benchmark_id))
        conn.commit()
    finally:
        conn.close()


def retire(benchmark_id: int) -> bool:
    """Hide a benchmark; True if it was not retired yet."""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE benchmarks SET retired_at = NOW() WHERE id = %s AND retired_at IS NULL", (benchmark_id,))
            conn.commit()
            return cur.rowcount > 0
    finally:
        conn.close()


def _list(where: str) -> list[dict]:
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"{_SELECT} WHERE {where} ORDER BY b.created_at DESC, b.id DESC")
            return list(cur.fetchall())
    finally:
        conn.close()


def list_final() -> list[dict]:
    """Final, not retired benchmarks (public), newest first, with active-entry counts."""
    return _list("b.finalized_at IS NOT NULL AND b.retired_at IS NULL")


def list_finalized() -> list[dict]:
    """Finalized benchmarks, retired ones included, newest first."""
    return _list("b.finalized_at IS NOT NULL")


def list_drafts() -> list[dict]:
    """Draft benchmarks, newest first."""
    return _list("b.finalized_at IS NULL AND b.retired_at IS NULL")


def get(benchmark_id: int) -> dict | None:
    """One benchmark row in any state, or None."""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"{_SELECT} WHERE b.id = %s", (benchmark_id,))
            return cur.fetchone()
    finally:
        conn.close()
