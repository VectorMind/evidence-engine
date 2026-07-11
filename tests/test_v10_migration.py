"""Milestone 1 proof: versioned, idempotent, resumable v10-to-split-store migration.

Builds a populated pre-split ("v10 monolith") catalog fixture directly with
`_apply_schema` (bypassing the current split-dataset loader, since that is
exactly what no longer exists after the split) and exercises
`create_catalog()`'s migration path against it.
"""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from even.catalog import (
    CATALOG_USER_VERSION,
    ENTITY_TABLE_NAMES,
    LEGACY_CATALOG_USER_VERSION,
    MIGRATION_ID,
    MIGRATION_TRUST_NOTE,
    STATE_USER_VERSION,
    _apply_schema,
    _copy_entity_rows,
    _create_or_check_state,
    _record_migration,
    create_catalog,
    load_all_catalog_tables,
)
from even.entities import show_entity
from even.paths import catalog_path, state_path


def _build_legacy_v10_monolith(*, entity_count: int = 1, extra_links: list[tuple] | None = None) -> None:
    """Create a single-file, pre-split catalog with populated entity rows.

    Mirrors the shape `create_catalog()` produced before Milestone 1: every
    table (current + entity/review) in one file at `user_version == 10`.
    """

    path = catalog_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tables = load_all_catalog_tables()
    conn = sqlite3.connect(path)
    try:
        _apply_schema(conn, tables, user_version=LEGACY_CATALOG_USER_VERSION, dataset="corpus_cache")
        now = "2020-01-01T00:00:00Z"
        for index in range(entity_count):
            conn.execute(
                """
                INSERT INTO entities
                (entity_id, entity_kind, canonical_name, description, entity_status,
                 review_status, confidence, producer, created_at, updated_at, attrs_json)
                VALUES (?, 'organization', ?, NULL, 'proposed', 'accepted', NULL, 'human', ?, ?, NULL)
                """,
                (f"ent_legacy_{index}", f"Legacy Org {index}", now, now),
            )
        for link_id, entity_id, ref, status in extra_links or []:
            conn.execute(
                """
                INSERT INTO entity_evidence_links
                (link_id, entity_id, evidence_ref, link_role, link_status,
                 confidence, producer, created_at, attrs_json)
                VALUES (?, ?, ?, 'mention', ?, NULL, 'human', ?, NULL)
                """,
                (link_id, entity_id, ref, status, now),
            )
        conn.execute(
            """
            INSERT INTO review_tasks
            (task_id, task_kind, entity_id, evidence_ref, task_status, priority,
             producer, created_at, updated_at, attrs_json)
            VALUES ('task_legacy_0', 'entity_link', 'ent_legacy_0', NULL, 'open', 0,
                    'human', ?, ?, NULL)
            """,
            (now, now),
        )
        conn.commit()
    finally:
        conn.close()


def test_v10_monolith_migrates_entity_rows_without_loss(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _build_legacy_v10_monolith(entity_count=3)

    result = create_catalog()

    assert result["status"] in {"created", "current"}
    migration = result["migration"]
    assert migration["status"] == "completed"
    assert migration["row_counts"]["entities"] == {"source": 3, "destination": 3}
    assert migration["row_counts"]["review_tasks"] == {"source": 1, "destination": 1}
    assert migration["trust_note"] == MIGRATION_TRUST_NOTE
    assert "trust baseline" in migration["trust_note"]

    with sqlite3.connect(catalog_path()) as conn:
        current_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        current_version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert set(ENTITY_TABLE_NAMES).isdisjoint(current_tables)
    assert current_version == CATALOG_USER_VERSION

    with sqlite3.connect(state_path()) as conn:
        state_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        names = [
            row[0]
            for row in conn.execute(
                "SELECT canonical_name FROM entities ORDER BY entity_id"
            ).fetchall()
        ]
        state_version = conn.execute("PRAGMA user_version").fetchone()[0]
        migration_row = conn.execute(
            "SELECT status FROM schema_migrations WHERE migration_id = ?", (MIGRATION_ID,)
        ).fetchone()
    assert set(ENTITY_TABLE_NAMES) <= state_tables
    assert names == ["Legacy Org 0", "Legacy Org 1", "Legacy Org 2"]
    assert state_version == STATE_USER_VERSION
    assert migration_row[0] == "completed"

    shown = show_entity("ent_legacy_0")
    assert shown["status"] == "ok"
    assert shown["entity"]["canonical_name"] == "Legacy Org 0"


def test_v10_migration_is_idempotent_on_rerun(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _build_legacy_v10_monolith(entity_count=2)

    first = create_catalog()
    assert first["migration"]["status"] == "completed"

    second = create_catalog()
    assert second["status"] == "current"
    assert "migration" not in second

    with sqlite3.connect(state_path()) as conn:
        count = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    assert count == 2


def test_v10_migration_resumes_after_interruption_before_drop_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Simulate a crash after state is populated+recorded but before the
    current store's entity tables are dropped. `create_catalog()` must detect
    the still-present entity tables (`user_version == 10`) and resume by
    finishing the migration, without duplicating already-copied rows."""

    monkeypatch.chdir(tmp_path)
    _build_legacy_v10_monolith(entity_count=1)

    _create_or_check_state()
    row_counts = _copy_entity_rows(catalog_path(), state_path())
    _record_migration(
        status="completed",
        started_at="2020-01-01T00:00:00Z",
        completed_at="2020-01-01T00:00:01Z",
        detail={"row_counts": row_counts, "trust_note": MIGRATION_TRUST_NOTE},
    )

    with sqlite3.connect(catalog_path()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == LEGACY_CATALOG_USER_VERSION
        assert conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 1

    result = create_catalog()
    assert result["status"] in {"created", "current"}

    with sqlite3.connect(catalog_path()) as conn:
        current_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert set(ENTITY_TABLE_NAMES).isdisjoint(current_tables)
    assert version == CATALOG_USER_VERSION

    with sqlite3.connect(state_path()) as conn:
        count = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    assert count == 1


def test_unresolvable_accepted_link_aborts_migration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _build_legacy_v10_monolith(
        entity_count=1,
        extra_links=[
            ("link_dangling", "ent_legacy_0", "corpus_cache.document_objects.does-not-exist", "accepted"),
        ],
    )

    result = create_catalog()

    assert result["status"] == "failed"
    assert result["error_kind"] == "migration_failed"
    migration = result["migration"]
    assert migration["status"] == "failed"
    assert migration["error_kind"] == "unresolvable_accepted_link"
    assert migration["unresolvable_links"][0]["link_id"] == "link_dangling"

    # Current store must still be the untouched v10 monolith: migration
    # aborted before the drop step, never partially applied.
    with sqlite3.connect(catalog_path()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == LEGACY_CATALOG_USER_VERSION
        assert _table_exists(conn, "entities")


def test_unresolvable_proposed_link_is_quarantined_not_aborted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _build_legacy_v10_monolith(
        entity_count=1,
        extra_links=[
            ("link_proposed_dangling", "ent_legacy_0", "corpus_cache.document_objects.does-not-exist", "proposed"),
        ],
    )

    result = create_catalog()

    assert result["status"] in {"created", "current"}
    migration = result["migration"]
    assert migration["status"] == "completed"
    assert migration["quarantined_links"][0]["link_id"] == "link_proposed_dangling"
    assert migration["quarantined_links"][0]["link_status"] == "proposed"

    # The link row itself is still copied (reported, never silently dropped).
    with sqlite3.connect(state_path()) as conn:
        row = conn.execute(
            "SELECT link_status FROM entity_evidence_links WHERE link_id = 'link_proposed_dangling'"
        ).fetchone()
    assert row is not None
    assert row[0] == "proposed"


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table_name,)
    ).fetchone()
    return row is not None
