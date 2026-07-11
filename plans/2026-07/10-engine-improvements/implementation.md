# Implementation

## Progress

Milestone 0 (Contract, baseline, and failing trust proof) — done. Milestone 1
(Store split and versioned migration) — done. Milestones 2-8 remain, gated on
these in order per `plan.md`'s own sequencing rule.

## Milestone 1 — Store split and versioned migration

### Changes

- `src/even/paths.py`: added `state_path()` (`state/state.sqlite`), alongside
  the existing `catalog_path()`.
- `src/even/db.py`: generalized the single `catalog_connection` into a shared
  `_connection(path, read_only)` primitive, with `catalog_connection()` and a
  new `state_connection()` as thin wrappers over it. Added `ensure_wal(path)`
  (sets `journal_mode=WAL`, run once per store at creation/validation) and
  `journal_mode(path)` (read-only check).
- `catalog.yaml`: added a `schema_migrations` table to the `corpus_state`
  dataset (append-only migration attempt log: id, checksum, status,
  start/end, `detail_json`).
- `src/even/catalog.py` — physical store split is now real, not just a schema
  contract:
  - `CATALOG_USER_VERSION` bumped `10 -> 11` (entity tables removed from the
    current store); `LEGACY_CATALOG_USER_VERSION = 10` names the pre-split
    shape. New `STATE_USER_VERSION = 1` for the state store.
  - `create_catalog()` now creates/validates *both* physical files. If the
    current store is still a v10 monolith (entity tables present,
    `user_version == 10`), it runs `_migrate_v10_to_split_store()` first, in
    the order plan.md specifies: create state schema -> copy entity/review
    rows (`INSERT OR IGNORE`, idempotent) -> verify row counts match ->
    abort on any **accepted** `entity_evidence_links` row whose ref no longer
    resolves (`_links_with_unresolvable_ref`, statuses={"accepted"}) ->
    quarantine-and-report the same check for proposed/rejected/deferred links
    (reported in `quarantined_links`, never rewritten or dropped) -> record
    the migration (`schema_migrations`, upsert keyed by `migration_id`) ->
    drop the entity tables from the current store and bump its
    `user_version`. Every step before the final drop is idempotent, so an
    interruption at any point resumes correctly on the next `create_catalog()`
    call: `_is_legacy_v10_monolith()` gates re-entry into the migration path,
    and it only returns `True` while the drop step hasn't happened yet.
  - Occurrence pinning (the plan's "pin current-at-migration occurrences with
    audit/trust markers" sub-step) is **not** implemented here — it requires
    Milestone 2's `evidence_occurrences` table, which doesn't exist yet. Every
    migrated `entity_evidence_links` row keeps its v10 logical ref verbatim;
    the migration report's `trust_note` states this explicitly
    (`MIGRATION_TRUST_NOTE`).
  - `wipe_catalog(*, include_state=False, force=False)`: ordinary wipe only
    ever touches `catalog_path()`; `--include-state --force` is required to
    also destroy `state_path()`, and the call reports the accepted-row counts
    (`state_row_counts_destroyed`) it is about to destroy, captured *before*
    deletion.
  - Windows lock handling: `_wipe_store()` catches
    `(PermissionError, OSError)` around `path.unlink()` and returns a
    structured `{status: "locked", store, path, holder_category: "unknown",
    ...}` payload instead of a raw traceback. `holder_category` is honestly
    `"unknown"` — the categories the spec names (`viewer`/`engine`/
    `external`) aren't reliably determinable from Python without OS-specific
    handle enumeration, which is out of scope here.
  - Added `backup_state()`/`restore_state()` using SQLite's
    `Connection.backup()` API — the first use of that API in this repo (see
    Follow-Up Risks for a real bug found and fixed while wiring it up).
    `backup_state` refuses to overwrite an existing output unless `--force`;
    `restore_state` validates the backup's integrity/schema first, renames any
    existing state file to a timestamped recovery copy before restoring, and
    runs a post-restore cross-store integrity check
    (`_cross_store_integrity_check`, reports unresolved `entity_evidence_links`
    refs rather than rewriting them).
  - Added `catalog_status_report()`/`state_status_report()` (per-store) and
    `workspace_status_report()` (combined, used by `catalog status`).
  - Cross-dataset `ref:` columns in `catalog.yaml` (e.g. an entity table
    referencing another entity table) now only get a SQL `REFERENCES` clause
    when the ref's dataset matches the table being created in
    (`_column_sql(..., dataset=...)`); a ref crossing into the other physical
    store is informational only, per the Reference Contract ("SQLite cannot
    enforce foreign keys across database files").
- `src/even/entities.py`: every entity/review-table connection switched from
  `catalog_connection` to `state_connection` (mechanical, all 8 call sites —
  this module only ever touches the 7 entity tables, confirmed by re-reading
  the whole file first).
- `src/even/references.py`: `resolve_ref()` now routes by the ref's dataset
  segment (`_DATASET_CONNECTIONS = {"corpus_cache": catalog_connection,
  "corpus_state": state_connection}`) instead of hardcoding `corpus_cache`
  and rejecting everything else.
- `src/even/cli.py`: `catalog wipe` gained `--include-state`/`--force`;
  `catalog status` now reports both stores via `workspace_status_report()`;
  added `catalog backup-state <output> [--force]` and
  `catalog restore-state <backup> --force`. `_base_payload` now includes
  `state_path` alongside `catalog_path`.
- `tests/test_v10_migration.py` (new): builds a populated pre-split fixture
  directly with `_apply_schema` (the split loader can no longer produce a v10
  shape) and proves: full migration without row loss; idempotent re-run;
  resume after an interruption simulated right before the drop step; an
  unresolvable **accepted** link aborts migration and leaves the current
  store untouched; an unresolvable **proposed** link is quarantined and
  reported but migration still completes.
- `tests/test_parse_evidence_drift.py`: split the old single wipe-protection
  xfail test in two, since Milestone 1 fixed half of it —
  `test_ordinary_wipe_preserves_entity_and_link_rows` is now a real passing
  test (entity/link rows survive ordinary wipe); the narrower remaining gap
  (accepted evidence still lives only in the wipeable current store, so it
  stops hydrating once wiped) is
  `test_ordinary_wipe_still_loses_evidence_hydration_until_occurrence_ledger`,
  still `xfail`, now citing Milestone 2/OP-002 instead of Milestone 1/OP-004.
- `src/web/src/lib/catalog.ts`: replaced the single module-level cached
  connection + `catalog()` getter with short-lived, per-call connections via
  `withCatalog(fn)`/`withState(fn)` (open, run `fn`, close, every call) — a
  cached connection would block `catalog wipe`/`backup-state`/`restore-state`
  on Windows while `even serve` is running, which is exactly the failure mode
  this milestone exists to close. Added `statePath()`.
- `src/web/src/pages/index.astro`: the Overview page's Entities section was
  already reading `entities`/`entity_aliases`/`entity_evidence_links`/
  `review_tasks` directly from the catalog connection — these tables just
  moved to the state store, so this would have silently shown "n/a" under the
  misleading "this catalog predates N tables, run wipe && create" message
  (which doesn't apply and wouldn't fix anything). Split into
  `catalogAvailable`/`stateAvailable` with distinct messaging: durable state
  being entirely absent now gets its own explanation (a separate, protected
  file that ordinary wipe never touches; run `catalog create` to
  create/migrate it) instead of being conflated with an old current-store
  schema.
- Updated `tables.ts`, `sources/roots.astro`, `sources/items.astro`,
  `api/reveal.json.ts` to the new `withCatalog` API (mechanical, no behavior
  change — none of these touch state-store tables).

### Verification

- `python -m pytest tests/ -q -rxX`: `100 passed, 2 xfailed`, both xfails
  narrowed to the Milestone 2 gap (occurrence pinning / evidence hydration
  after wipe), no unexpected failures.
- `python -m ruff check src tests evaluation`: clean.
- Manual `create_catalog()` smoke test against a real populated legacy
  workspace (this repo's own dev `.cache/`, which predated Milestone 1):
  migrated cleanly, `journal_mode` verified `wal` on both files afterward,
  re-running `create_catalog()` is a no-op (no `migration` key in the
  result).
- Manual end-to-end backup/restore/wipe smoke test (isolated temp workspace,
  proper `chdir` isolation — see Follow-Up Risks for why `os.environ` alone
  isn't enough): `add_entity` -> `backup_state` -> `wipe_catalog(
  include_state=True, force=True)` (confirmed `state_row_counts_destroyed`
  reports the row before deleting it) -> `restore_state(force=True)` ->
  `list_entities()` shows the entity again, `integrity.unresolved_count == 0`.
- CLI smoke tests: `even catalog status` (dual-store payload with
  `state_path`), `even catalog wipe --help`, `even catalog backup-state
  --help`, `even catalog restore-state --help`.
- Web viewer: `npx astro check` (0 errors) and `npx astro build` (clean) both
  before and after a real bug fix (see Follow-Up Risks). Ran the built server
  (`node dist/server/entry.mjs`) against three real workspaces and fetched
  every route with `curl`, inspecting the actual rendered HTML/JSON:
  - this repo's real dev `.cache/` (both stores present, populated): Overview
    renders real counts from both stores including `1` entity from
    state.sqlite, `/sources/roots`, `/sources/items`, and
    `/api/table/source_items.json` all return real rows.
  - a fresh workspace with `catalog.sqlite` but no `state/` directory at all:
    Overview renders the new "no durable state store found" warning and `n/a`
    for every entity stat, HTTP 200, no crash.
  - re-verified the golden-path workspace again after the `statValue` fix to
    confirm no regression.

### Follow-Up Risks

- **Real bug found via manual testing, fixed in this milestone**: the first
  `backup_state()` implementation wrapped the source connection in a manual
  `BEGIN IMMEDIATE` before calling `sqlite3.Connection.backup()`, intending to
  get a "consistent read transaction." This deadlocks — Python's `backup()`
  retries against the SQLite Online Backup API and never resolves against a
  lock held by its own connection's uncommitted transaction. Reproduced in
  total isolation (a 15-line standalone script outside this codebase) to
  confirm it wasn't a project-specific bug, then fixed by opening the source
  with `mode=ro` and dropping the manual transaction entirely — `backup()`
  already takes its own internally consistent snapshot. If this pattern is
  copied elsewhere, it will hang, not error, which makes it easy to mistake
  for a slow query rather than a deadlock.
- **Real bug found via manual browser-equivalent testing, fixed in this
  milestone**: `index.astro`'s `statValue(value: number | null)` crashed with
  `TypeError: Cannot read properties of undefined (reading 'toLocaleString')`
  whenever the state store was entirely absent, because `counts[table]` for
  state-store tables was never assigned at all in that case (`undefined`),
  not `null` — and `statValue` only special-cased `null`. Fixed by
  initializing every table's `counts` entry to `null` up front (so a store
  being unavailable is indistinguishable from "table missing" at the render
  layer) and hardening `statValue` to also treat `undefined` as `n/a`. This
  was only caught by actually running the built server against a
  state-absent workspace and fetching the page — `astro check`/`astro build`
  both passed cleanly with the bug still present, since it's a runtime-data-
  shape issue, not a type error the TypeScript compiler can see through a
  plain `Record<string, number | null>` annotation.
- Debugging the above `backup_state` hang cost real time because of an
  unrelated environment trap: the repo root has a `.env` file setting
  `EVEN_CACHE`, which `even.paths._configured_value` checks *before*
  `os.environ` — so ad hoc `python -c "os.environ['EVEN_CACHE']=...; ..."`
  smoke tests silently operated on the shared repo-local `.cache/` instead of
  the intended temp directory. `tests/conftest.py`'s `isolate_even_paths`
  fixture avoids this correctly (`monkeypatch.chdir(tmp_path)`); ad hoc
  manual scripts must `os.chdir()` into an empty temp directory too, not just
  set the env var, or they will silently share state with the real dev
  workspace.
- `holder_category` in locked-store errors (wipe/restore) is always
  `"unknown"` today — genuinely and honestly, since Python has no portable
  way to identify which process holds a Windows file lock without extra
  native tooling. If this matters more later, `pywin32`/`psutil`-based handle
  enumeration would be the next step, but it's speculative until someone
  actually needs to distinguish "the viewer has it open" from "some unrelated
  process has it open."
- The `src/even/semantic.py` `importlib.util` latent bug noted in Milestone
  0's implementation log is still unfixed (still out of scope; still worked
  around locally where it matters).

## Milestone 0 — Contract, baseline, and failing trust proof

### Changes

- Updated `specifications/corpus-cache-cli/spec.md` ahead of runtime code, per
  the plan's ordering rule: rewrote the Workspace Storage, Catalog, Reference,
  and Entity contracts for the two-store/pin-at-write/append-only-review model,
  and added four new sections — Retention And Collectibility, Journal Mode And
  Cross-Store Write Contract, Migration Trust Contract, Orphaned Logical
  Reference Contract — mirroring `plan.md`'s Target Data Contract and
  Reference And Compatibility Contract. Each new/changed section states
  inline where behavior is still target-only versus already live, so the spec
  does not claim unimplemented behavior is current.
- Split `catalog.yaml`'s single `corpus_cache` dataset into two:
  `corpus_cache` (21 current/rebuildable tables) and `corpus_state` (the 7
  existing Layer-4 entity tables). Fixed the 6 intra-entity `ref:` strings
  that pointed at `corpus_cache.entities.entity_id` to `corpus_state.entities.
  entity_id` for contract correctness (no SQL behavior change — `catalog.py`'s
  `_parse_ref` already discards the dataset segment when building `REFERENCES`
  clauses).
- `src/even/catalog.py`: `load_catalog_tables()` now takes an explicit
  `dataset: str` argument (raises `ValueError` on an unknown name) instead of
  hardcoding `datasets[0]`. Added `load_all_catalog_tables()` — the merge of
  both datasets — and switched `create_catalog()`/`catalog_status_report()` to
  it, since the physical `state/state.sqlite` split is Milestone 1's job; for
  now both datasets are still created in and reported from the single
  existing `catalog.sqlite` file, so current runtime behavior is unchanged.
  Updated the three call sites in `references.py` and the test suite
  (`test_routing.py`, `test_config.py`, `test_catalog_schema.py`) to pass an
  explicit dataset.
- Added `tests/test_catalog_schema.py::test_entity_layer_tables_live_only_in_corpus_state_dataset`
  and `::test_load_catalog_tables_rejects_unknown_dataset` to lock in the
  dataset split.
- Added `tests/test_parse_evidence_drift.py` with the two Milestone 0
  regression tests:
  - `test_accepted_link_survives_reparse_to_changed_source` — proves an
    accepted `entity_evidence_links` row silently resolves to a reparsed
    source's new content today, because `document_objects.object_id`
    (`even.parse._stable_id("obj", doc_id, "paragraph", "0")`) is derived only
    from `doc_id`, never content, and reparse does `DELETE`+`INSERT` under the
    same `object_id`.
  - `test_ordinary_wipe_preserves_accepted_link_and_evidence` — proves
    `catalog wipe` destroys accepted Layer-4 rows today, because it
    unconditionally `unlink()`s the single `catalog.sqlite` file.
  - Both are marked `@pytest.mark.xfail(strict=True, ...)` citing the
    Milestone/OP that fixes them, so the suite stays green while the gap
    stays visible and cannot be silently forgotten (`strict=True` fails loudly
    if a future milestone's fix makes them pass without removing the marker).
- Added `evaluation/` with the Milestone 0 deterministic fixture/query/
  judgment format: a two-root, four-document text corpus
  (`evaluation/datasets/milestone0/root-{a,b}/`) with one deliberately
  cross-root query and one deliberately cross-root judgment set, a runner
  (`evaluation/runners/run_milestone0_baseline.py`) that seeds evidence via
  `even.parse._write_parsed_document` directly (bypassing Docling) and fakes
  semantic embeddings/summaries the same way `tests/test_routing.py` already
  does (bypassing fastembed model downloads and Ollama), and the committed
  pre-change baseline report `evaluation/reports/milestone0-baseline.json`.
  See `evaluation/README.md` for the format and determinism rationale.

### Verification

- `python -m pytest tests/test_parse_evidence_drift.py --runxfail -q` — both
  new tests fail with the exact predicted `AssertionError` (revision B content
  overwrote revision A; `show_entity` returns `not_found` after wipe) before
  the `xfail` marker was added; see `test.md` for the captured output.
- `python -m pytest tests/ -q -rxX`: full suite green, `2 xfailed` (the two
  new regression tests), no unexpected failures.
- `python -m ruff check src tests evaluation`: clean.
- `python evaluation/runners/run_milestone0_baseline.py` run twice; the two
  `evaluation/reports/milestone0-baseline.json` outputs are byte-identical
  (`diff` clean), confirming determinism.
- Manually confirmed `catalog create`/`catalog status` still report the same
  single-file, same-table-set behavior after the `catalog.yaml` split (all
  pre-existing catalog/entity/routing tests pass unchanged in shape).

### Follow-Up Risks (Milestone 0)

- `src/even/semantic.py`'s `_semantic_runtime_status()` calls
  `importlib.util.find_spec` without importing the `importlib.util` submodule
  itself; this only surfaces as `AttributeError` in a fresh process where
  nothing else has imported `importlib.util` yet (pytest runs are unaffected
  because some other import path pulls it in first). The evaluation runner
  works around it locally (`import importlib.util` at the top of the script).
  Worth a one-line fix in `semantic.py` in a later milestone; out of scope
  here since it isn't part of Milestone 0's task list.
- The evaluation fixture corpus is intentionally tiny (2 roots, 4 documents),
  so routed search mostly reports `route_status: fallback_all_scopes` in the
  baseline report — the router correctly recognizes a corpus this small as
  too weak/small to route confidently and falls back to exhaustive. That is
  expected, real signal for this fixture size, not a bug; a larger fixture
  would be needed to observe non-fallback routing behavior in a future
  milestone's baseline.
- Milestone 0 leaves the physical `state/state.sqlite` store, WAL pragmas,
  and all runtime behavior described in the new spec sections unimplemented
  by design — those are Milestones 1-4. The two `xfail`-marked regression
  tests are the tracked proof that this is still open.
