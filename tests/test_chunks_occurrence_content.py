"""Milestone 3 proof: chunk generation indexes full occurrence content.

Before this milestone, `chunks_for_root` read `document_objects.text_preview`
(truncated to 500 characters) as the indexed body. It now reads the full
`evidence_occurrences.content_text` for the object's current occurrence, and
folds the occurrence ID into the chunk ID so a content change (e.g. a
parser-profile revision) regenerates the chunk instead of reusing a stale ID.
"""

from __future__ import annotations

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
from even.chunks import chunks_for_root
from even.inventory import ScanOptions, scan_folder_to_catalog
from even.parse import _stable_id, _write_typed_document
from even.paths import catalog_path


@pytest.fixture(autouse=True)
def _catalog(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    assert create_catalog()["status"] == "created"


_LONG_TEXT = "Finding detail. " * 40
assert len(_LONG_TEXT) > 500


def _prov() -> ProvenanceItem:
    return ProvenanceItem(
        page_no=1,
        bbox=BoundingBox(l=0, t=0, r=100, b=10, coord_origin=CoordOrigin.TOPLEFT),
        charspan=(0, 0),
    )


def _document(text: str) -> DoclingDocument:
    doc = DoclingDocument(name="fixture")
    doc.add_text(DocItemLabel.TEXT, text, prov=_prov())
    return doc


def _register_source(tmp_path: Path) -> tuple[str, str]:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "report.txt").write_text("placeholder", encoding="utf-8")
    scan = scan_folder_to_catalog(
        data, ScanOptions(max_files=None, max_bytes=None, max_depth=None)
    )
    assert scan["status"] == "ok"
    with sqlite3.connect(catalog_path()) as conn:
        source_item_id = conn.execute(
            "SELECT source_item_id FROM source_items WHERE item_kind = 'file'"
        ).fetchone()[0]
    return scan["root_id"], source_item_id


def test_chunk_body_carries_full_occurrence_text_not_truncated_preview(
    tmp_path: Path,
) -> None:
    root_id, source_item_id = _register_source(tmp_path)
    doc_id = _stable_id("doc", source_item_id)
    _write_typed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-a",
        parser_profile="docling_default",
        title="Report",
        document=_document(_LONG_TEXT),
        payload=b"{}",
        now="2026-07-11T00:00:00Z",
        config_hash="cfg1",
    )

    chunks = chunks_for_root(root_id=root_id, scope_id="scope1", chunk_profile="default")

    assert len(chunks) == 1
    assert chunks[0]["body"] == " ".join(_LONG_TEXT.split())
    assert chunks[0]["occurrence_id"] is not None


def test_chunk_id_changes_when_occurrence_content_changes(tmp_path: Path) -> None:
    root_id, source_item_id = _register_source(tmp_path)
    doc_id = _stable_id("doc", source_item_id)
    _write_typed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-a",
        parser_profile="docling_default",
        title="Report",
        document=_document("Original content."),
        payload=b"{}",
        now="2026-07-11T00:00:00Z",
        config_hash="cfg1",
    )
    chunk_before = chunks_for_root(root_id=root_id, scope_id="scope1", chunk_profile="default")[0]

    _write_typed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-a",
        parser_profile="docling_default",
        title="Report",
        document=_document("Revised content."),
        payload=b"{}",
        now="2026-07-11T01:00:00Z",
        config_hash="cfg2",
    )
    chunk_after = chunks_for_root(root_id=root_id, scope_id="scope1", chunk_profile="default")[0]

    assert chunk_after["occurrence_id"] != chunk_before["occurrence_id"]
    assert chunk_after["chunk_id"] != chunk_before["chunk_id"]
    assert chunk_after["body"] == "Revised content."
