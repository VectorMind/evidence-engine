"""Milestone 2 proof: accepted evidence links survive reparse and wipe.

Milestone 0 proved the exact defect this packet exists to fix: an accepted
`entity_evidence_links` row stored a current-state ref
(`corpus_cache.document_objects.<object_id>`), and `object_id` is derived only
from `doc_id` (`even.parse._stable_id("obj", doc_id, "paragraph", "0")`),
never from content -- so reparsing a changed source silently changed what an
accepted link resolved to. Milestone 1 fixed wipe-protection for the
entity/link rows themselves by moving them into the separate `state.sqlite`
store; the evidence they pointed at (`document_objects`) still lived only in
the wipeable current store.

Milestone 2 closes both gaps with the immutable `evidence_occurrences` ledger
(OP-002) and pin-at-write links (OP-003): `add_link` now resolves its input
ref, and if the resolved row carries a pinned `occurrence_id`, stores the
exact `corpus_state.evidence_occurrences.<occurrence_id>` coordinate as
`evidence_ref` -- keeping the original input as `logical_ref` for explicit
current-state reads. The two tests below (documents and media) prove:

- the *link's* pinned evidence keeps resolving to the reviewed content after
  the current-catalog row is overwritten by a later reparse/reinspect (the
  raw current-catalog ref, resolved directly, correctly reflects the new
  current content instead -- following current state is an explicit read,
  never implicit);
- the pinned evidence survives an ordinary `catalog wipe` (which never
  touches `state/state.sqlite`), while the raw current-catalog ref stops
  resolving (rebuilt catalog rows are a separate concern from Milestone 2).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from even.entities import (
    AddEntityOptions,
    AddLinkOptions,
    add_entity,
    add_link,
    review_target,
    show_entity,
)
from even.inventory import ScanOptions, scan_folder_to_catalog
from even.parse import _stable_id, _write_parsed_document
from even.paths import catalog_path
from even.references import evidence_ref, resolve_ref


def _scan_one_source_item(tmp_path: Path) -> str:
    data = tmp_path / "data"
    data.mkdir()
    (data / "report.txt").write_text("placeholder", encoding="utf-8")
    scan = scan_folder_to_catalog(data, ScanOptions(max_files=None, max_bytes=None, max_depth=None))
    assert scan["status"] == "ok"

    import sqlite3

    with sqlite3.connect(catalog_path()) as conn:
        row = conn.execute(
            "SELECT source_item_id FROM source_items WHERE item_kind = 'file'"
        ).fetchone()
    assert row is not None
    return row[0]


def _write_revision(source_item_id: str, *, source_sha256: str, text_preview: str) -> str:
    doc_id = _stable_id("doc", source_item_id)
    _write_parsed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256=source_sha256,
        parser_profile="docling_default",
        title="report",
        text_preview=text_preview,
        payload=text_preview.encode("utf-8"),
        now="2026-07-10T00:00:00Z",
    )
    return _stable_id("obj", doc_id, "paragraph", "0")


def test_accepted_link_survives_reparse_to_changed_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    source_item_id = _scan_one_source_item(tmp_path)

    object_id = _write_revision(
        source_item_id, source_sha256="sha-revision-a", text_preview="revision A content"
    )
    logical_ref = evidence_ref("document_objects", object_id)

    created = add_entity("Northwind Salvage", AddEntityOptions(kind="organization"))
    entity_id = created["entity_id"]
    link_result = add_link(entity_id, logical_ref, AddLinkOptions())
    assert link_result["status"] == "ok"
    link_id = link_result["link_id"]
    # Pin-at-write (OP-003): the link's stored evidence_ref is the exact
    # occurrence, not the mutable document_objects coordinate it was given.
    assert link_result["evidence_ref"].startswith("corpus_state.evidence_occurrences.")
    assert link_result["logical_ref"] == logical_ref

    review_result = review_target(link_id, "accept")
    assert review_result["status"] == "ok"

    reparsed_object_id = _write_revision(
        source_item_id, source_sha256="sha-revision-b", text_preview="revision B content"
    )
    assert reparsed_object_id == object_id  # object_id is content-independent, as before

    # Following current state is an explicit read: the raw logical coordinate
    # now correctly reflects revision B, the current content.
    current = resolve_ref(logical_ref)
    assert current is not None
    assert current["text_preview"] == "revision B content"

    # The accepted link's pinned evidence still resolves to revision A.
    shown = show_entity(entity_id)
    shown_link = next(link for link in shown["links"] if link["link_id"] == link_id)
    assert shown_link["evidence"]["content_text"] == "revision A content"
    assert shown_link["logical_ref_status"] == "orphaned"
    assert shown_link["current_evidence"] is None


def test_ordinary_wipe_preserves_entity_and_link_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Milestone 1 proof: ordinary wipe no longer deletes durable Layer-4 rows.

    Before Milestone 1, `wipe_catalog()` unconditionally deleted the single
    `catalog.sqlite` file, including entity/review rows. Milestone 1 moved
    those tables into the physically separate, protected `state/state.sqlite`
    store, so ordinary wipe (which only ever touches the current store) can no
    longer reach them. See OP-004 / OP-001 in plan.md.
    """

    from even.catalog import wipe_catalog

    monkeypatch.chdir(tmp_path)
    source_item_id = _scan_one_source_item(tmp_path)
    object_id = _write_revision(
        source_item_id, source_sha256="sha-revision-a", text_preview="revision A content"
    )
    ref = evidence_ref("document_objects", object_id)

    created = add_entity("Northwind Salvage", AddEntityOptions(kind="organization"))
    entity_id = created["entity_id"]
    link_result = add_link(entity_id, ref, AddLinkOptions())
    link_id = link_result["link_id"]
    assert review_target(link_id, "accept")["status"] == "ok"

    wipe_result = wipe_catalog()
    assert wipe_result["status"] == "wiped"

    shown = show_entity(entity_id)
    assert shown["status"] == "ok", "ordinary wipe must not delete durable entity/review rows"
    shown_link = next(link for link in shown["links"] if link["link_id"] == link_id)
    assert shown_link["link_status"] == "accepted"


def test_ordinary_wipe_preserves_accepted_evidence_hydration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Milestone 2 proof: pinned evidence survives ordinary catalog wipe.

    Before this milestone, an accepted link's evidence_ref pointed at
    `document_objects`, which lives only in the wipeable current store, so it
    stopped hydrating once wiped. `add_link` now pins the exact
    `evidence_occurrences` row instead, which lives in the protected state
    store untouched by ordinary wipe -- see OP-002/OP-003 in plan.md.
    """

    from even.catalog import wipe_catalog

    monkeypatch.chdir(tmp_path)
    source_item_id = _scan_one_source_item(tmp_path)
    object_id = _write_revision(
        source_item_id, source_sha256="sha-revision-a", text_preview="revision A content"
    )
    ref = evidence_ref("document_objects", object_id)

    created = add_entity("Northwind Salvage", AddEntityOptions(kind="organization"))
    entity_id = created["entity_id"]
    link_result = add_link(entity_id, ref, AddLinkOptions())
    link_id = link_result["link_id"]
    assert review_target(link_id, "accept")["status"] == "ok"

    wipe_catalog()

    shown = show_entity(entity_id)
    shown_link = next(link for link in shown["links"] if link["link_id"] == link_id)
    assert shown_link["evidence"] is not None, (
        "accepted evidence must still hydrate after ordinary catalog wipe"
    )
    assert shown_link["evidence"]["content_text"] == "revision A content"
    # The raw current-catalog coordinate the link was originally given is
    # gone -- ordinary wipe rebuilds the current store, not the state store.
    assert shown_link["logical_ref_status"] == "missing"


def test_accepted_link_survives_media_reinspect_to_changed_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Milestone 2 proof, media evidence: mirrors the document-evidence test above.

    `media inspect` re-running against a changed image overwrites
    `media_assets`/`image_metadata` under the same content-independent
    `asset_id` (`even.media._asset_id` is derived only from `source_item_id`),
    so an accepted link to a media asset had the identical drift defect. The
    fix is the same pin-at-write mechanism, keyed off the source's inventoried
    `source_sha256` rather than document text.
    """

    pil = pytest.importorskip("PIL.Image")

    from even.media import InspectOptions, inspect_folder_to_catalog

    monkeypatch.chdir(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    image_path = data / "square.png"
    pil.new("RGB", (16, 16), color=(200, 10, 10)).save(image_path)

    result = inspect_folder_to_catalog(data, InspectOptions(thumbnails=False))
    assert result["status"] == "ok"

    import sqlite3

    with sqlite3.connect(catalog_path()) as conn:
        asset_id, occurrence_id_a = conn.execute(
            "SELECT asset_id, occurrence_id FROM media_assets"
        ).fetchone()
    assert occurrence_id_a is not None
    ref = evidence_ref("media_assets", asset_id)

    created = add_entity("Northwind Salvage", AddEntityOptions(kind="organization"))
    entity_id = created["entity_id"]
    link_result = add_link(entity_id, ref, AddLinkOptions())
    assert link_result["evidence_ref"] == evidence_ref(
        "evidence_occurrences", occurrence_id_a, dataset="corpus_state"
    )
    link_id = link_result["link_id"]
    assert review_target(link_id, "accept")["status"] == "ok"

    # Overwrite the source file with different bytes/content, then reinspect.
    pil.new("RGB", (16, 16), color=(10, 200, 10)).save(image_path)
    result = inspect_folder_to_catalog(data, InspectOptions(thumbnails=False))
    assert result["status"] == "ok"

    with sqlite3.connect(catalog_path()) as conn:
        reinspected_asset_id, occurrence_id_b = conn.execute(
            "SELECT asset_id, occurrence_id FROM media_assets"
        ).fetchone()
    assert reinspected_asset_id == asset_id  # asset_id is content-independent, as before
    assert occurrence_id_b != occurrence_id_a

    shown = show_entity(entity_id)
    shown_link = next(link for link in shown["links"] if link["link_id"] == link_id)
    assert shown_link["evidence"]["occurrence_id"] == occurrence_id_a, (
        "accepted link must keep resolving to the reviewed image's occurrence, "
        "not whatever the current reinspect wrote"
    )
    assert shown_link["logical_ref_status"] == "orphaned"
