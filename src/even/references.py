"""Catalog reference helpers.

Implements the Reference Contract from
``specifications/corpus-cache-cli/spec.md``: a reference to an evidence row is
the catalog coordinate ``<dataset>.<table>.<row_id>``. The dataset segment
selects the physical store -- ``corpus_cache`` routes to
``catalog/catalog.sqlite``, ``corpus_state`` routes to ``state/state.sqlite``.
Search hits and result payloads expose this string so upper layers can store
it as a plain ``ref:`` column without copying lower rows. Kind, locator, and
provenance stay as columns on the referenced row and are resolved by reading
it.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from even.catalog import load_catalog_tables
from even.db import catalog_connection, state_connection

# Public dataset name for current-catalog refs (e.g. document_objects,
# media_assets), shared with catalog.yaml. `evidence_ref()` always builds a
# `corpus_cache` ref today, since it is only ever called for current-catalog
# evidence rows.
DATASET = "corpus_cache"

_DATASET_CONNECTIONS = {
    "corpus_cache": catalog_connection,
    "corpus_state": state_connection,
}

_REF_PATTERN = re.compile(r"([^.]+)\.([^.]+)\.([^.]+)")


def evidence_ref(table: str, row_id: str, *, dataset: str = DATASET) -> str:
    """Return the ``<dataset>.<table>.<row_id>`` reference for a catalog row.

    Defaults to ``corpus_cache`` (current-catalog rows); pass
    ``dataset="corpus_state"`` for durable rows such as
    ``evidence_occurrences``.
    """

    return f"{dataset}.{table}.{row_id}"


def parse_ref(ref: str) -> tuple[str, str, str] | None:
    """Split a ``dataset.table.row_id`` reference, or ``None`` if malformed."""

    match = _REF_PATTERN.fullmatch(ref)
    if not match:
        return None
    return match.group(1), match.group(2), match.group(3)


def resolve_ref(ref: str) -> dict[str, Any] | None:
    """Resolve a reference to its row, per the Reference Contract.

    The dataset segment routes to the matching physical store
    (``corpus_cache`` or ``corpus_state``). Reads the live row so kind,
    locator, and provenance columns reflect current state rather than a stale
    copy. Returns ``None`` when the reference is malformed, points at an
    unknown dataset/table, the store does not exist yet, or the row is gone.
    """

    parsed = parse_ref(ref)
    if parsed is None:
        return None
    dataset, table, row_id = parsed
    connection_factory = _DATASET_CONNECTIONS.get(dataset)
    if connection_factory is None:
        return None
    tables = {t.name: t for t in load_catalog_tables(dataset)}
    target = tables.get(table)
    if target is None:
        return None
    pk_column = _primary_key_column(target)
    if pk_column is None:
        return None
    try:
        with connection_factory(read_only=True) as conn:
            row = conn.execute(
                f'SELECT * FROM "{table}" WHERE "{pk_column}" = ?', (row_id,)
            ).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row is not None else None


def _primary_key_column(table: Any) -> str | None:
    for index in table.indexes:
        if index.name == f"pk_{table.name}" and index.unique and index.columns:
            return index.columns[0]
    return None


def attach_hit_refs(payload: dict[str, Any]) -> dict[str, Any]:
    """Add ``ref`` and ``logical_ref`` to every hit in a search result payload.

    ``logical_ref`` is always the current-catalog logical coordinate
    (``corpus_cache.document_objects.<object_id>`` or
    ``corpus_cache.media_assets.<asset_id>``). ``ref`` is promoted to the
    pinned exact ``corpus_state.evidence_occurrences.<occurrence_id>``
    coordinate when the logical row already has one (see Milestone 2's
    occurrence ledger); otherwise it falls back to the logical ref, matching
    pre-Milestone-2 behavior. Hits with neither an object id nor an asset id
    get null refs rather than a fabricated one. Mutates and returns the
    payload.
    """

    for hit in payload.get("hits", []):
        logical_ref = hit.get("ref")
        if not logical_ref:
            object_id = hit.get("object_id")
            logical_ref = evidence_ref("document_objects", object_id) if object_id else None
        hit["logical_ref"] = logical_ref
        hit["ref"] = _promoted_ref(logical_ref) if logical_ref else None
    return payload


def _promoted_ref(logical_ref: str) -> str:
    """Return the pinned occurrence ref for ``logical_ref``, or ``logical_ref`` unchanged."""

    row = resolve_ref(logical_ref)
    occurrence_id = row.get("occurrence_id") if row else None
    if not occurrence_id:
        return logical_ref
    return evidence_ref("evidence_occurrences", occurrence_id, dataset="corpus_state")
