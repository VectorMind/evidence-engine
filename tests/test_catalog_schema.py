from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from even.catalog import (
    CATALOG_SCHEMA_VERSION,
    CATALOG_USER_VERSION,
    STATE_USER_VERSION,
    _apply_schema,
    create_catalog,
)
from even.catalog import load_all_catalog_tables, load_catalog_tables
from even.paths import catalog_path, state_path


ENTITY_TABLES = {
    "entities",
    "entity_aliases",
    "entity_evidence_links",
    "entity_classifications",
    "entity_attributes",
    "entity_relationships",
    "review_tasks",
}


def test_catalog_contract_declares_entity_layer_tables() -> None:
    tables = {table.name: table for table in load_all_catalog_tables()}

    assert CATALOG_SCHEMA_VERSION == "0.12"
    assert ENTITY_TABLES <= set(tables)
    assert CATALOG_USER_VERSION == 12
    assert {column.name for column in tables["entities"].columns} >= {
        "entity_id",
        "entity_kind",
        "canonical_name",
        "review_status",
        "attrs_json",
    }
    assert {column.name for column in tables["entity_evidence_links"].columns} >= {
        "entity_id",
        "evidence_ref",
        "link_role",
        "link_status",
    }


def test_entity_layer_tables_live_only_in_corpus_state_dataset() -> None:
    cache_tables = {table.name for table in load_catalog_tables("corpus_cache")}
    state_tables = {table.name for table in load_catalog_tables("corpus_state")}

    assert ENTITY_TABLES <= state_tables
    assert cache_tables.isdisjoint(ENTITY_TABLES)
    assert state_tables.isdisjoint(cache_tables)


def test_load_catalog_tables_rejects_unknown_dataset() -> None:
    with pytest.raises(ValueError):
        load_catalog_tables("not_a_real_dataset")


def test_created_catalog_contains_entity_layer_tables() -> None:
    result = create_catalog()

    assert result["status"] == "created"
    assert ENTITY_TABLES <= set(result["state"]["expected_tables"])
    assert ENTITY_TABLES.isdisjoint(result["current"]["expected_tables"])

    with sqlite3.connect(catalog_path()) as conn:
        current_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        current_user_version = conn.execute("PRAGMA user_version").fetchone()[0]

    with sqlite3.connect(state_path()) as conn:
        state_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        state_user_version = conn.execute("PRAGMA user_version").fetchone()[0]

    assert ENTITY_TABLES.isdisjoint(current_tables)
    assert ENTITY_TABLES <= state_tables
    assert current_user_version == CATALOG_USER_VERSION
    assert state_user_version == STATE_USER_VERSION


def test_state_store_migrates_additively_from_older_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Milestone 2 proof: an existing older-version state store is migrated in
    place, additively, never reset. Unlike the current, rebuildable catalog
    (wipe-and-rebuild on a version mismatch), the durable state store's
    schema changes are purely additive, so an older store is brought forward
    without touching its existing rows.
    """

    monkeypatch.chdir(tmp_path)

    v1_table_names = {
        "schema_migrations",
        "entities",
        "entity_aliases",
        "entity_evidence_links",
        "entity_classifications",
        "entity_attributes",
        "entity_relationships",
        "review_tasks",
    }
    v1_tables = [
        table for table in load_catalog_tables("corpus_state") if table.name in v1_table_names
    ]
    state_path().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(state_path())
    try:
        _apply_schema(conn, v1_tables, user_version=1, dataset="corpus_state")
        conn.execute(
            """
            INSERT INTO entities
            (entity_id, entity_kind, canonical_name, description, entity_status,
             review_status, confidence, producer, created_at, updated_at, attrs_json)
            VALUES ('ent_x', 'organization', 'Acme', NULL, 'proposed', 'accepted',
                    NULL, 'human', '2020-01-01T00:00:00Z', '2020-01-01T00:00:00Z', NULL)
            """
        )
        conn.commit()
    finally:
        conn.close()

    result = create_catalog()

    assert result["status"] == "created"
    assert result["state"]["migrated"] is True

    with sqlite3.connect(state_path()) as conn:
        tables_after = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        version_after = conn.execute("PRAGMA user_version").fetchone()[0]
        preserved = conn.execute(
            "SELECT canonical_name FROM entities WHERE entity_id = 'ent_x'"
        ).fetchone()

    assert {"source_revisions", "provenance_activities", "evidence_occurrences", "activity_occurrences"} <= tables_after
    assert version_after == STATE_USER_VERSION
    assert preserved == ("Acme",)

    # Re-running is idempotent: no duplicate migration, no error.
    second = create_catalog()
    assert second["status"] == "current"
    assert "migrated" not in second["state"]
