"""Normalizes a Docling exported document into typed evidence objects.

Reads only Docling's stable exported model (`DoclingDocument.iterate_items`,
item `label`/`text`/`prov`/`caption_text`/`export_to_markdown`) so persistence
never couples to one fragile internal Docling class. Absence is explicit:
object types or locators Docling did not produce for a given document are
simply not emitted here, never fabricated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# First approved normalized object set (`document_objects.object_type` enum in
# catalog.yaml). Docling labels with no direct match fall back to "paragraph"
# rather than raising, so unfamiliar/future Docling labels degrade gracefully.
_OBJECT_TYPE_BY_LABEL = {
    "title": "section",
    "section_header": "section",
    "text": "paragraph",
    "paragraph": "paragraph",
    "table": "table",
    "picture": "figure",
    "chart": "chart",
    "formula": "formula",
    "code": "codeblock",
    "list_item": "list",
    "caption": "caption",
}


@dataclass(frozen=True)
class NormalizedObject:
    self_ref: str
    parent_self_ref: str | None
    object_type: str
    order_index: int
    page_start: int | None
    page_end: int | None
    heading_path: tuple[str, ...]
    text: str
    attrs: dict[str, Any]


def normalize_document(document: Any) -> list[NormalizedObject]:
    """Walk `document` in reading order, returning typed normalized objects.

    An empty result (e.g. a document format Docling could not decompose into
    typed items) is a valid, expected outcome -- the caller falls back to a
    single diagnostic preview object rather than treating it as an error.
    """

    try:
        items = list(
            document.iterate_items(with_groups=False, traverse_pictures=True)
        )
    except TypeError:
        items = list(document.iterate_items(with_groups=False))

    objects: list[NormalizedObject] = []
    materialized_refs: set[str] = set()
    heading_stack: list[tuple[int, str]] = []

    for order_index, (item, level) in enumerate(items):
        self_ref = getattr(item, "self_ref", None)
        if self_ref is None:
            continue

        label = getattr(item, "label", None)
        label_value = str(getattr(label, "value", label) or "text")
        object_type = _OBJECT_TYPE_BY_LABEL.get(label_value, "paragraph")

        text = _item_text(item, document)

        page_start, bbox = _page_and_bbox(item)

        while heading_stack and heading_stack[-1][0] >= level:
            heading_stack.pop()
        heading_path = tuple(heading_text for _, heading_text in heading_stack)

        parent_self_ref = _nearest_materialized_ancestor(
            item, document, materialized_refs
        )

        attrs: dict[str, Any] = {"docling_label": label_value}
        data = getattr(item, "data", None)
        row_count = getattr(data, "num_rows", None)
        col_count = getattr(data, "num_cols", None)
        if row_count is not None:
            attrs["row_count"] = row_count
        if col_count is not None:
            attrs["col_count"] = col_count
        if bbox is not None:
            attrs["bbox"] = bbox

        objects.append(
            NormalizedObject(
                self_ref=self_ref,
                parent_self_ref=parent_self_ref,
                object_type=object_type,
                order_index=order_index,
                page_start=page_start,
                page_end=page_start,
                heading_path=heading_path,
                text=text,
                attrs=attrs,
            )
        )
        materialized_refs.add(self_ref)

        if object_type == "section" and text:
            heading_stack.append((level, text))

    return objects


def _item_text(item: Any, document: Any) -> str:
    text_attr = getattr(item, "text", None)
    if isinstance(text_attr, str):
        return text_attr

    export_markdown = getattr(item, "export_to_markdown", None)
    caption_text = getattr(item, "caption_text", None)

    # Tables carry real structured content via markdown export; prefer it.
    # Pictures/charts have no structured data of their own -- Docling's
    # markdown export for them is just an image placeholder, so their
    # caption (when present) is the only real content.
    if export_markdown is not None and getattr(item, "data", None) is not None:
        try:
            markdown = str(export_markdown(doc=document)).strip()
        except Exception:
            markdown = ""
        if markdown:
            return markdown

    if caption_text is not None:
        try:
            text = str(caption_text(document)).strip()
        except Exception:
            text = ""
        if text:
            return text

    if export_markdown is not None:
        try:
            return str(export_markdown(doc=document)).strip()
        except Exception:
            pass
    return ""


def _page_and_bbox(item: Any) -> tuple[int | None, dict[str, float] | None]:
    prov_list = getattr(item, "prov", None) or []
    if not prov_list:
        return None, None
    prov = prov_list[0]
    page_no = getattr(prov, "page_no", None)
    box = getattr(prov, "bbox", None)
    bbox = (
        {"l": box.l, "t": box.t, "r": box.r, "b": box.b}
        if box is not None
        else None
    )
    return page_no, bbox


def _nearest_materialized_ancestor(
    item: Any, document: Any, materialized_refs: set[str]
) -> str | None:
    """Skip Docling group nodes to find the nearest materialized ancestor.

    `item.parent` may point at a group/body node that this walk never
    materializes as its own object; walk up until an ancestor we did
    materialize is found, or the chain is exhausted.
    """

    ref = getattr(item, "parent", None)
    seen: set[str] = set()
    while ref is not None:
        try:
            parent_node = ref.resolve(document)
        except Exception:
            return None
        parent_ref = getattr(parent_node, "self_ref", None)
        if parent_ref is None or parent_ref in seen:
            return None
        seen.add(parent_ref)
        if parent_ref in materialized_refs:
            return parent_ref
        ref = getattr(parent_node, "parent", None)
    return None
