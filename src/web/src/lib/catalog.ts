/**
 * Read-only access to the evidence cache's two SQLite stores.
 *
 * The viewer consumes the public data contract only: `catalog/catalog.sqlite`
 * (current, rebuildable) and `state/state.sqlite` (durable entities/review
 * state, evidence ledger), both under the `EVEN_CACHE` workspace, opened
 * read-only so the viewer can never hold a write lock or leave WAL side
 * effects on either store (plan D1). Every connection is short-lived --
 * opened per request/query and closed immediately after -- so
 * `even catalog wipe`, `backup-state`, and `restore-state` never fail because
 * the viewer is holding a stale handle open (see
 * `plans/2026-07/10-engine-improvements`, Milestone 1). Workspace resolution
 * mirrors `even.paths.workspace_root`: `EVEN_CACHE` when set, else `.cache`
 * under the current directory (`even serve` resolves the Python-side value,
 * including `.env`, and passes it through as EVEN_CACHE).
 */
import Database from 'better-sqlite3';
import fs from 'node:fs';
import path from 'node:path';

export function workspaceRoot(): string {
  const configured = process.env.EVEN_CACHE;
  if (configured && configured.trim() !== '') {
    return path.resolve(configured);
  }
  return path.join(process.cwd(), '.cache');
}

export function catalogPath(): string {
  return path.join(workspaceRoot(), 'catalog', 'catalog.sqlite');
}

export function statePath(): string {
  return path.join(workspaceRoot(), 'state', 'state.sqlite');
}

function openReadOnly(file: string): Database.Database | null {
  if (!fs.existsSync(file)) {
    return null;
  }
  return new Database(file, { readonly: true, fileMustExist: true });
}

/**
 * Open a short-lived read-only connection to the current, rebuildable
 * catalog store and run `fn` against it. Returns `null` without calling `fn`
 * while no catalog exists yet -- pages render an empty state instead of
 * failing, and the next request retries so a catalog created later is picked
 * up without restarting the server. The connection is always closed before
 * this function returns, even if `fn` throws.
 */
export function withCatalog<T>(fn: (db: Database.Database) => T): T | null {
  const db = openReadOnly(catalogPath());
  if (!db) {
    return null;
  }
  try {
    return fn(db);
  } finally {
    db.close();
  }
}

/**
 * Same contract as `withCatalog`, against the durable state store
 * (entities, aliases, evidence links, review tasks, review decisions, and --
 * once Milestone 2 lands -- the immutable evidence ledger). Returns `null`
 * when state is absent (not yet migrated, or a fresh workspace with nothing
 * durable yet) or a migration is incomplete; callers must render that as an
 * explicit "durable state unavailable" label, never fall back to current-store
 * data or fail the page.
 */
export function withState<T>(fn: (db: Database.Database) => T): T | null {
  const db = openReadOnly(statePath());
  if (!db) {
    return null;
  }
  try {
    return fn(db);
  } finally {
    db.close();
  }
}

/**
 * Tables actually present in this store file. The catalog is beta/pre-1.0
 * (see README "Current Status") and its own contract is wipe-and-rebuild, not
 * migrate: a catalog created before a schema change simply lacks the newer
 * tables until `even catalog wipe && even catalog create` runs again. Pages
 * must degrade for that case, not 500.
 */
export function catalogTableNames(db: Database.Database): Set<string> {
  const rows = db
    .prepare(`SELECT name FROM sqlite_master WHERE type = 'table'`)
    .all() as { name: string }[];
  return new Set(rows.map((row) => row.name));
}

/**
 * Row count for `table`, or `null` if this store file predates that table
 * (older schema version — see `catalogTableNames`).
 */
export function tableCount(
  db: Database.Database,
  table: string,
  known?: Set<string>,
): number | null {
  if ((known ?? catalogTableNames(db)).has(table) === false) {
    return null;
  }
  const row = db.prepare(`SELECT COUNT(*) AS n FROM "${table}"`).get() as {
    n: number;
  };
  return row.n;
}
