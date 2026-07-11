"""Shared catalog/state database access.

A single place to open either workspace SQLite store so every module reads
rows by column name (``sqlite3.Row``) instead of fragile positional indexing,
and so the connection is always closed. A bare ``with sqlite3.connect(...) as
conn`` only wraps a transaction; it leaves the connection open. Both
``catalog_connection`` and ``state_connection`` commit on a clean exit, roll
back on error, and close either way.

The two stores are physically independent SQLite files
(``catalog_path()``/``state_path()``); per the Journal Mode And Cross-Store
Write Contract in ``specifications/corpus-cache-cli/spec.md``, no operation
here relies on SQLite atomicity across the two files -- each connection
manages exactly one file's transaction.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import sqlite3

from even.paths import catalog_path, state_path


@contextmanager
def _connection(path: Path, *, read_only: bool) -> Iterator[sqlite3.Connection]:
    if read_only:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    else:
        conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def catalog_connection(*, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    """Open the current, rebuildable catalog store (``catalog/catalog.sqlite``).

    The yielded connection uses ``sqlite3.Row`` so callers index rows by name
    (``row["object_id"]``) as well as by position. Pass ``read_only=True`` to
    open the database with SQLite ``mode=ro``. The transaction is committed on a
    clean exit and rolled back on an exception; the connection is always closed.
    """

    with _connection(catalog_path(), read_only=read_only) as conn:
        yield conn


@contextmanager
def state_connection(*, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    """Open the durable state store (``state/state.sqlite``).

    Same connection semantics as ``catalog_connection``, against the physically
    separate durable file. Callers writing across both stores must commit the
    durable state write first and treat the current-store update as an
    idempotent, retryable follow-up -- never assume the two commits are atomic
    together.
    """

    with _connection(state_path(), read_only=read_only) as conn:
        yield conn


def ensure_wal(path: Path) -> str:
    """Set ``journal_mode=WAL`` on the store at ``path`` and return the resulting mode.

    Journal mode is a persistent, file-level SQLite property, so this only
    needs to run once per store (at creation), not on every connection open.
    Callers that need to verify (not set) WAL on an existing store should read
    the same pragma through a normal connection instead.
    """

    conn = sqlite3.connect(path)
    try:
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        return str(mode)
    finally:
        conn.close()


def journal_mode(path: Path) -> str:
    """Return the current ``journal_mode`` of the store at ``path``."""

    conn = sqlite3.connect(path)
    try:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0])
    finally:
        conn.close()
