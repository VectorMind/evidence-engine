"""SQLite catalog/state store creation, v10 migration, and status reporting.

Two physically independent SQLite files back the ``corpus_cache``/
``corpus_state`` datasets declared in ``catalog.yaml``: the current,
rebuildable ``catalog/catalog.sqlite`` and the durable ``state/state.sqlite``.
See the Catalog Contract and Migration Trust Contract in
``specifications/corpus-cache-cli/spec.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable

import yaml

from even.contracts import read_contract_text
from even.db import catalog_connection, ensure_wal, journal_mode, state_connection
from even.paths import catalog_path, state_path


CATALOG_SCHEMA_VERSION = "0.12"
CATALOG_USER_VERSION = 12
"""Current, rebuildable store version -- ``document_objects``/``media_assets``
gained an ``occurrence_id`` pin column in Milestone 2. ``LEGACY_CATALOG_USER_VERSION``
is the pre-split monolith the v10 migration still migrates from."""

LEGACY_CATALOG_USER_VERSION = 10

STATE_SCHEMA_VERSION = "0.2"
STATE_USER_VERSION = 2
"""Durable state store version -- Milestone 2 added the immutable evidence
ledger (``source_revisions``, ``provenance_activities``,
``evidence_occurrences``, ``activity_occurrences``) and
``entity_evidence_links.logical_ref``. Unlike the current store, the state
store never resets forward: an existing store at an older version is migrated
additively in place (see ``_migrate_state_schema_forward``), since its schema
changes are purely additive and its rows must never be wiped."""

STATE_INVARIANT_TABLES = ("source_revisions", "evidence_occurrences")
"""State tables whose rows reject UPDATE/DELETE once inserted (append/insert-only)."""

ENTITY_TABLE_NAMES = (
    "entities",
    "entity_aliases",
    "entity_evidence_links",
    "entity_classifications",
    "entity_attributes",
    "entity_relationships",
    "review_tasks",
)

MIGRATION_ID = "v10_to_split_store"
MIGRATION_DESCRIPTION = (
    "Copy v10 entity/review rows from the monolithic catalog into the split "
    "state store, then drop them from the current store."
)
MIGRATION_TRUST_NOTE = (
    "Migration establishes the trust baseline going forward; v10 did not "
    "store immutable evidence occurrences, so this migration cannot prove "
    "what content was visible at original review time. Occurrence pinning "
    "for migrated links lands in Milestone 2 of the linked plan packet "
    "(plans/2026-07/10-engine-improvements)."
)

ConnectionFactory = Callable[..., Any]


@dataclass(frozen=True)
class Column:
    name: str
    kind: str
    ref: str | None = None


@dataclass(frozen=True)
class Index:
    name: str
    columns: tuple[str, ...]
    unique: bool = False


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    indexes: tuple[Index, ...]


def load_catalog_tables(dataset: str) -> list[Table]:
    """Load table definitions for one named dataset from catalog.yaml.

    ``dataset`` must be an explicit dataset name (``corpus_cache`` or
    ``corpus_state``); a table's physical store is never inferred from its
    name, and no table definition is duplicated across datasets.
    """

    data = yaml.safe_load(read_contract_text("catalog.yaml"))
    datasets = {d["name"]: d for d in data["datasets"]}
    if dataset not in datasets:
        raise ValueError(
            f"Unknown catalog dataset {dataset!r}; expected one of {sorted(datasets)}"
        )
    tables_data = datasets[dataset]["tables"]
    tables: list[Table] = []
    for table_data in tables_data:
        columns = tuple(
            Column(
                name=column_data["name"],
                kind=column_data["type"],
                ref=column_data.get("ref"),
            )
            for column_data in table_data.get("columns", [])
        )
        indexes = tuple(
            Index(
                name=index_data["name"],
                columns=tuple(index_data.get("columns", [])),
                unique=bool(index_data.get("unique", False)),
            )
            for index_data in table_data.get("indexes", [])
        )
        tables.append(Table(name=table_data["name"], columns=columns, indexes=indexes))
    return tables


def load_all_catalog_tables() -> list[Table]:
    """Load table definitions for every dataset (introspection/tests only).

    Runtime schema application always targets one dataset/store at a time
    (see ``_create_or_check_store``); this helper is for callers that want a
    full picture of the declared schema across both physical stores.
    """

    return load_catalog_tables("corpus_cache") + load_catalog_tables("corpus_state")


# --------------------------------------------------------------------------- #
# Create / migrate
# --------------------------------------------------------------------------- #


def create_catalog() -> dict[str, Any]:
    """Create or migrate both workspace stores; returns a combined report.

    If the current store is still a pre-split v10 monolith (entity tables
    present, ``user_version == 10``), runs the versioned, idempotent
    migration first: copies entity/review rows into the state store, records
    the migration, then drops the entity tables from the current store. Each
    step is safe to resume after an interruption -- see
    ``_migrate_v10_to_split_store``.
    """

    migration_report: dict[str, Any] | None = None
    if catalog_path().exists() and _is_legacy_v10_monolith(catalog_path()):
        migration_report = _migrate_v10_to_split_store()
        if migration_report["status"] == "failed":
            return {
                "status": "failed",
                "created": False,
                "error_kind": "migration_failed",
                "migration": migration_report,
            }

    current_report = _create_or_check_current()
    state_report = _create_or_check_state()
    overall = _combine_status(current_report, state_report)

    result: dict[str, Any] = {
        "status": overall,
        "created": bool(current_report.get("created")) or bool(state_report.get("created")),
        "current": current_report,
        "state": state_report,
    }
    if migration_report is not None:
        result["migration"] = migration_report
    if overall not in {"created", "current"}:
        result["error_kind"] = "catalog_reset_required"
        result["message"] = "Run catalog wipe before recreating a stale beta catalog."
    return result


def ensure_catalog() -> dict[str, Any]:
    """Create or validate both workspace stores before producer commands write.

    Cheap when both stores are already current: ``create_catalog()`` short-
    circuits to a read-only status check in that case.
    """

    return create_catalog()


def _combine_status(*reports: dict[str, Any]) -> str:
    for report in reports:
        if report["status"] not in {"created", "current"}:
            return report["status"]
    if any(report["status"] == "created" for report in reports):
        return "created"
    return "current"


def _create_or_check_store(
    *, path: Path, dataset: str, user_version: int, connection_factory: ConnectionFactory
) -> dict[str, Any]:
    before_exists = path.exists()
    if before_exists:
        status_before = _status_report(path, dataset, user_version, connection_factory)
        if status_before["status"] == "current":
            if status_before.get("journal_mode") != "wal":
                ensure_wal(path)
                status_before = _status_report(path, dataset, user_version, connection_factory)
            return {**status_before, "created": False}
        if dataset == "corpus_state" and status_before["status"] in {"stale", "incomplete"}:
            return _migrate_state_schema_forward(path, connection_factory, user_version)
        return {
            "status": "reset_required",
            "created": False,
            "error_kind": "catalog_reset_required",
            "catalog_status": status_before["status"],
            "message": "Run catalog wipe before recreating a stale beta catalog.",
        }

    path.parent.mkdir(parents=True, exist_ok=True)
    tables = load_catalog_tables(dataset)
    with connection_factory() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        before_version = _user_version(conn)
        if before_version > user_version:
            return {
                "status": "failed",
                "error_kind": "catalog_version_ahead",
                "sqlite_user_version": before_version,
                "expected_user_version": user_version,
            }
        _apply_schema(conn, tables, user_version=user_version, dataset=dataset)
        if dataset == "corpus_state":
            _apply_state_invariants(conn)
            conn.commit()
    ensure_wal(path)
    return {
        "status": "created",
        "created": True,
        "sqlite_user_version_before": before_version,
        "sqlite_user_version": user_version,
        "expected_tables": [table.name for table in tables],
        "table_count": len(tables),
        "journal_mode": journal_mode(path),
    }


def _migrate_state_schema_forward(
    path: Path, connection_factory: ConnectionFactory, target_version: int
) -> dict[str, Any]:
    """Additively migrate an existing, older-version state store in place.

    The state store's schema changes are purely additive (new tables/columns
    declared alongside existing ones in ``catalog.yaml``); it is never wiped
    and never reset. Applying the current schema is safe even against an
    older store because table/index creation is ``IF NOT EXISTS`` and no
    existing table is dropped or rewritten.
    """

    tables = load_catalog_tables("corpus_state")
    migration_id = f"state_schema_to_v{target_version}"
    started_at = _iso_now()
    with connection_factory() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        before_version = _user_version(conn)
        _apply_schema(conn, tables, user_version=target_version, dataset="corpus_state")
        _apply_state_invariants(conn)
        conn.execute(
            """
            INSERT INTO "schema_migrations"
            (migration_id, description, checksum, status, started_at, completed_at, detail_json)
            VALUES (?, ?, ?, 'completed', ?, ?, ?)
            ON CONFLICT(migration_id) DO UPDATE SET
                status = excluded.status,
                completed_at = excluded.completed_at
            """,
            (
                migration_id,
                f"Additively bring the durable state store schema from v{before_version} to v{target_version}.",
                hashlib.sha256(migration_id.encode("utf-8")).hexdigest()[:16],
                started_at,
                started_at,
                json.dumps({"from_version": before_version, "to_version": target_version}),
            ),
        )
        conn.commit()
    ensure_wal(path)
    status_after = _status_report(path, "corpus_state", target_version, connection_factory)
    return {**status_after, "created": False, "migrated": True}


def _create_or_check_current() -> dict[str, Any]:
    return _create_or_check_store(
        path=catalog_path(),
        dataset="corpus_cache",
        user_version=CATALOG_USER_VERSION,
        connection_factory=catalog_connection,
    )


def _create_or_check_state() -> dict[str, Any]:
    return _create_or_check_store(
        path=state_path(),
        dataset="corpus_state",
        user_version=STATE_USER_VERSION,
        connection_factory=state_connection,
    )


# --------------------------------------------------------------------------- #
# v10 -> split-store migration
# --------------------------------------------------------------------------- #


def _is_legacy_v10_monolith(path: Path) -> bool:
    """True if ``path`` is a pre-split catalog (entity tables, user_version 10)."""

    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return False
    try:
        if _user_version(conn) != LEGACY_CATALOG_USER_VERSION:
            return False
        return _table_exists(conn, "entities")
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _migrate_v10_to_split_store() -> dict[str, Any]:
    """Copy entity/review rows into state, verify, record, then drop from current.

    Each step is idempotent so an interrupted run can safely resume: state
    schema creation is ``CREATE TABLE IF NOT EXISTS``, row copy is
    ``INSERT OR IGNORE`` keyed by primary key, the migration record is an
    upsert, and dropping the current-store entity tables is
    ``DROP TABLE IF EXISTS``. Because the drop-and-bump-version step runs
    last, ``create_catalog()`` only invokes this function while the current
    store still looks like a v10 monolith -- once the drop succeeds, this
    function is not called again.
    """

    started_at = _iso_now()

    state_report = _create_or_check_state()
    if state_report["status"] not in {"created", "current"}:
        return {
            "status": "failed",
            "error_kind": "state_schema_unavailable",
            "state_report": state_report,
        }

    _record_migration(
        status="running", started_at=started_at, completed_at=None, detail=None
    )

    row_counts = _copy_entity_rows(catalog_path(), state_path())
    mismatches = {
        table: counts
        for table, counts in row_counts.items()
        if counts["source"] != counts["destination"]
    }
    if mismatches:
        _record_migration(
            status="failed",
            started_at=started_at,
            completed_at=_iso_now(),
            detail={"error": "row_count_mismatch", "row_counts": row_counts},
        )
        return {
            "status": "failed",
            "error_kind": "row_count_mismatch",
            "row_counts": row_counts,
        }

    # An unresolvable accepted link aborts migration rather than silently
    # pinning unverifiable current-at-migration evidence; an unresolvable
    # proposed/rejected link is reported and quarantined, never rewritten.
    unresolvable_accepted = _links_with_unresolvable_ref(
        catalog_path(), statuses={"accepted"}
    )
    if unresolvable_accepted:
        _record_migration(
            status="failed",
            started_at=started_at,
            completed_at=_iso_now(),
            detail={
                "error": "unresolvable_accepted_link",
                "unresolvable_links": unresolvable_accepted,
            },
        )
        return {
            "status": "failed",
            "error_kind": "unresolvable_accepted_link",
            "unresolvable_links": unresolvable_accepted,
            "message": (
                "One or more accepted entity_evidence_links reference evidence "
                "that no longer resolves; migration aborted rather than pinning "
                "unverifiable content. Resolve or re-review these links, then retry."
            ),
        }

    quarantined_links = _links_with_unresolvable_ref(
        catalog_path(), statuses={"proposed", "rejected", "deferred"}
    )

    completed_at = _iso_now()
    detail = {
        "row_counts": row_counts,
        "trust_note": MIGRATION_TRUST_NOTE,
        "quarantined_links": quarantined_links,
    }
    _record_migration(
        status="completed", started_at=started_at, completed_at=completed_at, detail=detail
    )

    _drop_entity_tables_and_bump_version(catalog_path())

    return {
        "status": "completed",
        "migration_id": MIGRATION_ID,
        "row_counts": row_counts,
        "trust_note": MIGRATION_TRUST_NOTE,
        "quarantined_links": quarantined_links,
    }


def _links_with_unresolvable_ref(source_path: Path, *, statuses: set[str]) -> list[dict[str, Any]]:
    """Return ``entity_evidence_links`` rows in ``statuses`` whose ref no longer resolves.

    Checked against the current store before it is touched by migration, so
    this reflects whether the v10 ref is even reachable today -- not whether
    it matches what a reviewer originally saw (that proof does not exist
    until Milestone 2 pins occurrences).
    """

    from even.references import resolve_ref

    conn = sqlite3.connect(source_path)
    conn.row_factory = sqlite3.Row
    try:
        if not _table_exists(conn, "entity_evidence_links"):
            return []
        rows = conn.execute(
            'SELECT link_id, entity_id, evidence_ref, link_status FROM "entity_evidence_links"'
        ).fetchall()
    finally:
        conn.close()

    unresolvable = []
    for row in rows:
        if row["link_status"] not in statuses:
            continue
        if row["evidence_ref"] and resolve_ref(row["evidence_ref"]) is not None:
            continue
        unresolvable.append(
            {
                "link_id": row["link_id"],
                "entity_id": row["entity_id"],
                "evidence_ref": row["evidence_ref"],
                "link_status": row["link_status"],
            }
        )
    return unresolvable


def _copy_entity_rows(source_path: Path, dest_path: Path) -> dict[str, dict[str, int]]:
    results: dict[str, dict[str, int]] = {}
    source_conn = sqlite3.connect(source_path)
    source_conn.row_factory = sqlite3.Row
    dest_conn = sqlite3.connect(dest_path)
    try:
        dest_conn.execute("PRAGMA foreign_keys = ON")
        for table in ENTITY_TABLE_NAMES:
            if not _table_exists(source_conn, table):
                results[table] = {"source": 0, "destination": _count(dest_conn, table)}
                continue
            rows = source_conn.execute(f'SELECT * FROM "{table}"').fetchall()
            for row in rows:
                columns = row.keys()
                column_list = ", ".join(f'"{column}"' for column in columns)
                placeholders = ", ".join("?" for _ in columns)
                dest_conn.execute(
                    f'INSERT OR IGNORE INTO "{table}" ({column_list}) VALUES ({placeholders})',
                    tuple(row[column] for column in columns),
                )
            dest_conn.commit()
            results[table] = {"source": len(rows), "destination": _count(dest_conn, table)}
    finally:
        source_conn.close()
        dest_conn.close()
    return results


def _record_migration(
    *, status: str, started_at: str, completed_at: str | None, detail: dict[str, Any] | None
) -> None:
    with state_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            """
            INSERT INTO "schema_migrations"
            (migration_id, description, checksum, status, started_at, completed_at, detail_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(migration_id) DO UPDATE SET
                description = excluded.description,
                checksum = excluded.checksum,
                status = excluded.status,
                started_at = excluded.started_at,
                completed_at = excluded.completed_at,
                detail_json = excluded.detail_json
            """,
            (
                MIGRATION_ID,
                MIGRATION_DESCRIPTION,
                _migration_checksum(),
                status,
                started_at,
                completed_at,
                json.dumps(detail, sort_keys=True) if detail is not None else None,
            ),
        )


def _migration_checksum() -> str:
    payload = json.dumps(
        {"migration_id": MIGRATION_ID, "entity_tables": ENTITY_TABLE_NAMES}, sort_keys=True
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _drop_entity_tables_and_bump_version(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        for table in ENTITY_TABLE_NAMES:
            conn.execute(f'DROP TABLE IF EXISTS "{table}"')
        conn.execute(f"PRAGMA user_version = {CATALOG_USER_VERSION}")
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Wipe
# --------------------------------------------------------------------------- #


def wipe_catalog(*, include_state: bool = False, force: bool = False) -> dict[str, Any]:
    """Delete the current, rebuildable catalog store.

    Durable state (``state/state.sqlite``) is never touched unless both
    ``include_state`` and ``force`` are set, per the Catalog Contract.
    """

    current_result = _wipe_store(catalog_path(), store_label="current")
    result: dict[str, Any] = {
        "status": current_result["status"],
        "existed": current_result["existed"],
        "message": current_result["message"],
        "current": current_result,
    }
    if not include_state:
        return result

    if not force:
        return {
            "status": "refused",
            "existed": current_result["existed"],
            "error_kind": "state_wipe_requires_force",
            "message": "Pass --force with --include-state to confirm destroying durable state.",
            "current": current_result,
        }

    accepted_row_counts = _entity_row_counts_if_present()
    state_result = _wipe_store(state_path(), store_label="state")
    result["state"] = state_result
    result["state_row_counts_destroyed"] = accepted_row_counts
    result["status"] = (
        "wiped" if (current_result["existed"] or state_result["existed"]) else "missing"
    )
    result["message"] = (
        "Workspace catalog and durable state were both removed."
        if state_result["existed"]
        else result["message"]
    )
    return result


def _wipe_store(path: Path, *, store_label: str) -> dict[str, Any]:
    existed = path.exists()
    if not existed:
        return {
            "status": "missing",
            "existed": False,
            "store": store_label,
            "path": str(path),
            "message": f"No {store_label} store existed.",
        }
    try:
        path.unlink()
    except (PermissionError, OSError) as exc:
        return {
            "status": "locked",
            "existed": True,
            "store": store_label,
            "path": str(path),
            "error_kind": "store_locked",
            "holder_category": "unknown",
            "message": (
                f"The {store_label} store is locked by another process and could not be "
                "deleted. Close any viewer or engine process holding it and retry."
            ),
            "redacted_detail": exc.__class__.__name__,
        }
    return {
        "status": "wiped",
        "existed": True,
        "store": store_label,
        "path": str(path),
        "message": f"{store_label.capitalize()} store was removed.",
    }


def _entity_row_counts_if_present() -> dict[str, int] | None:
    if not state_path().exists():
        return None
    try:
        with state_connection(read_only=True) as conn:
            return {
                table: _count(conn, table)
                for table in ENTITY_TABLE_NAMES
                if _table_exists(conn, table)
            }
    except sqlite3.Error:
        return None


# --------------------------------------------------------------------------- #
# Backup / restore
# --------------------------------------------------------------------------- #


def backup_state(output_path: Path, *, force: bool = False) -> dict[str, Any]:
    """Back up the durable state store to ``output_path`` via SQLite's backup API.

    ``sqlite3.Connection.backup()`` takes its own internally consistent
    snapshot of the source as of the call, so no explicit outer transaction is
    needed here -- wrapping it in one deadlocks the backup step against its
    own connection's held lock. Copies only ``state/state.sqlite`` -- never
    the current catalog, FTS, vector, image, or routing files. Refuses to
    overwrite an existing output unless ``force`` is set.
    """

    source_path = state_path()
    if not source_path.exists():
        return {
            "status": "failed",
            "error_kind": "state_missing",
            "message": "No durable state store exists to back up.",
        }

    output_path = Path(output_path)
    if output_path.exists() and not force:
        return {
            "status": "refused",
            "error_kind": "output_exists",
            "output_path": str(output_path),
            "message": "Backup output already exists; pass --force to overwrite.",
        }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()

    source_conn = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    try:
        dest_conn = sqlite3.connect(output_path)
        try:
            source_conn.backup(dest_conn)
        finally:
            dest_conn.close()
    except (sqlite3.Error, OSError) as exc:
        return {
            "status": "failed",
            "error_kind": "backup_failed",
            "redacted_detail": exc.__class__.__name__,
        }
    finally:
        source_conn.close()

    return {
        "status": "ok",
        "output_path": str(output_path),
        "source_path": str(source_path),
        "bytes": output_path.stat().st_size,
        "message": "Durable state was backed up.",
    }


def restore_state(backup_path: Path, *, force: bool = False) -> dict[str, Any]:
    """Restore the durable state store from a backup file via SQLite's backup API.

    Validates the backup's schema/integrity first. Requires ``force``, since
    this overwrites live state. If a state store already exists, it is
    renamed to a timestamped recovery copy rather than deleted, before the
    restore runs. Restoring against a mismatched current catalog is allowed
    and safe: unresolved/orphaned current refs are reported by the
    post-restore integrity check, never rewritten.
    """

    backup_path = Path(backup_path)
    if not backup_path.exists():
        return {
            "status": "failed",
            "error_kind": "backup_not_found",
            "backup_path": str(backup_path),
        }
    if not force:
        return {
            "status": "refused",
            "error_kind": "restore_requires_force",
            "message": "Pass --force to confirm restoring over the current durable state.",
        }

    validation = _validate_state_backup(backup_path)
    if validation["status"] != "ok":
        return validation

    target_path = state_path()
    recovery_copy_path: Path | None = None
    if target_path.exists():
        timestamp = _iso_now().replace(":", "").replace("-", "")
        recovery_copy_path = target_path.with_name(
            f"{target_path.stem}.pre-restore-{timestamp}{target_path.suffix}"
        )
        try:
            target_path.replace(recovery_copy_path)
        except (PermissionError, OSError) as exc:
            return {
                "status": "locked",
                "error_kind": "store_locked",
                "store": "state",
                "path": str(target_path),
                "holder_category": "unknown",
                "message": (
                    "The state store is locked by another process; close any "
                    "viewer/engine handle holding it and retry."
                ),
                "redacted_detail": exc.__class__.__name__,
            }

    target_path.parent.mkdir(parents=True, exist_ok=True)
    backup_conn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    try:
        dest_conn = sqlite3.connect(target_path)
        try:
            backup_conn.backup(dest_conn)
        finally:
            dest_conn.close()
    finally:
        backup_conn.close()

    ensure_wal(target_path)
    integrity = _cross_store_integrity_check()

    return {
        "status": "ok",
        "restored_from": str(backup_path),
        "state_path": str(target_path),
        "recovery_copy_path": str(recovery_copy_path) if recovery_copy_path else None,
        "integrity": integrity,
        "message": "Durable state was restored from backup.",
    }


def _validate_state_backup(backup_path: Path) -> dict[str, Any]:
    try:
        conn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return {
            "status": "failed",
            "error_kind": "backup_unreadable",
            "redacted_detail": exc.__class__.__name__,
        }
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            return {
                "status": "failed",
                "error_kind": "backup_integrity_failed",
                "detail": str(integrity),
            }
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        missing = [table for table in ENTITY_TABLE_NAMES if table not in tables]
        if missing:
            return {
                "status": "failed",
                "error_kind": "backup_schema_mismatch",
                "missing_tables": missing,
            }
        return {"status": "ok"}
    except sqlite3.Error as exc:
        return {
            "status": "failed",
            "error_kind": "backup_unreadable",
            "redacted_detail": exc.__class__.__name__,
        }
    finally:
        conn.close()


def _cross_store_integrity_check() -> dict[str, Any]:
    """Report entity_evidence_links whose evidence_ref no longer resolves.

    Restoring state against a mismatched current catalog is allowed and safe;
    unresolved/orphaned current refs are reported here, never rewritten.
    """

    from even.references import resolve_ref

    if not state_path().exists():
        return {"status": "skipped", "reason": "state_missing"}
    with state_connection(read_only=True) as conn:
        refs = [
            row["evidence_ref"]
            for row in conn.execute(
                'SELECT evidence_ref FROM "entity_evidence_links" WHERE evidence_ref IS NOT NULL'
            ).fetchall()
        ]
    unresolved = [ref for ref in refs if resolve_ref(ref) is None]
    return {
        "status": "ok",
        "links_checked": len(refs),
        "unresolved_refs": unresolved[:50],
        "unresolved_count": len(unresolved),
    }


# --------------------------------------------------------------------------- #
# Status
# --------------------------------------------------------------------------- #


def catalog_status_report() -> dict[str, Any]:
    """Return structured status for the current, rebuildable catalog store."""

    return _status_report(catalog_path(), "corpus_cache", CATALOG_USER_VERSION, catalog_connection)


def state_status_report() -> dict[str, Any]:
    """Return structured status for the durable state store.

    Includes occurrence retention/collectibility counts (OP-014) when the
    ledger tables are present, so state growth is visible from day one.
    """

    report = _status_report(state_path(), "corpus_state", STATE_USER_VERSION, state_connection)
    if report["status"] in {"current"} and "evidence_occurrences" not in report.get(
        "missing_tables", []
    ):
        from even.ledger import occurrence_collectibility_report

        report["occurrences"] = occurrence_collectibility_report()
    return report


def workspace_status_report() -> dict[str, Any]:
    """Return a combined status report for both stores (``catalog status``)."""

    current = catalog_status_report()
    state = state_status_report()
    return {
        "status": _combine_status(current, state),
        "current": current,
        "state": state,
    }


def _status_report(
    path: Path, dataset: str, expected_user_version: int, connection_factory: ConnectionFactory
) -> dict[str, Any]:
    tables = load_catalog_tables(dataset)
    expected_table_names = [table.name for table in tables]
    if not path.exists():
        return {
            "status": "missing",
            "exists": False,
            "sqlite_user_version": None,
            "expected_user_version": expected_user_version,
            "expected_tables": expected_table_names,
            "missing_tables": expected_table_names,
            "table_count": 0,
            "row_counts": {},
        }

    try:
        with connection_factory(read_only=True) as conn:
            current_tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            user_version = _user_version(conn)
            row_counts = {
                table_name: conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0]
                for table_name in expected_table_names
                if table_name in current_tables
            }
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    except sqlite3.Error as exc:
        return {
            "status": "error",
            "exists": True,
            "error_kind": "sqlite_error",
            "redacted_detail": str(exc),
        }

    missing_tables = [
        table_name for table_name in expected_table_names if table_name not in current_tables
    ]
    extra_tables = sorted(current_tables - set(expected_table_names))
    if user_version > expected_user_version:
        status = "ahead"
    elif missing_tables:
        status = "incomplete"
    elif user_version < expected_user_version:
        status = "stale"
    else:
        status = "current"

    return {
        "status": status,
        "exists": True,
        "sqlite_user_version": user_version,
        "expected_user_version": expected_user_version,
        "expected_tables": expected_table_names,
        "missing_tables": missing_tables,
        "extra_tables": extra_tables,
        "table_count": len(current_tables),
        "row_counts": row_counts,
        "journal_mode": str(mode),
    }


# --------------------------------------------------------------------------- #
# Schema application helpers
# --------------------------------------------------------------------------- #


def _apply_schema(
    conn: sqlite3.Connection, tables: list[Table], *, user_version: int, dataset: str
) -> None:
    for table in tables:
        conn.execute(_create_table_sql(table, dataset=dataset))
    for table in tables:
        for index in table.indexes:
            conn.execute(_create_index_sql(table.name, index))
    conn.execute(f"PRAGMA user_version = {user_version}")
    conn.commit()


def _apply_state_invariants(conn: sqlite3.Connection) -> None:
    """Create triggers rejecting UPDATE/DELETE on append/insert-only state tables.

    ``source_revisions`` and ``evidence_occurrences`` rows are immutable once
    inserted, per the Database Invariants and occurrence-ID rules in
    plan.md/spec.md. ``IF NOT EXISTS`` keeps this idempotent across repeated
    schema application and the additive forward migration.
    """

    for table in STATE_INVARIANT_TABLES:
        for verb in ("UPDATE", "DELETE"):
            conn.execute(
                f"""
                CREATE TRIGGER IF NOT EXISTS "trg_{table}_no_{verb.lower()}"
                BEFORE {verb} ON "{table}"
                BEGIN
                    SELECT RAISE(ABORT, '{table} rows are immutable');
                END
                """
            )


def _create_table_sql(table: Table, *, dataset: str) -> str:
    column_sql = ", ".join(_column_sql(column, dataset=dataset) for column in table.columns)
    return f'CREATE TABLE IF NOT EXISTS "{table.name}" ({column_sql})'


def _column_sql(column: Column, *, dataset: str) -> str:
    sql_type = _sqlite_type(column.kind)
    parts = [f'"{column.name}"', sql_type]
    if column.ref:
        ref_dataset, ref_table, ref_column = _parse_ref(column.ref)
        if ref_dataset == dataset and ref_table and ref_column:
            # A `REFERENCES` clause only works within the same physical file.
            # A ref into the other dataset is informational only here; it is
            # validated by the runtime and integrity checks instead, since
            # SQLite cannot enforce foreign keys across database files.
            parts.append(f'REFERENCES "{ref_table}"("{ref_column}")')
    return " ".join(parts)


def _create_index_sql(table_name: str, index: Index) -> str:
    unique = "UNIQUE " if index.unique else ""
    columns = ", ".join(f'"{column}"' for column in index.columns)
    return (
        f'CREATE {unique}INDEX IF NOT EXISTS "{index.name}" '
        f'ON "{table_name}" ({columns})'
    )


def _sqlite_type(kind: str) -> str:
    normalized = kind.lower()
    if normalized in {"text", "enum", "timestamp", "json"}:
        return "TEXT"
    if normalized == "integer":
        return "INTEGER"
    if normalized == "real":
        return "REAL"
    if normalized == "blob":
        return "BLOB"
    return "TEXT"


def _parse_ref(ref: str) -> tuple[str | None, str | None, str | None]:
    match = re.fullmatch(r"([^.]+)\.([^.]+)\.([^.]+)", ref)
    if not match:
        return None, None, None
    return match.group(1), match.group(2), match.group(3)


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table_name,)
    ).fetchone()
    return row is not None


def _count(conn: sqlite3.Connection, table_name: str) -> int:
    return conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0]


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
