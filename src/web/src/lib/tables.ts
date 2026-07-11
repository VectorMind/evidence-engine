/**
 * Server-driven table registry (plan D5).
 *
 * Every table page and its API endpoint share one spec here: which catalog
 * table, which columns render, which are sortable, and which text columns a
 * global filter searches. All identifiers come from this whitelist — request
 * parameters select among them but never reach SQL as identifiers, so the
 * endpoint stays injection-safe by construction.
 */
import type Database from 'better-sqlite3';
import { withCatalog, catalogTableNames } from './catalog';

export const PAGE_SIZES = [25, 50, 100] as const;
export const DEFAULT_PAGE_SIZE = 25;
export const MAX_PAGE_SIZE = 100;

export interface ColumnSpec {
  key: string;
  label: string;
  sortable?: boolean;
  kind?: 'text' | 'number' | 'timestamp' | 'bytes' | 'path';
  /** Selected in SQL and present in row data, but not rendered as its own column. */
  hidden?: boolean;
}

export interface TableSpec {
  table: string;
  columns: ColumnSpec[];
  searchColumns: string[];
  defaultSort: { col: string; dir: 'asc' | 'desc' };
  /** Primary key column, present when a `'path'` column supports reveal/open actions. */
  idColumn?: string;
}

export const TABLES: Record<string, TableSpec> = {
  source_items: {
    table: 'source_items',
    columns: [
      { key: 'source_item_id', label: 'ID', hidden: true },
      { key: 'relative_path', label: 'Path', sortable: true, kind: 'path' },
      { key: 'item_kind', label: 'Kind', sortable: true },
      { key: 'media_type', label: 'Media Type', sortable: true },
      { key: 'size_bytes', label: 'Size', sortable: true, kind: 'bytes' },
      { key: 'inventory_status', label: 'Status', sortable: true },
      { key: 'source_mtime', label: 'Modified', sortable: true, kind: 'timestamp' },
    ],
    searchColumns: ['relative_path', 'media_type', 'item_kind'],
    defaultSort: { col: 'relative_path', dir: 'asc' },
    idColumn: 'source_item_id',
  },
  source_roots: {
    table: 'source_roots',
    columns: [
      { key: 'root_label', label: 'Label', sortable: true },
      { key: 'source_kind', label: 'Kind', sortable: true },
      { key: 'policy_profile', label: 'Policy', sortable: true },
      { key: 'first_seen_at', label: 'First Seen', sortable: true, kind: 'timestamp' },
      { key: 'last_seen_at', label: 'Last Seen', sortable: true, kind: 'timestamp' },
    ],
    searchColumns: ['root_label', 'source_kind'],
    defaultSort: { col: 'root_label', dir: 'asc' },
  },
};

/**
 * Tables whose `'path'` column supports reveal-in-explorer / open-with-default-app
 * (plan D5 follow-up). Keyed by table name; `pathColumn` holds the absolute path
 * written at scan time (see `even.inventory.scan_folder_to_catalog`), so no join
 * against the source root is needed.
 */
export const REVEALABLE: Record<string, { idColumn: string; pathColumn: string; kindColumn?: string }> = {
  source_items: { idColumn: 'source_item_id', pathColumn: 'source_uri', kindColumn: 'item_kind' },
};

export interface PageQuery {
  limit: number;
  offset: number;
  sort: string;
  dir: 'asc' | 'desc';
  q: string;
}

export interface PageResult {
  rows: Record<string, unknown>[];
  total: number;
  limit: number;
  offset: number;
  sort: string;
  dir: 'asc' | 'desc';
  q: string;
}

export function parsePageQuery(spec: TableSpec, params: URLSearchParams): PageQuery {
  const rawLimit = Number.parseInt(params.get('limit') ?? '', 10);
  const limit = Number.isFinite(rawLimit)
    ? Math.min(Math.max(rawLimit, 1), MAX_PAGE_SIZE)
    : DEFAULT_PAGE_SIZE;
  const rawOffset = Number.parseInt(params.get('offset') ?? '', 10);
  const offset = Number.isFinite(rawOffset) ? Math.max(rawOffset, 0) : 0;
  const sortable = new Set(
    spec.columns.filter((column) => column.sortable).map((column) => column.key),
  );
  const rawSort = params.get('sort') ?? '';
  const sort = sortable.has(rawSort) ? rawSort : spec.defaultSort.col;
  const dir = params.get('dir') === 'desc' ? 'desc' : params.get('dir') === 'asc' ? 'asc' : spec.defaultSort.dir;
  const q = (params.get('q') ?? '').trim();
  return { limit, offset, sort, dir, q };
}

/**
 * One page of `spec.table`, or `null` if there is no catalog yet *or* this
 * catalog file predates `spec.table` (older schema version — the catalog
 * contract is wipe-and-rebuild, not migrate). Callers render both cases the
 * same way: "no data here yet", not a crash.
 */
export function queryPage(spec: TableSpec, query: PageQuery): PageResult | null {
  return withCatalog((db) => {
    if (!catalogTableNames(db).has(spec.table)) {
      return null;
    }
    return queryPageOn(db, spec, query);
  });
}

function queryPageOn(
  db: Database.Database,
  spec: TableSpec,
  { limit, offset, sort, dir, q }: PageQuery,
): PageResult {
  const selected = spec.columns.map((column) => `"${column.key}"`).join(', ');
  let where = '';
  const args: unknown[] = [];
  if (q !== '' && spec.searchColumns.length > 0) {
    where =
      ' WHERE ' +
      spec.searchColumns.map((column) => `"${column}" LIKE ? ESCAPE '\\'`).join(' OR ');
    const escaped = q.replace(/[\\%_]/g, (match) => `\\${match}`);
    for (const _ of spec.searchColumns) {
      args.push(`%${escaped}%`);
    }
  }
  const total = (
    db.prepare(`SELECT COUNT(*) AS n FROM "${spec.table}"${where}`).get(...args) as {
      n: number;
    }
  ).n;
  const rows = db
    .prepare(
      `SELECT ${selected} FROM "${spec.table}"${where} ` +
        `ORDER BY "${sort}" ${dir.toUpperCase()} LIMIT ? OFFSET ?`,
    )
    .all(...args, limit, offset) as Record<string, unknown>[];
  return { rows, total, limit, offset, sort, dir, q };
}
