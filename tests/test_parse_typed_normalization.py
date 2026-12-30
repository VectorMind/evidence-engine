"""Milestone 3 proof: full typed Docling normalization and reconciliation.

Builds synthetic `DoclingDocument` fixtures via the exported model's own
builder API and calls `even.parse._write_typed_document` directly, bypassing
real PDF/OCR conversion, to keep these tests fast and deterministic while
exercising the same stable Docling interface `even.docling_normalize` reads.
"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from docling_core.types.doc.document import (
    BoundingBox,
    CoordOrigin,
    DoclingDocument,
    ProvenanceItem,
)
from docling_core.types.doc.labels import DocItemLabel
import pytest

from even.catalog import create_catalog
from even.db import catalog_connection, state_connection
from even.entities import (
    AddEntityOptions,
    AddLinkOptions,
    add_entity,
    add_link,
    review_target,
    show_entity,
)
from even.inventory import ScanOptions, scan_folder_to_catalog
from even.parse import _stable_id, _write_typed_document
from even.paths import catalog_path
from even.references import evidence_ref


@pytest.fixture(autouse=True)
def _catalog(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    assert create_catalog()["status"] == "created"


def _prov(page_no: int = 1) -> ProvenanceItem:
    return ProvenanceItem(
        page_no=page_no,
        bbox=BoundingBox(l=0, t=0, r=100, b=10, coord_origin=CoordOrigin.TOPLEFT),
        charspan=(0, 0),
    )


_LONG_FIRST_FINDING = (
    "The salvage crew documented the wreck over three days, cataloguing "
    "every recovered artifact with photographs, GPS coordinates, and a "
    "condition assessment that runs well past five hundred characters so "
    "this test can prove the occurrence keeps the full text rather than "
    "the diagnostic preview truncation that document_objects.text_preview "
    "still applies for display purposes only, per the Milestone 3 contract. "
    "Additional padding sentences follow purely to push the total length "
    "comfortably past the five-hundred-character preview boundary so this "
    "assertion is robust to minor wording edits made later without anyone "
    "having to recount characters by hand ever again in the future, truly."
)
assert len(_LONG_FIRST_FINDING) > 500


def _two_paragraph_document(second_text: str = "Second finding.") -> DoclingDocument:
    doc = DoclingDocument(name="fixture")
    doc.add_title("Report", prov=_prov())
    doc.add_text(DocItemLabel.TEXT, _LONG_FIRST_FINDING, prov=_prov())
    doc.add_text(DocItemLabel.TEXT, second_text, prov=_prov())
    return doc


def _one_paragraph_document() -> DoclingDocument:
    doc = DoclingDocument(name="fixture")
    doc.add_title("Report", prov=_prov())
    doc.add_text(DocItemLabel.TEXT, _LONG_FIRST_FINDING, prov=_prov())
    return doc


def _register_source(tmp_path: Path) -> str:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "report.txt").write_text("placeholder", encoding="utf-8")
    scan = scan_folder_to_catalog(
        data, ScanOptions(max_files=None, max_bytes=None, max_depth=None)
    )
    assert scan["status"] == "ok"
    with sqlite3.connect(catalog_path()) as conn:
        return conn.execute(
            "SELECT source_item_id FROM source_items WHERE item_kind = 'file'"
        ).fetchone()[0]


def _document_object_rows(doc_id: str) -> list[sqlite3.Row]:
    with catalog_connection() as conn:
        return conn.execute(
            'SELECT * FROM "document_objects" WHERE doc_id = ? ORDER BY order_index',
            (doc_id,),
        ).fetchall()


def _occurrence_content_text(occurrence_id: str) -> str:
    with state_connection(read_only=True) as conn:
        row = conn.execute(
            'SELECT content_text FROM "evidence_occurrences" WHERE occurrence_id = ?',
            (occurrence_id,),
        ).fetchone()
    return row["content_text"]


def test_typed_materialization_creates_multiple_objects_with_full_occurrence_content(
    tmp_path: Path,
) -> None:
    source_item_id = _register_source(tmp_path)
    doc_id = _stable_id("doc", source_item_id)

    object_count = _write_typed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-a",
        parser_profile="docling_default",
        title="Report",
        document=_two_paragraph_document(),
        payload=b"{}",
        now="2026-07-11T00:00:00Z",
        config_hash="cfg1",
    )

    assert object_count == 3
    rows = _document_object_rows(doc_id)
    assert [row["object_type"] for row in rows] == ["section", "paragraph", "paragraph"]

    first_finding = rows[1]
    assert len(first_finding["text_preview"]) <= 500
    assert first_finding["text_preview"] != _LONG_FIRST_FINDING
    full_content = _occurrence_content_text(first_finding["occurrence_id"])
    assert full_content == _LONG_FIRST_FINDING


def test_reparse_with_changed_content_creates_new_occurrence_without_rewriting_old(
    tmp_path: Path,
) -> None:
    source_item_id = _register_source(tmp_path)
    doc_id = _stable_id("doc", source_item_id)

    _write_typed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-a",
        parser_profile="docling_default",
        title="Report",
        document=_two_paragraph_document("Original second finding."),
        payload=b"{}",
        now="2026-07-11T00:00:00Z",
        config_hash="cfg1",
    )
    second_paragraph = _document_object_rows(doc_id)[2]
    ref = evidence_ref("document_objects", second_paragraph["object_id"])
    occurrence_id_a = second_paragraph["occurrence_id"]

    created = add_entity("Northwind Salvage", AddEntityOptions(kind="organization"))
    link_result = add_link(created["entity_id"], ref, AddLinkOptions())
    assert link_result["status"] == "ok"
    review_target(link_result["link_id"], "accept")

    # Same document shape (same self_refs), different content under a new
    # config hash -- simulates a parser-profile/config revision. The object
    # ID is unchanged (same self_ref), but its content changed, so a new
    # occurrence is created and the current mapping repoints to it.
    _write_typed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-a",
        parser_profile="docling_default",
        title="Report",
        document=_two_paragraph_document("Updated second finding."),
        payload=b"{}",
        now="2026-07-11T01:00:00Z",
        config_hash="cfg2",
    )
    second_paragraph_after = _document_object_rows(doc_id)[2]
    assert second_paragraph_after["object_id"] == second_paragraph["object_id"]
    occurrence_id_b = second_paragraph_after["occurrence_id"]
    assert occurrence_id_b != occurrence_id_a

    # The original occurrence is immutable and still holds revision-A content.
    assert _occurrence_content_text(occurrence_id_a) == "Original second finding."

    shown = show_entity(created["entity_id"])
    link = shown["links"][0]
    assert link["evidence"]["occurrence_id"] == occurrence_id_a
    assert link["evidence"]["content_text"] == "Original second finding."
    assert link["logical_ref_status"] == "orphaned"
    assert link["current_evidence"] is None


def test_typed_reparse_removing_an_object_opens_reconciliation_task(
    tmp_path: Path,
) -> None:
    source_item_id = _register_source(tmp_path)
    doc_id = _stable_id("doc", source_item_id)

    _write_typed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-a",
        parser_profile="docling_default",
        title="Report",
        document=_two_paragraph_document("Second finding."),
        payload=b"{}",
        now="2026-07-11T00:00:00Z",
        config_hash="cfg1",
    )
    second_paragraph = _document_object_rows(doc_id)[2]
    ref = evidence_ref("document_objects", second_paragraph["object_id"])
    old_object_id = second_paragraph["object_id"]
    occurrence_id_a = second_paragraph["occurrence_id"]

    created = add_entity("Northwind Salvage", AddEntityOptions(kind="organization"))
    entity_id = created["entity_id"]
    link_result = add_link(entity_id, ref, AddLinkOptions())
    link_id = link_result["link_id"]
    review_target(link_id, "accept")

    # Retyped/reworked document: the second paragraph's self_ref no longer
    # appears at all (not just changed content).
    _write_typed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-b",
        parser_profile="docling_default",
        title="Report",
        document=_one_paragraph_document(),
        payload=b"{}",
        now="2026-07-11T02:00:00Z",
        config_hash="cfg1",
    )

    remaining_ids = {row["object_id"] for row in _document_object_rows(doc_id)}
    assert old_object_id not in remaining_ids

    with state_connection(read_only=True) as conn:
        tasks = conn.execute(
            'SELECT * FROM "review_tasks" WHERE entity_id = ?', (entity_id,)
        ).fetchall()
    reconcile_tasks = [
        task
        for task in tasks
        if json.loads(task["attrs_json"] or "{}").get("reason")
        == "typed_normalization_orphan"
    ]
    assert len(reconcile_tasks) == 1
    attrs = json.loads(reconcile_tasks[0]["attrs_json"])
    assert attrs["link_id"] == link_id
    assert attrs["doc_id"] == doc_id
    assert reconcile_tasks[0]["task_status"] == "open"

    # The pinned occurrence is untouched and still hydrates in full, even
    # though its old logical coordinate no longer resolves at all.
    shown = show_entity(entity_id)
    link = shown["links"][0]
    assert link["evidence"]["occurrence_id"] == occurrence_id_a
    assert link["evidence"]["content_text"] == "Second finding."
    assert link["logical_ref_status"] == "missing"
    assert link["current_evidence"] is None


def test_typed_materialization_falls_back_to_preview_for_document_with_no_items(
    tmp_path: Path,
) -> None:
    source_item_id = _register_source(tmp_path)
    doc_id = _stable_id("doc", source_item_id)
    empty_document = DoclingDocument(name="empty")

    object_count = _write_typed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-a",
        parser_profile="docling_default",
        title="Report",
        document=empty_document,
        payload=b"{}",
        now="2026-07-11T00:00:00Z",
        config_hash="cfg1",
    )

    assert object_count == 1
    rows = _document_object_rows(doc_id)
    assert len(rows) == 1
    assert rows[0]["occurrence_id"] is not None
