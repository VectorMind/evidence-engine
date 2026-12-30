"""Generic Layer-4 entity runtime.

CRUD and review helpers over the durable ``corpus_state`` tables from
``catalog.yaml``: ``entities``, ``entity_aliases``, ``entity_evidence_links``,
and ``review_tasks``. Every write goes through this module; the CLI layer
never runs ad hoc SQL. Links store ``ref: corpus_cache.<table>.<row_id>``
strings only, per the Reference Contract in
``specifications/corpus-cache-cli/spec.md`` -- never a copy of the referenced
row. Producers are humans and the search-assisted ``find_entity_evidence``
bridge; model-driven proposal pipelines are out of scope here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from typing import Any
import uuid

from even.catalog import ensure_catalog
from even.db import state_connection
from even.references import attach_hit_refs, evidence_ref, resolve_ref

ENTITY_KINDS = (
    "person",
    "organization",
    "place",
    "event",
    "object",
    "document",
    "account",
    "concept",
    "collection",
    "unknown",
    "other",
)
ENTITY_STATUSES = ("proposed", "active", "merged", "rejected", "archived")
REVIEW_STATUSES = ("unreviewed", "accepted", "rejected", "deferred")
ALIAS_KINDS = ("name", "label", "identifier", "handle", "filename_hint", "abbreviation", "other")
LINK_ROLES = (
    "mention",
    "identifier",
    "visual_match",
    "location",
    "source",
    "support",
    "contradiction",
    "context",
    "other",
)
LINK_STATUSES = ("proposed", "accepted", "rejected", "deferred")

_REVIEW_DECISIONS = {"accept": "accepted", "reject": "rejected", "defer": "deferred"}

# Maps a target id's prefix to the table/primary-key/status column that
# `review_target` updates. Only covers rows this module writes.
_REVIEW_TARGETS: dict[str, tuple[str, str, str]] = {
    "ent": ("entities", "entity_id", "review_status"),
    "alias": ("entity_aliases", "alias_id", "review_status"),
    "link": ("entity_evidence_links", "link_id", "link_status"),
    "task": ("review_tasks", "task_id", "task_status"),
}
# Only these tables carry an `updated_at` column to refresh on review.
_TABLES_WITH_UPDATED_AT = {"entities", "review_tasks"}


@dataclass(frozen=True)
class AddEntityOptions:
    kind: str
    description: str | None = None
    status: str = "proposed"
    producer: str = "human"


@dataclass(frozen=True)
class ListEntitiesOptions:
    kind: str | None = None
    status: str | None = None
    review_status: str | None = None
    limit: int = 100


@dataclass(frozen=True)
class AddAliasOptions:
    kind: str = "name"
    language: str | None = None
    evidence_ref: str | None = None


@dataclass(frozen=True)
class AddLinkOptions:
    role: str = "mention"
    status: str = "proposed"
    confidence: float | None = None
    producer: str = "human"


@dataclass(frozen=True)
class FindEntityEvidenceOptions:
    limit: int = 30
    budget: str = "mid"
    image_paths: tuple[str, ...] = field(default_factory=tuple)
    propose: bool = False
    role: str = "mention"


def add_entity(name: str, options: AddEntityOptions) -> dict[str, Any]:
    """Create a new entity row. Always inserts a new row; never dedupes."""

    if options.kind not in ENTITY_KINDS:
        return _invalid("entity_kind", options.kind, ENTITY_KINDS)
    if options.status not in ENTITY_STATUSES:
        return _invalid("entity_status", options.status, ENTITY_STATUSES)

    catalog_state = ensure_catalog()
    if catalog_state["status"] not in {"created", "current"}:
        return _catalog_not_ready(catalog_state)

    now = _iso(_utc_now())
    entity_id = _new_id("ent")
    with state_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            """
            INSERT INTO "entities"
            (entity_id, entity_kind, canonical_name, description, entity_status,
             review_status, confidence, producer, created_at, updated_at, attrs_json)
            VALUES (?, ?, ?, ?, ?, 'unreviewed', NULL, ?, ?, ?, NULL)
            """,
            (
                entity_id,
                options.kind,
                name,
                options.description,
                options.status,
                options.producer,
                now,
                now,
            ),
        )
    return {"status": "ok", "entity_id": entity_id, "entity": _fetch_entity(entity_id)}


def list_entities(options: ListEntitiesOptions) -> dict[str, Any]:
    """List entities, optionally filtered by kind, lifecycle, or review state."""

    catalog_state = ensure_catalog()
    if catalog_state["status"] not in {"created", "current"}:
        return _catalog_not_ready(catalog_state)

    clauses = []
    params: list[Any] = []
    if options.kind is not None:
        clauses.append("entity_kind = ?")
        params.append(options.kind)
    if options.status is not None:
        clauses.append("entity_status = ?")
        params.append(options.status)
    if options.review_status is not None:
        clauses.append("review_status = ?")
        params.append(options.review_status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    limit = max(1, int(options.limit or 100))
    sql = f'SELECT * FROM "entities" {where} ORDER BY created_at DESC LIMIT ?'
    params.append(limit)

    with state_connection(read_only=True) as conn:
        rows = conn.execute(sql, params).fetchall()
    entities = [dict(row) for row in rows]
    return {
        "status": "ok",
        "entities": entities,
        "counts": {"entities_returned": len(entities)},
    }


def show_entity(entity_id: str) -> dict[str, Any]:
    """Return one entity hydrated with its aliases, links, relationships, and tasks.

    Linked/aliased evidence references are resolved by reading the referenced
    row, per the Reference Contract -- never a stored copy.
    """

    catalog_state = ensure_catalog()
    if catalog_state["status"] not in {"created", "current"}:
        return _catalog_not_ready(catalog_state)

    entity = _fetch_entity(entity_id)
    if entity is None:
        return {"status": "not_found", "error_kind": "entity_not_found", "entity_id": entity_id}

    with state_connection(read_only=True) as conn:
        aliases = [
            dict(row)
            for row in conn.execute(
                'SELECT * FROM "entity_aliases" WHERE entity_id = ? ORDER BY alias_id',
                (entity_id,),
            ).fetchall()
        ]
        links = [
            dict(row)
            for row in conn.execute(
                'SELECT * FROM "entity_evidence_links" WHERE entity_id = ? ORDER BY created_at',
                (entity_id,),
            ).fetchall()
        ]
        classifications = [
            dict(row)
            for row in conn.execute(
                'SELECT * FROM "entity_classifications" WHERE entity_id = ? ORDER BY classification_id',
                (entity_id,),
            ).fetchall()
        ]
        attributes = [
            dict(row)
            for row in conn.execute(
                'SELECT * FROM "entity_attributes" WHERE entity_id = ? ORDER BY attribute_id',
                (entity_id,),
            ).fetchall()
        ]
        relationships = [
            dict(row)
            for row in conn.execute(
                """
                SELECT * FROM "entity_relationships"
                WHERE subject_entity_id = ? OR object_entity_id = ?
                ORDER BY relationship_id
                """,
                (entity_id, entity_id),
            ).fetchall()
        ]
        tasks = [
            dict(row)
            for row in conn.execute(
                'SELECT * FROM "review_tasks" WHERE entity_id = ? ORDER BY created_at',
                (entity_id,),
            ).fetchall()
        ]

    for link in links:
        link["evidence"] = resolve_ref(link["evidence_ref"]) if link.get("evidence_ref") else None
        _attach_logical_ref_status(link)
    for alias in aliases:
        alias["evidence"] = resolve_ref(alias["evidence_ref"]) if alias.get("evidence_ref") else None

    return {
        "status": "ok",
        "entity": entity,
        "aliases": aliases,
        "links": links,
        "classifications": classifications,
        "attributes": attributes,
        "relationships": relationships,
        "review_tasks": tasks,
    }


def add_alias(entity_id: str, alias_text: str, options: AddAliasOptions) -> dict[str, Any]:
    """Add an alternate name/label/identifier to an existing entity."""

    if options.kind not in ALIAS_KINDS:
        return _invalid("alias_kind", options.kind, ALIAS_KINDS)

    catalog_state = ensure_catalog()
    if catalog_state["status"] not in {"created", "current"}:
        return _catalog_not_ready(catalog_state)

    if _fetch_entity(entity_id) is None:
        return {"status": "not_found", "error_kind": "entity_not_found", "entity_id": entity_id}

    if options.evidence_ref is not None and resolve_ref(options.evidence_ref) is None:
        return {
            "status": "failed",
            "error_kind": "evidence_ref_not_found",
            "evidence_ref": options.evidence_ref,
            "message": "The referenced evidence row could not be resolved.",
        }

    alias_id = _new_id("alias")
    with state_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            """
            INSERT INTO "entity_aliases"
            (alias_id, entity_id, alias_text, normalized_alias, alias_kind,
             language, review_status, evidence_ref, attrs_json)
            VALUES (?, ?, ?, ?, ?, ?, 'unreviewed', ?, NULL)
            """,
            (
                alias_id,
                entity_id,
                alias_text,
                alias_text.strip().lower(),
                options.kind,
                options.language,
                options.evidence_ref,
            ),
        )
    return {"status": "ok", "alias_id": alias_id}


def add_link(entity_id: str, ref: str, options: AddLinkOptions) -> dict[str, Any]:
    """Bind an entity to an evidence row by its ``corpus_cache.<table>.<row_id>`` ref.

    The ref must resolve to a current catalog row; this module never links to
    a dangling reference. Per the pin-at-write rule (OP-003), a ``ref`` that
    resolves to a row carrying a pinned ``occurrence_id`` is stored as the
    exact ``corpus_state.evidence_occurrences.<occurrence_id>`` coordinate --
    the original input is kept alongside as ``logical_ref`` so the current
    row can still be read explicitly later. A ref with no pinnable occurrence
    (e.g. a row from before Milestone 2) is stored as-is, with no
    ``logical_ref``. No evidence is copied -- only ref strings are stored.
    """

    if options.role not in LINK_ROLES:
        return _invalid("link_role", options.role, LINK_ROLES)
    if options.status not in LINK_STATUSES:
        return _invalid("link_status", options.status, LINK_STATUSES)

    catalog_state = ensure_catalog()
    if catalog_state["status"] not in {"created", "current"}:
        return _catalog_not_ready(catalog_state)

    if _fetch_entity(entity_id) is None:
        return {"status": "not_found", "error_kind": "entity_not_found", "entity_id": entity_id}

    resolved = resolve_ref(ref)
    if resolved is None:
        return {
            "status": "failed",
            "error_kind": "evidence_ref_not_found",
            "evidence_ref": ref,
            "message": "The referenced evidence row could not be resolved.",
        }

    pinned_occurrence_id = resolved.get("occurrence_id")
    if pinned_occurrence_id:
        evidence_ref_value = evidence_ref("evidence_occurrences", pinned_occurrence_id, dataset="corpus_state")
        logical_ref_value = ref
    else:
        evidence_ref_value = ref
        logical_ref_value = None

    now = _iso(_utc_now())
    link_id = _new_id("link")
    with state_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            """
            INSERT INTO "entity_evidence_links"
            (link_id, entity_id, evidence_ref, logical_ref, link_role,
             link_status, confidence, producer, created_at, attrs_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                link_id,
                entity_id,
                evidence_ref_value,
                logical_ref_value,
                options.role,
                options.status,
                options.confidence,
                options.producer,
                now,
            ),
        )
    return {
        "status": "ok",
        "link_id": link_id,
        "evidence_ref": evidence_ref_value,
        "logical_ref": logical_ref_value,
    }


def review_target(target_id: str, decision: str) -> dict[str, Any]:
    """Record accept/reject/defer on an entity, alias, link, or review task.

    Never mutates the Layer-2/3 evidence a link or task points at -- only the
    review-state column on the Layer-4 row itself.
    """

    if decision not in _REVIEW_DECISIONS:
        return _invalid("decision", decision, tuple(_REVIEW_DECISIONS))

    prefix = target_id.split("_", 1)[0]
    target = _REVIEW_TARGETS.get(prefix)
    if target is None:
        return {"status": "failed", "error_kind": "unknown_target_kind", "target_id": target_id}
    table, pk_column, status_column = target

    catalog_state = ensure_catalog()
    if catalog_state["status"] not in {"created", "current"}:
        return _catalog_not_ready(catalog_state)

    new_status = _REVIEW_DECISIONS[decision]
    now = _iso(_utc_now())
    with state_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        if table in _TABLES_WITH_UPDATED_AT:
            cursor = conn.execute(
                f'UPDATE "{table}" SET "{status_column}" = ?, updated_at = ? WHERE "{pk_column}" = ?',
                (new_status, now, target_id),
            )
        else:
            cursor = conn.execute(
                f'UPDATE "{table}" SET "{status_column}" = ? WHERE "{pk_column}" = ?',
                (new_status, target_id),
            )
        updated = cursor.rowcount

    if not updated:
        return {"status": "not_found", "error_kind": "target_not_found", "target_id": target_id}
    return {"status": "ok", "target_id": target_id, status_column: new_status}


def find_entity_evidence(
    entity_id: str, query: str, options: FindEntityEvidenceOptions
) -> dict[str, Any]:
    """Discover candidate evidence for an entity through the public search surface.

    Wraps `search text` (with its optional SigLIP cross-modal probe when
    `image_paths` is set) and attaches the canonical `ref` to every hit, so a
    hit can be bound with `add_link` in one follow-up call. With
    `options.propose`, ref-bearing hits are immediately written as `proposed`
    links plus open `review_tasks`, ready for `review_target`; hits whose ref
    the entity already links (any status) are skipped, never duplicated.
    """

    catalog_state = ensure_catalog()
    if catalog_state["status"] not in {"created", "current"}:
        return _catalog_not_ready(catalog_state)

    if _fetch_entity(entity_id) is None:
        return {"status": "not_found", "error_kind": "entity_not_found", "entity_id": entity_id}

    from even.fts import SearchOptions, search_text_indexes

    result = search_text_indexes(
        query,
        SearchOptions(limit=options.limit, budget=options.budget, image_paths=options.image_paths),
    )
    attach_hit_refs(result)

    proposed_links: list[dict[str, Any]] = []
    if options.propose:
        now = _iso(_utc_now())
        with state_connection() as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            # Refs the entity already links (any status) are skipped so a
            # re-run of the same query never duplicates links or tasks.
            already_linked = {
                row[0]
                for row in conn.execute(
                    'SELECT evidence_ref FROM "entity_evidence_links" WHERE entity_id = ?',
                    (entity_id,),
                ).fetchall()
            }
            for hit in result.get("hits", []):
                ref = hit.get("ref")
                if not ref or ref in already_linked:
                    continue
                already_linked.add(ref)
                link_id = _new_id("link")
                attrs = json.dumps(
                    {
                        "query": query,
                        "relative_path": hit.get("relative_path"),
                        "root_label": hit.get("root_label"),
                        "score": hit.get("score"),
                    }
                )
                conn.execute(
                    """
                    INSERT INTO "entity_evidence_links"
                    (link_id, entity_id, evidence_ref, logical_ref, link_role,
                     link_status, confidence, producer, created_at, attrs_json)
                    VALUES (?, ?, ?, ?, ?, 'proposed', ?, ?, ?, ?)
                    """,
                    (
                        link_id,
                        entity_id,
                        ref,
                        hit.get("logical_ref"),
                        options.role,
                        hit.get("score"),
                        "search:entity_find",
                        now,
                        attrs,
                    ),
                )
                task_id = _new_id("task")
                conn.execute(
                    """
                    INSERT INTO "review_tasks"
                    (task_id, task_kind, entity_id, evidence_ref, task_status,
                     priority, producer, created_at, updated_at, attrs_json)
                    VALUES (?, 'entity_link', ?, ?, 'open', 0, ?, ?, ?, NULL)
                    """,
                    (task_id, entity_id, ref, "search:entity_find", now, now),
                )
                hit["proposed_link_id"] = link_id
                hit["proposed_task_id"] = task_id
                proposed_links.append({"link_id": link_id, "task_id": task_id, "evidence_ref": ref})

    # Pass the full search payload through (route_trace, failures, skipped, ...)
    # rather than reconstructing a subset, so search diagnostics stay visible.
    payload = dict(result)
    payload["entity_id"] = entity_id
    payload["query"] = query
    payload["proposed_links"] = proposed_links
    return payload


def _attach_logical_ref_status(link: dict[str, Any]) -> None:
    """Set ``current_evidence``/``logical_ref_status`` on a hydrated link dict.

    Per the Reference Contract: ``current`` if the logical row still maps to
    the same pinned occurrence, ``orphaned`` if the logical row exists but no
    longer maps to it (a later reparse/reinspect overwrote it), or ``missing``
    if the logical row itself is gone. Orphaned/missing links never fall back
    to substituting current content -- the pinned ``evidence`` above is left
    untouched either way.
    """

    logical_ref = link.get("logical_ref")
    if not logical_ref:
        link["current_evidence"] = None
        link["logical_ref_status"] = None
        return

    current = resolve_ref(logical_ref)
    pinned_occurrence_id = (link.get("evidence") or {}).get("occurrence_id")
    if current is None:
        link["current_evidence"] = None
        link["logical_ref_status"] = "missing"
    elif pinned_occurrence_id and current.get("occurrence_id") == pinned_occurrence_id:
        link["current_evidence"] = current
        link["logical_ref_status"] = "current"
    else:
        link["current_evidence"] = None
        link["logical_ref_status"] = "orphaned"


def _invalid(field_name: str, value: Any, allowed: tuple[str, ...]) -> dict[str, Any]:
    return {
        "status": "failed",
        "error_kind": f"invalid_{field_name}",
        field_name: value,
        "allowed": list(allowed),
    }


def _catalog_not_ready(catalog_state: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "failed",
        "error_kind": "catalog_not_ready",
        "catalog_status": catalog_state["status"],
    }


def _fetch_entity(entity_id: str) -> dict[str, Any] | None:
    with state_connection(read_only=True) as conn:
        row = conn.execute('SELECT * FROM "entities" WHERE entity_id = ?', (entity_id,)).fetchone()
    return dict(row) if row is not None else None


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")
