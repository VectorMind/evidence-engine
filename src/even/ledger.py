"""Durable evidence ledger: source revisions, activities, and occurrences.

Implements the Target Data Contract's durable-state tables from
``plans/2026-07/10-engine-improvements/plan.md`` (Milestone 2): immutable
``source_revisions`` and ``evidence_occurrences``, append-only
``activity_occurrences`` output edges, and ``provenance_activities`` runs.

Producers (``even.parse``, ``even.media``) call this module to register a
source revision, start an activity, record the occurrence(s) it produces, and
complete the activity -- all against the durable ``state_connection()`` --
before writing their idempotent current-catalog mapping. This is the
"durable-first, then idempotent current mapping" half of the dual-store write
contract; the caller's own catalog-store write is the other half.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from typing import Any
import uuid


def register_source_revision(
    conn: sqlite3.Connection,
    *,
    source_item_id: str,
    source_sha256: str,
    size_bytes: int | None,
    source_mtime: str | None,
    source_locator: str | None,
    now: str,
) -> str:
    """Idempotently register an observed (source_item_id, source_sha256) revision."""

    revision_id = _stable_id("rev", source_item_id, source_sha256)
    conn.execute(
        """
        INSERT OR IGNORE INTO "source_revisions"
        (revision_id, source_item_id, source_sha256, size_bytes, source_mtime,
         source_locator, first_observed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (revision_id, source_item_id, source_sha256, size_bytes, source_mtime, source_locator, now),
    )
    return revision_id


def start_activity(
    conn: sqlite3.Connection,
    *,
    activity_kind: str,
    producer: str,
    producer_version: str | None,
    profile: str | None,
    config_hash: str | None,
    now: str,
) -> str:
    """Insert a running ``provenance_activities`` row and return its ID."""

    activity_id = f"act_{uuid.uuid4().hex}"
    conn.execute(
        """
        INSERT INTO "provenance_activities"
        (activity_id, activity_kind, producer, producer_version, profile,
         config_hash, started_at, completed_at, status, error_kind)
        VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'running', NULL)
        """,
        (activity_id, activity_kind, producer, producer_version, profile, config_hash, now),
    )
    return activity_id


def complete_activity(
    conn: sqlite3.Connection,
    activity_id: str,
    *,
    status: str,
    now: str,
    error_kind: str | None = None,
) -> None:
    """Mark an activity completed/failed. The only permitted lifecycle update."""

    conn.execute(
        """
        UPDATE "provenance_activities"
        SET status = ?, completed_at = ?, error_kind = ?
        WHERE activity_id = ?
        """,
        (status, now, error_kind, activity_id),
    )


def occurrence_id(
    *,
    revision_id: str,
    producer: str,
    producer_version: str | None,
    profile: str | None,
    config_hash: str | None,
    producer_object_key: str,
    object_type: str,
    content_sha256: str,
) -> str:
    """Derive the canonical occurrence ID from exactly the fixed identity tuple.

    Excludes the activity instance ID and timestamps, so an identical
    (revision, producer, profile, config, object, content) tuple always
    dedupes to the same occurrence across separate activity runs. Canonical
    encoding is a compact, non-ASCII-escaping JSON array in field order; the
    public ID is ``evo_`` plus the full lowercase SHA-256 hex digest of those
    bytes. ``None`` and ``""`` are distinct JSON values (``null`` vs ``""``).
    """

    fields = [
        revision_id,
        producer,
        producer_version,
        profile,
        config_hash,
        producer_object_key,
        object_type,
        content_sha256,
    ]
    encoded = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return f"evo_{digest}"


def record_occurrence(
    conn: sqlite3.Connection,
    *,
    activity_id: str,
    revision_id: str,
    evidence_kind: str,
    logical_id: str,
    producer: str,
    producer_version: str | None,
    profile: str | None,
    config_hash: str | None,
    producer_object_key: str,
    object_type: str,
    content_text: str | None,
    content_sha256: str,
    locator_json: str | None,
    attrs_json: str | None,
    now: str,
) -> dict[str, Any]:
    """Record an occurrence, deduplicating by content-addressed ID.

    On first write, inserts the immutable ``evidence_occurrences`` row with
    ``first_activity_id`` set to this activity. On a later identical write
    (same derivation tuple), the existing row is left untouched -- only a new
    ``activity_occurrences`` output edge is appended, per first-writer-wins.
    """

    occ_id = occurrence_id(
        revision_id=revision_id,
        producer=producer,
        producer_version=producer_version,
        profile=profile,
        config_hash=config_hash,
        producer_object_key=producer_object_key,
        object_type=object_type,
        content_sha256=content_sha256,
    )
    existing = conn.execute(
        'SELECT occurrence_id FROM "evidence_occurrences" WHERE occurrence_id = ?', (occ_id,)
    ).fetchone()
    created = existing is None
    if created:
        conn.execute(
            """
            INSERT INTO "evidence_occurrences"
            (occurrence_id, revision_id, first_activity_id, evidence_kind,
             logical_id, producer_object_key, object_type, content_text,
             content_sha256, locator_json, attrs_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                occ_id,
                revision_id,
                activity_id,
                evidence_kind,
                logical_id,
                producer_object_key,
                object_type,
                content_text,
                content_sha256,
                locator_json,
                attrs_json,
                now,
            ),
        )

    edge_id = _stable_id("edge", activity_id, occ_id)
    conn.execute(
        """
        INSERT OR IGNORE INTO "activity_occurrences"
        (edge_id, activity_id, occurrence_id, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (edge_id, activity_id, occ_id, now),
    )
    return {"occurrence_id": occ_id, "created": created}


def occurrence_collectibility_report() -> dict[str, Any]:
    """Report total/referenced/current/collectible/orphan-source occurrence counts and bytes.

    An occurrence is collectible only when no Layer-4 row references it (via
    ``entity_evidence_links.evidence_ref``) and no current logical object
    (``document_objects``/``media_assets``) maps to it as its
    ``occurrence_id``. No deletion happens here -- this is diagnostics only,
    per OP-014; actual deletion is deferred to a separately reviewed GC
    design. "Orphan-source" occurrences are ones whose ``source_revisions``
    row exists but whose logical current row is entirely gone (neither a
    current mapping nor evidence of it ever existing beyond this occurrence).
    """

    from even.db import catalog_connection, state_connection

    with state_connection(read_only=True) as conn:
        total = conn.execute('SELECT COUNT(*) FROM "evidence_occurrences"').fetchone()[0]
        total_bytes = conn.execute(
            'SELECT COALESCE(SUM(LENGTH(content_text)), 0) FROM "evidence_occurrences"'
        ).fetchone()[0]
        referenced_ids = {
            row[0]
            for row in conn.execute(
                """
                SELECT DISTINCT SUBSTR(evidence_ref, LENGTH('corpus_state.evidence_occurrences.') + 1)
                FROM "entity_evidence_links"
                WHERE evidence_ref LIKE 'corpus_state.evidence_occurrences.%'
                """
            ).fetchall()
        }
        all_occurrence_rows = conn.execute(
            'SELECT occurrence_id, logical_id, evidence_kind FROM "evidence_occurrences"'
        ).fetchall()

    current_ids: set[str] = set()
    try:
        with catalog_connection(read_only=True) as conn:
            current_ids |= {
                row[0]
                for row in conn.execute(
                    'SELECT occurrence_id FROM "document_objects" WHERE occurrence_id IS NOT NULL'
                ).fetchall()
            }
            current_ids |= {
                row[0]
                for row in conn.execute(
                    'SELECT occurrence_id FROM "media_assets" WHERE occurrence_id IS NOT NULL'
                ).fetchall()
            }
    except sqlite3.Error:
        pass

    referenced_count = 0
    current_count = 0
    collectible_count = 0
    for row in all_occurrence_rows:
        occ_id = row["occurrence_id"]
        is_referenced = occ_id in referenced_ids
        is_current = occ_id in current_ids
        if is_referenced:
            referenced_count += 1
        if is_current:
            current_count += 1
        if not is_referenced and not is_current:
            collectible_count += 1

    return {
        "total_occurrences": total,
        "total_content_bytes": int(total_bytes),
        "referenced_occurrences": referenced_count,
        "current_occurrences": current_count,
        "collectible_occurrences": collectible_count,
    }


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:32]
    return f"{prefix}_{digest}"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")
