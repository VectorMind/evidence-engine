"""Unit tests for the Docling typed-object normalization adapter.

Builds synthetic `DoclingDocument` fixtures with the exported model's own
builder API (`add_title`/`add_heading`/`add_text`/`add_table`), so these tests
exercise the same stable interface the real converter output implements,
without needing OCR/PDF conversion.
"""

from __future__ import annotations

from docling_core.types.doc.document import (
    BoundingBox,
    CoordOrigin,
    DoclingDocument,
    ProvenanceItem,
    TableData,
)
from docling_core.types.doc.labels import DocItemLabel

from even.docling_normalize import normalize_document


def _prov(page_no: int, top: float = 0.0) -> ProvenanceItem:
    return ProvenanceItem(
        page_no=page_no,
        bbox=BoundingBox(l=0, t=top, r=100, b=top + 10, coord_origin=CoordOrigin.TOPLEFT),
        charspan=(0, 0),
    )


def _multi_page_fixture() -> DoclingDocument:
    doc = DoclingDocument(name="fixture")
    doc.add_title("Fixture Report", prov=_prov(1))
    section_one = doc.add_heading("Findings", level=1, prov=_prov(1, 10))
    doc.add_text(
        DocItemLabel.TEXT,
        "The salvage crew documented the wreck over three days.",
        parent=section_one,
        prov=_prov(1, 20),
    )
    section_two = doc.add_heading("Data", level=1, prov=_prov(2))
    table_data = TableData(num_rows=2, num_cols=2, table_cells=[])
    doc.add_table(table_data, parent=section_two, prov=_prov(2, 10))
    picture = doc.add_picture(parent=section_two, prov=_prov(2, 40))
    caption = doc.add_text(
        DocItemLabel.CAPTION,
        "Recovered manifest page",
        parent=picture,
        prov=_prov(2, 50),
    )
    picture.captions.append(caption.get_ref())
    return doc


def test_normalize_document_maps_labels_to_object_types_in_reading_order() -> None:
    objects = normalize_document(_multi_page_fixture())

    assert [obj.object_type for obj in objects] == [
        "section",
        "section",
        "paragraph",
        "section",
        "table",
        "figure",
        "caption",
    ]


def test_normalize_document_preserves_hierarchy_and_heading_path() -> None:
    objects = normalize_document(_multi_page_fixture())
    by_type = {obj.object_type: obj for obj in objects if obj.object_type == "paragraph"}
    paragraph = by_type["paragraph"]

    findings_heading = next(obj for obj in objects if obj.text == "Findings")
    assert paragraph.parent_self_ref == findings_heading.self_ref
    assert paragraph.heading_path == ("Findings",)

    table = next(obj for obj in objects if obj.object_type == "table")
    data_heading = next(obj for obj in objects if obj.text == "Data")
    assert table.parent_self_ref == data_heading.self_ref
    assert table.heading_path == ("Data",)


def test_normalize_document_captures_page_numbers_and_bbox() -> None:
    objects = normalize_document(_multi_page_fixture())
    paragraph = next(obj for obj in objects if obj.object_type == "paragraph")
    table = next(obj for obj in objects if obj.object_type == "table")

    assert paragraph.page_start == 1
    assert table.page_start == 2
    assert table.attrs["bbox"] == {"l": 0, "t": 10.0, "r": 100, "b": 20.0}
    assert table.attrs["row_count"] == 2
    assert table.attrs["col_count"] == 2


def test_normalize_document_uses_caption_text_for_pictures() -> None:
    objects = normalize_document(_multi_page_fixture())
    picture = next(obj for obj in objects if obj.object_type == "figure")

    assert picture.text == "Recovered manifest page"


def test_normalize_document_returns_empty_for_a_document_with_no_items() -> None:
    empty = DoclingDocument(name="empty")

    assert normalize_document(empty) == []
