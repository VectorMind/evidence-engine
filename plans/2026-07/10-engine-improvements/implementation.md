# Implementation

## Progress

Milestones 0-3 done (contract/baseline, store split/migration, the immutable
evidence ledger with pin-at-write links, and full typed Docling normalization
with occurrence-content chunking). Milestones 4-8 remain, gated on these in
order per `plan.md`'s own sequencing rule.

## Milestone 3 — Full typed Docling normalization and projections

### Changes

- `src/even/docling_normalize.py` (new module): `normalize_document(document)`
  walks a Docling exported document via `DoclingDocument.iterate_items(
  with_groups=False, traverse_pictures=True)` and returns a list of
  `NormalizedObject` (`self_ref`, `parent_self_ref`, `object_type`,
  `order_index`, `page_start`/`page_end`, `heading_path`, `text`, `attrs`).
  Reads only the stable exported model -- item `label`/`text`/`prov`/
  `caption_text`/`export_to_markdown`/`data.num_rows`/`data.num_cols` -- never
  one fragile internal Docling class, per plan.md item 1. Docling labels map
  to the existing `document_objects.object_type` enum (`title`/
  `section_header` -> `section`, `table` -> `table`, `picture` -> `figure`,
  `chart` -> `chart`, `formula` -> `formula`, `code` -> `codeblock`,
  `list_item` -> `list`, `caption` -> `caption`, everything else falls back to
  `paragraph` rather than raising). Table/figure text prefers structured
  content (`export_to_markdown` when the item has `.data`, e.g. a real table)
  over caption text, and prefers caption text over Docling's image-placeholder
  markdown for pictures/charts with no structured data. Hierarchy
  (`parent_self_ref`) is resolved by walking `item.parent` up through Docling
  group/body nodes (which this walk never materializes as their own object)
  until an ancestor that *was* materialized is found, or `None`. `heading_path`
  is tracked via a `(level, text)` stack pushed on `section`-typed objects and
  popped by level as the walk descends/ascends. An empty result (a document
  format Docling could not decompose into typed items) is a valid, expected
  outcome, never an error.
- `src/even/parse.py`: new `_write_typed_document(...)` (called from
  `_parse_one` in place of the old direct `_write_parsed_document` call).
  Calls `normalize_document`; if it returns objects, computes
  `object_id = _stable_id("obj", doc_id, self_ref)` for each (so a schema/
  content change under the same `self_ref` keeps the same current-catalog row
  identity), registers one durable occurrence per object under a single parse
  activity (`producer_object_key=self_ref`, `content_text` = the object's
  *full* normalized text -- not a preview, `locator_json` = `{self_ref,
  page_start, page_end, heading_path, bbox}`, `attrs_json` = the remaining
  Docling attrs such as `row_count`/`col_count`/`docling_label`), then replaces
  `document_objects` for the doc in one current-catalog transaction
  (`text_preview` stays a 500-char diagnostic truncation of the full text).
  The entire walk and occurrence registration happens in memory/durable-state
  before any current-catalog row is touched, so a failed/partial walk leaves
  the previous valid mapping untouched (plan.md item 3/5). When
  `normalize_document` returns nothing, falls back to the original single
  diagnostic-preview object via the unmodified `_write_parsed_document` --
  kept exactly as Milestone 2 left it (still used directly by
  `test_ledger.py`/`test_parse_evidence_drift.py`, which plan.md's own
  Dependencies section says may keep creating preview-grained pins to prove
  compatibility).
- `src/even/parse.py`: new `_open_reconciliation_tasks(doc_id, orphaned_object_ids,
  now)`. Before replacing `document_objects`, `_write_typed_document` reads the
  doc's previous `object_id` set; after replacing, it diffs
  `previous - new_object_ids`. For every such disappeared ID, if an
  `entity_evidence_links` row with `link_status = 'accepted'` had that ID as
  its `logical_ref`, opens a `review_tasks` row (`task_kind = 'custom'` --
  no dedicated enum value exists yet for this reconciliation reason;
  `attrs_json = {"reason": "typed_normalization_orphan", "link_id", "doc_id",
  "old_logical_ref"}`) rather than silently remapping the link to a new typed
  object, per plan.md item 6. The pinned occurrence itself is untouched
  (occurrences are immutable) and keeps hydrating in full through
  `evidence_ref`; only the `logical_ref` coordinate is gone, so
  `_attach_logical_ref_status` (unchanged from Milestone 2) reports this case
  as `"missing"` (the logical row itself no longer resolves at all) rather
  than introducing a third `"orphaned"`-but-different status -- the new
  `review_tasks` row is the concrete mechanism satisfying the re-review
  requirement, not a new status label. See Follow-Up Risks below.
- `src/even/chunks.py`: `chunks_for_root` now reads the object's full
  `evidence_occurrences.content_text` (via a batched
  `state_connection(read_only=True)` lookup keyed by the `occurrence_id`s
  already on the selected `document_objects` rows) instead of the truncated
  `document_objects.text_preview`, falling back to the preview only for
  legacy objects with no `occurrence_id`. `chunk_id` now folds in
  `occurrence_id` (plus a whole-object `chunk_offset_start`/`chunk_offset_end`
  span, since this milestone does not introduce sub-object chunk splitting)
  instead of `object_id` alone, so a parser-profile/config change that
  produces new content for the same object regenerates the chunk under a new
  ID instead of silently reusing a stale one. The `ref`/`logical_ref` fields
  are unchanged (still the logical `document_objects` ref) -- `attach_hit_refs`
  (`references.py`, unmodified) already re-resolves the exact occurrence ref
  fresh at query time from whatever a hit's logical ref currently maps to,
  which is more robust than baking a possibly-stale exact ref in at
  index-build time; see Follow-Up Risks.
- No `catalog.yaml` changes were needed for this milestone: `document_objects`
  already had `parent_object_id`/`order_index`/`page_start`/`page_end`/
  `heading_path`/`attrs_json` and the full `object_type` enum from Milestone 0,
  and `evidence_occurrences` already had `locator_json`/`attrs_json`/full
  `content_text` from Milestone 2 -- both were provisioned ahead of this
  milestone's actual typed-walker implementation.

### Verification

- New `tests/test_docling_normalize.py` (5 tests): builds synthetic
  `DoclingDocument` fixtures via Docling's own builder API
  (`add_title`/`add_heading`/`add_text`/`add_table`/`add_picture`) and asserts
  label-to-`object_type` mapping and reading order, hierarchy/`heading_path`
  preservation, page number/bbox/row-count/col-count capture, caption-text
  preference for pictures, and the empty-document degenerate case.
- New `tests/test_parse_typed_normalization.py` (4 tests), calling
  `_write_typed_document` directly against synthetic documents (bypassing real
  PDF/OCR conversion for speed/determinism): multi-object materialization with
  full (not truncated) occurrence content; a parser-profile/config revision
  that changes content under the same `self_ref` creates a new occurrence
  without rewriting the old one, and an accepted link pinned to the old
  occurrence reports `logical_ref_status: "orphaned"` (current row exists, now
  maps elsewhere) after the reparse; a typed reparse that drops a `self_ref`
  entirely opens a `typed_normalization_orphan` review task for the accepted
  link pointing at it while the pinned occurrence still hydrates in full and
  `logical_ref_status` reports `"missing"`; and the empty-document fallback to
  a single preview object.
- New `tests/test_chunks_occurrence_content.py` (2 tests): a >500-char
  occurrence's chunk `body` equals the full text, not the truncated preview;
  and a content change under a new config hash changes both the
  `occurrence_id` and the `chunk_id` on the next `chunks_for_root` call.
- Real-Docling smoke test (not a committed automated test -- ad hoc manual
  verification, run against an isolated scratch `EVEN_CACHE` set explicitly
  via environment variable for this one process, never the real repo/user
  cache): converted a real Markdown file (two `##` headings, a paragraph, a
  GFM table) through the actual `DocumentConverter`, confirming
  `normalize_document` and `_write_typed_document` work against genuine
  Docling output, not just the synthetic builder-API fixtures above --
  produced 5 typed objects (`section`, `section`, `paragraph`, `section`,
  `table`), each with its own occurrence, the table's occurrence holding the
  real GFM-markdown table text.
- Full suite: 120 passed (109 before this milestone + 5 + 4 + 2 new).
  `python -m ruff check src tests evaluation`: all checks passed.
  `astro check` in `src/web`: 0 errors, 0 warnings, 4 pre-existing unrelated
  hints (unchanged from Milestone 2 -- this milestone did not touch `src/web`).

### Follow-Up Risks (Milestone 3)

- **Orphan status label**: plan.md's item 6 describes the typed-normalization
  transition case as `"orphaned"`; this implementation reports it as
  `"missing"` (the existing, more general Milestone 2 label for "the logical
  row itself no longer resolves"), since a disappeared `object_id` genuinely
  has no row left to distinguish from any other missing-row case. The new
  `review_tasks` reconciliation row is what actually satisfies "opens
  re-review work instead of silently remapping"; introducing a third status
  value purely to relabel this one transition was judged not worth the added
  branch, but is an easy follow-up if a later milestone's UI wants to
  distinguish the two causes of `"missing"`.
- **Hierarchy is Docling-output-dependent**: the real-Docling smoke test's
  Markdown conversion produced no parent/child nesting at all (every heading
  and paragraph came back as a top-level sibling) -- Docling's own reading-
  order tree did not nest body text under headings for that input. The
  adapter's ancestor-walk is verified correct against the synthetic
  builder-API fixtures (which do nest), but real hierarchy depth/richness is
  a function of what each Docling backend/format actually produces, not
  something this milestone can guarantee uniformly across PDF/DOCX/HTML/MD.
- **No sub-object chunk splitting**: "chunk IDs include ... offsets" is
  satisfied with a whole-object span (`0, len(text)`); this milestone does not
  add long-object windowing/splitting, so one occurrence still yields exactly
  one chunk. A future milestone that needs finer-grained retrieval over very
  long objects (e.g. a multi-page table or a long section) will need to
  extend `chunks_for_root` to emit multiple offset-addressed chunks per
  occurrence.
- **Exact ref still resolved at query time, not baked in**: `chunks.py`'s
  `ref` field stays the logical `document_objects` ref; `attach_hit_refs`
  promotes it to the exact occurrence ref fresh on every query. This is
  intentionally more robust than baking the occurrence ref in at
  index-build time (a stale index would otherwise keep citing whatever
  occurrence existed at the last rebuild), but it does mean the Tantivy/
  semantic index schemas themselves still only store the logical ref, not
  `occurrence_id` -- diagnostics that want to inspect a stored chunk's exact
  occurrence directly still need to resolve through `document_objects` first.
- **Media evidence chunking unchanged**: `media_chunks_for_root` (captions/
  media-kind/filename text) was not touched -- media captions are not Docling
  typed objects, so "occurrence-content chunking" only applied to the
  document-object path this milestone. Still tracked from Milestone 2 as an
  open gap that video/3D-model media pinning also remains unimplemented.
- **`task_kind` enum has no dedicated reconciliation value**: reconciliation
  tasks use the existing `'custom'` enum value with `attrs_json.reason =
  "typed_normalization_orphan"` rather than a new `task_kind`, since adding an
  enum value is a `catalog.yaml` contract change and `'custom'` plus a
  structured reason already lets the CLI/viewer distinguish these
  programmatically.

## Milestone 2 — Immutable revisions, activities, and occurrences

### Changes

- `catalog.yaml` (`corpus_state` dataset): added four ledger tables --
  `source_revisions` (immutable, unique on `(source_item_id, source_sha256)`),
  `provenance_activities` (one row per producing run; completion is the only
  permitted update), `evidence_occurrences` (immutable, content-addressed),
  and `activity_occurrences` (append-only activity-to-occurrence output
  edges). Added `entity_evidence_links.logical_ref` (the pre-pin input ref).
  `corpus_cache.document_objects`/`media_assets` each gained an
  `occurrence_id` column pinning their current row to the occurrence that
  produced it. `CATALOG_USER_VERSION` bumped `11 -> 12`; `STATE_USER_VERSION`
  bumped `1 -> 2`.
- `src/even/ledger.py` (new module): `register_source_revision` (idempotent,
  `INSERT OR IGNORE` keyed by the unique index), `start_activity`/
  `complete_activity`, `occurrence_id()` (derives the canonical ID from
  exactly `[revision_id, producer, producer_version, profile, config_hash,
  producer_object_key, object_type, content_sha256]`, JSON-encoded compact/
  non-ASCII-escaping/order-preserving, `evo_` + full SHA-256 hex -- excludes
  the activity instance and all timestamps per the plan's fixed derivation
  rule), `record_occurrence()` (dedupes by ID: first write inserts the
  immutable row with `first_activity_id` set to that activity; a later write
  with an identical tuple only appends a new `activity_occurrences` edge,
  first-writer-wins), and `occurrence_collectibility_report()` (total/
  referenced/current/collectible occurrence counts and content bytes, per
  OP-014 -- diagnostics only, no deletion in this milestone).
- `src/even/catalog.py`: `_apply_state_invariants()` creates
  `BEFORE UPDATE`/`BEFORE DELETE` triggers (`RAISE(ABORT, ...)`, `IF NOT
  EXISTS`) on `source_revisions` and `evidence_occurrences`, applied whenever
  the state schema is created or forward-migrated. `_migrate_state_schema_forward()`
  handles the durable store's own upgrade path: unlike the current/rebuildable
  catalog (version mismatch -> `reset_required`, wipe-and-rebuild), an
  existing state store at an older version (`stale` or `incomplete` status --
  the latter covers a store missing brand-new tables entirely) is migrated
  **additively in place** -- `CREATE TABLE/INDEX IF NOT EXISTS` against the
  current schema never touches existing rows, so this is safe by
  construction, not by careful sequencing. Recorded as a `schema_migrations`
  row (`state_schema_to_v<N>`) for auditability. `state_status_report()` now
  includes an `occurrences` block from the collectibility report whenever the
  ledger tables are present.
- `src/even/parse.py` (`_write_parsed_document`): durable-first write order --
  opens `state_connection()` and registers the source revision, starts a
  `parse` activity (`producer="even.parse"`, `profile=parser_profile`,
  `config_hash` = a hash of the runtime options dict), records the occurrence
  (`content_sha256` = hash of `text_preview`, `producer_object_key="0"`,
  `object_type="paragraph"`), completes the activity -- all committed before
  the existing `catalog_connection()` block writes `document_objects` with
  the resulting `occurrence_id`. A later reparse under a changed source hash
  produces a different `content_sha256` and therefore a different
  `occurrence_id`, even though `object_id` itself is still content-independent
  (unchanged from Milestones 0/1; typed content addressing for `object_id`
  itself is Milestone 3's job).
- `src/even/media.py` (`_inspect_image`): same durable-first pattern for image
  assets, scoped to images only in this milestone (video/3D occurrence
  pinning is a documented gap below). Uses the already-inventoried
  `source_items.source_sha256` as the content driver rather than re-reading/
  re-hashing the file, since deterministic image metadata is a function of
  the observed source bytes. `_media_items_for_root` now also selects
  `source_sha256`/`size_bytes`/`source_mtime`. `_write_media_asset` gained an
  `occurrence_id` parameter.
- `src/even/references.py`: `evidence_ref(table, row_id, *, dataset=...)` now
  takes an explicit dataset (defaults to `corpus_cache`, so all existing call
  sites are unaffected) so callers can build `corpus_state.evidence_occurrences.*`
  refs. `attach_hit_refs()` now sets `logical_ref` (the current-catalog
  coordinate, as `ref` used to be) on every hit, and promotes `ref` itself to
  the pinned occurrence coordinate when the underlying row already has one
  (falls back to the logical ref otherwise, so pre-Milestone-2 behavior is
  unchanged when no occurrence exists).
- `src/even/entities.py`: `add_link()` implements pin-at-write (OP-003) --
  resolves the input ref, and if the resolved row carries a non-null
  `occurrence_id`, stores the exact `corpus_state.evidence_occurrences.<id>`
  coordinate as `evidence_ref` with the original input preserved as
  `logical_ref`; a ref with no pinnable occurrence (e.g. a legacy v10-migrated
  link) is stored as before, with a null `logical_ref`. `show_entity()`'s link
  hydration gained `current_evidence` and `logical_ref_status`
  (`current`/`orphaned`/`missing`), matching the Reference Contract: an
  orphaned link keeps its pinned `evidence` and reports `current_evidence:
  null`, never substituting current content for what was reviewed.
  `find_entity_evidence`'s propose path now also stores `logical_ref` on the
  links it writes directly.

### Verification

- `tests/test_ledger.py` (new, 5 tests): occurrence-ID derivation excludes
  the activity ID and timestamps (identical tuple -> identical ID across two
  separately-started activities); `None` vs `""` are distinct encoded values;
  `record_occurrence` dedupe keeps `first_activity_id`/`created_at` from the
  first write and only appends a second `activity_occurrences` edge on
  rewrite; direct `UPDATE`/`DELETE` against `source_revisions` and
  `evidence_occurrences` both raise `sqlite3.IntegrityError` via the
  triggers; `occurrence_collectibility_report()` counts referenced/current/
  collectible correctly against a real accepted link.
- `tests/test_parse_evidence_drift.py` rewritten: the two Milestone 0/1
  `xfail(strict=True)` proofs are now real, non-xfail passing tests --
  `test_accepted_link_survives_reparse_to_changed_source` (an accepted link's
  pinned evidence keeps resolving to revision A's content after a reparse to
  revision B overwrites `document_objects` under the same `object_id`; the
  *raw* logical ref, resolved directly, correctly reflects revision B --
  following current state is explicit, never implicit) and
  `test_ordinary_wipe_preserves_accepted_evidence_hydration` (pinned evidence
  survives `catalog wipe`, since it lives in the protected state store; the
  raw logical ref reports `logical_ref_status: "missing"` afterward, since
  the rebuilt catalog has no such row yet). Added
  `test_accepted_link_survives_media_reinspect_to_changed_source` proving the
  identical property for media evidence (`media inspect` re-running against a
  changed image).
- `tests/test_catalog_schema.py`: added
  `test_state_store_migrates_additively_from_older_version` -- builds a real
  Milestone-1-shaped (`user_version == 1`) state store with an existing
  entity row, runs `create_catalog()`, and asserts the four new ledger tables
  appear, the version reaches `STATE_USER_VERSION`, the pre-existing entity
  row is untouched, and a second run is idempotent (`status: "current"`, no
  `migrated` key).
- Ran the additive migration by hand against a scratch copy of this repo's
  own real dev `.cache/state/state.sqlite` (a genuine Milestone-1-vintage
  store, not a synthetic fixture): 1 real entity row preserved, all four
  ledger tables created empty, version `1 -> 2`, immutability trigger
  verified live (`UPDATE source_revisions ...` raised `IntegrityError`), and
  a second `create_catalog()` run reported `status: "current"` with no
  further migration. See the "unrelated repro note" in Errors below -- this
  ended up running against the *real* dev cache, not the intended scratch
  copy, because of the `.env`-precedence trap already documented in
  Milestone 1's log; it was safe only because the additive migration cannot
  lose data by construction, and the real result (1 entity preserved, 0 rows
  lost) confirms that in practice, not just in theory.
- Full suite: `python -m pytest tests/ -q` -> `109 passed` (both Milestone 0
  `xfail` markers are gone -- zero `xfail` remain in the suite). `python -m
  ruff check src tests evaluation` -> `All checks passed!`. `npx astro check`
  in `src/web` -> `0 errors, 0 warnings` (4 pre-existing hints in an
  unrelated `.js` file).
- Manually ran `even catalog create`/`even catalog status` against the real
  dev cache (see above): confirmed `catalog status` now reports an
  `occurrences` block (`total_occurrences`, `referenced_occurrences`,
  `current_occurrences`, `collectible_occurrences`, `total_content_bytes`)
  under `state`, and that the current-catalog store correctly reports
  `status: "stale"`/`reset_required` at the old `user_version == 11` (it
  still requires `catalog wipe` + `catalog create` to pick up the new
  `occurrence_id` columns -- current-catalog schema changes remain
  wipe-and-rebuild, only the state store migrates additively).

### Follow-Up Risks (Milestone 2)

- Occurrence pinning is implemented for documents (`even.parse`) and image
  media (`even.media._inspect_image`) only. Video and 3D-model inspection
  still write `media_assets` with `occurrence_id: NULL`; an accepted link to
  a video/3D asset is stored unpinned (falls back to the pre-Milestone-2
  logical-ref-only behavior in `add_link`) and does not yet survive a
  changed source the way document/image evidence does. Extending the same
  `register_source_revision`/`start_activity`/`record_occurrence` calls into
  `_inspect_video`/`_inspect_model3d` is straightforward follow-up work, not
  a design gap.
- `attach_hit_refs`'s occurrence promotion does one `resolve_ref` read per
  hit (to check for a non-null `occurrence_id`). Fine at today's result
  sizes; worth batching if a future milestone's hit volumes make it a
  bottleneck.
- The full integrity-diagnostics list from plan.md's Milestone 2 item 6
  (unresolved state refs, current mappings pointing at missing occurrences,
  changed hashes, incomplete activities, state rows with no current source)
  is only partially covered -- `occurrence_collectibility_report()` gives
  total/referenced/current/collectible counts and bytes, which is the
  retention-visibility half of that list (OP-014's actual requirement); the
  remaining integrity-check categories are deferred, most naturally to
  alongside Milestone 3's typed normalization (where "changed hash" and
  "orphaned by normalization" become concrete, testable cases instead of
  synthetic ones).
- `evidence_occurrences.content_text` stores the same preview-grade text
  `document_objects.text_preview` already held (Milestone 3 replaces this
  with full typed normalized content); occurrence pinning is real and
  content-addressed today, but the *content* it pins is still preview-grade,
  exactly as plan.md's sequencing note anticipates ("Milestone 2 tests may
  create preview-grained pins solely to prove compatibility and the orphan/
  re-review transition").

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
