"""Milestone 2 proof: occurrence-ID derivation, dedupe, immutability, collectibility."""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from even.catalog import create_catalog, state_status_report
from even.db import state_connection
from even.ledger import (
    complete_activity,
    occurrence_id,
    record_occurrence,
    register_source_revision,
    start_activity,
)


@pytest.fixture(autouse=True)
def _catalog(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    assert create_catalog()["status"] == "created"


def test_occurrence_id_excludes_activity_and_timestamp() -> None:
    common = dict(
        revision_id="rev_a",
        producer="even.parse",
        producer_version="docling",
        profile="docling_default",
        config_hash="cfg1",
        producer_object_key="0",
        object_type="paragraph",
        content_sha256="abc123",
    )
    first = occurrence_id(**common)
    second = occurrence_id(**common)
    assert first == second

    different_content = occurrence_id(**{**common, "content_sha256": "different"})
    assert different_content != first


def test_occurrence_id_treats_null_and_empty_string_distinctly() -> None:
    base = dict(
        revision_id="rev_a",
        producer="even.parse",
        producer_version=None,
        profile="p",
        config_hash="c",
        producer_object_key="0",
        object_type="paragraph",
        content_sha256="abc",
    )
    with_empty = occurrence_id(**{**base, "producer_version": ""})
    with_null = occurrence_id(**base)
    assert with_empty != with_null


def test_record_occurrence_dedupes_and_keeps_first_writer_wins() -> None:
    now_a = "2026-07-11T00:00:00Z"
    now_b = "2026-07-11T01:00:00Z"

    with state_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        revision_id = register_source_revision(
            conn,
            source_item_id="src_1",
            source_sha256="sha-a",
            size_bytes=10,
            source_mtime=None,
            source_locator="a.txt",
            now=now_a,
        )
        activity_a = start_activity(
            conn,
            activity_kind="parse",
            producer="even.parse",
            producer_version="docling",
            profile="p",
            config_hash="c",
            now=now_a,
        )
        first = record_occurrence(
            conn,
            activity_id=activity_a,
            revision_id=revision_id,
            evidence_kind="document_object",
            logical_id="obj_1",
            producer="even.parse",
            producer_version="docling",
            profile="p",
            config_hash="c",
            producer_object_key="0",
            object_type="paragraph",
            content_text="hello world",
            content_sha256="hash-hello",
            locator_json=None,
            attrs_json=None,
            now=now_a,
        )
        complete_activity(conn, activity_a, status="completed", now=now_a)
        assert first["created"] is True

        # A later, separate activity produces the exact same tuple (e.g. an
        # identical reparse under the same profile/config): dedupes to the
        # same occurrence, keeps the original first_activity_id, and only
        # appends a new activity_occurrences output edge.
        activity_b = start_activity(
            conn,
            activity_kind="parse",
            producer="even.parse",
            producer_version="docling",
            profile="p",
            config_hash="c",
            now=now_b,
        )
        second = record_occurrence(
            conn,
            activity_id=activity_b,
            revision_id=revision_id,
            evidence_kind="document_object",
            logical_id="obj_1",
            producer="even.parse",
            producer_version="docling",
            profile="p",
            config_hash="c",
            producer_object_key="0",
            object_type="paragraph",
            content_text="hello world",
            content_sha256="hash-hello",
            locator_json=None,
            attrs_json=None,
            now=now_b,
        )
        complete_activity(conn, activity_b, status="completed", now=now_b)
        assert second["created"] is False
        assert second["occurrence_id"] == first["occurrence_id"]

        row = conn.execute(
            'SELECT first_activity_id, created_at FROM "evidence_occurrences" WHERE occurrence_id = ?',
            (first["occurrence_id"],),
        ).fetchone()
        assert row["first_activity_id"] == activity_a
        assert row["created_at"] == now_a  # untouched by the later dedupe write

        edges = conn.execute(
            'SELECT activity_id FROM "activity_occurrences" WHERE occurrence_id = ? ORDER BY activity_id',
            (first["occurrence_id"],),
        ).fetchall()
    assert {edge["activity_id"] for edge in edges} == {activity_a, activity_b}


def test_source_revisions_and_evidence_occurrences_reject_update_and_delete() -> None:
    now = "2026-07-11T00:00:00Z"
    with state_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        revision_id = register_source_revision(
            conn,
            source_item_id="src_1",
            source_sha256="sha-a",
            size_bytes=None,
            source_mtime=None,
            source_locator=None,
            now=now,
        )
        activity_id = start_activity(
            conn,
            activity_kind="parse",
            producer="even.parse",
            producer_version="docling",
            profile="p",
            config_hash="c",
            now=now,
        )
        occurrence = record_occurrence(
            conn,
            activity_id=activity_id,
            revision_id=revision_id,
            evidence_kind="document_object",
            logical_id="obj_1",
            producer="even.parse",
            producer_version="docling",
            profile="p",
            config_hash="c",
            producer_object_key="0",
            object_type="paragraph",
            content_text="hello",
            content_sha256="hash-hello",
            locator_json=None,
            attrs_json=None,
            now=now,
        )

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                'UPDATE "source_revisions" SET source_sha256 = ? WHERE revision_id = ?',
                ("sha-tampered", revision_id),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute('DELETE FROM "source_revisions" WHERE revision_id = ?', (revision_id,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                'UPDATE "evidence_occurrences" SET content_text = ? WHERE occurrence_id = ?',
                ("tampered", occurrence["occurrence_id"]),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                'DELETE FROM "evidence_occurrences" WHERE occurrence_id = ?',
                (occurrence["occurrence_id"],),
            )
        # provenance_activities completion is explicitly permitted (not immutable).
        complete_activity(conn, activity_id, status="completed", now=now)


def test_occurrence_collectibility_report_counts_referenced_current_and_collectible(
    tmp_path: Path,
) -> None:
    from even.entities import (
        AddEntityOptions,
        AddLinkOptions,
        add_entity,
        add_link,
    )
    from even.inventory import ScanOptions, scan_folder_to_catalog
    from even.parse import _stable_id, _write_parsed_document
    from even.paths import catalog_path
    from even.references import evidence_ref

    data = tmp_path / "data"
    data.mkdir()
    (data / "report.txt").write_text("placeholder", encoding="utf-8")
    scan = scan_folder_to_catalog(data, ScanOptions(max_files=None, max_bytes=None, max_depth=None))
    assert scan["status"] == "ok"
    with sqlite3.connect(catalog_path()) as conn:
        source_item_id = conn.execute(
            "SELECT source_item_id FROM source_items WHERE item_kind = 'file'"
        ).fetchone()[0]

    doc_id = _stable_id("doc", source_item_id)
    _write_parsed_document(
        source_item_id=source_item_id,
        doc_id=doc_id,
        source_sha256="sha-a",
        parser_profile="docling_default",
        title="report",
        text_preview="revision A content",
        payload=b"revision A content",
        now="2026-07-11T00:00:00Z",
    )
    object_id = _stable_id("obj", doc_id, "paragraph", "0")
    ref = evidence_ref("document_objects", object_id)

    created = add_entity("Northwind Salvage", AddEntityOptions(kind="organization"))
    link_result = add_link(created["entity_id"], ref, AddLinkOptions())
    assert link_result["status"] == "ok"

    report = state_status_report()
    counts = report["occurrences"]
    assert counts["total_occurrences"] == 1
    assert counts["referenced_occurrences"] == 1
    assert counts["current_occurrences"] == 1
    assert counts["collectible_occurrences"] == 0
    assert counts["total_content_bytes"] >= len("revision A content")
