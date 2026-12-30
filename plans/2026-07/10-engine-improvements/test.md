# Test Proof: Evidence Engine Trust, Structure, And Retrieval Improvements

Status: Milestones 0-3 implemented and proven below. Milestones 4-8 remain.

## Planning Checks

Read-only inspection on 2026-07-10 confirmed the plan is grounded in the
current implementation:

```powershell
rg -n "source_revision|evidence_occurrence|document_objects|valuable_items|entity_evidence|review_decision|review_tasks|recursive|RRF|BM25|image_store" src tests specifications catalog.yaml
rg -n "object_id|doc_id|_stable_id|DELETE FROM|INSERT INTO|text_preview" src/even/parse.py
rg -n "def review_target|UPDATE|review_tasks" src/even/entities.py
```

Actual planning findings:

- catalog schema/user version is `0.10` / `10` and stale catalogs require wipe;
- `catalog wipe` deletes the one `catalog/catalog.sqlite` file;
- parse uses a stable `obj` ID, deletes current document objects, and inserts
  one synthetic paragraph whose indexed content is a 500-character preview;
- entity evidence links store current catalog refs and hydrate the live row;
- review updates one target status without an append-only decision model or
  linked task transition;
- high-budget recursive behavior currently reports lower summary nodes but
  does not use them to restrict another proof search;
- cross-index FTS results are pooled by native score;
- pure image search enumerates all current compatible image stores;
- hybrid and representative-route RRF already exist and should be reused;
- the prior entity-runtime proof establishes persistence of Layer-4 rows across
  same-source rebuilds, not semantic immutability after source-content change.

Architecture review coverage:

- all structural diagrams use fenced Mermaid syntax; no ASCII architecture
  diagrams remain in `plan.md` or `architecture.md`;
- `architecture.md` compares current and target topology;
- semantic layers are mapped separately from physical stores;
- exact occurrence and current logical identities are illustrated;
- evidence production, review transactions, recursive text retrieval, image
  routing, and v10 migration flows are diagrammed;
- impact tables cover stores, references, budgets, commands, components,
  invariants, unchanged boundaries, and decisions requiring maintainer review.

## Review Incorporation

`review.md` was accepted as a plan-hardening review. `plan.md` now explicitly
covers:

- occurrence retention, the collectibility predicate, and growth diagnostics;
- WAL per store with no reliance on cross-file transaction atomicity;
- honest migration-time trust markers and legacy re-review flags;
- orphaned logical refs across preview-to-typed normalization;
- exact occurrence-ID derivation and first-writer activity semantics;
- calibrated-RRF room, multi-scope evaluation, and score-consumer audits;
- deterministic v10 `valuable_items` review migration and reviewer defaults;
- dataset-prefixed refs, Windows lock reporting, partial-migration viewer
  behavior, and rehearsed state restore.

## Implementation Proof Required

Populate this file milestone by milestone with:

- exact commands and environment variables;
- migration fixtures and pre/post row counts/checksums;
- source-change and wipe/rebuild provenance proof;
- typed-object fixtures and expected/actual hierarchy/locators;
- transaction fault-injection results;
- ranking/routing/image evaluation reports;
- full Python, Ruff, and applicable web test results;
- dependency skips, machine/model profiles, and remaining gaps.

Do not mark the packet complete from the planning checks above.

## Milestone 0 Proof (2026-07-11)

Environment: Windows, `python` from the repo's active virtualenv
(`docling`, `tantivy`, `fastembed`, `lancedb` all importable — no dependency
skips were needed for this milestone's proof).

### Trust-gap regression, captured failing before the `xfail` marker was added

Command: `python -m pytest tests/test_parse_evidence_drift.py --runxfail -q`

```
FAILED tests/test_parse_evidence_drift.py::test_accepted_link_survives_reparse_to_changed_source
AssertionError: accepted link must keep resolving to the reviewed revision A content, not whatever the current reparse wrote
assert 'revision B content' == 'revision A content'

FAILED tests/test_parse_evidence_drift.py::test_ordinary_wipe_preserves_accepted_link_and_evidence
AssertionError: ordinary wipe must not delete durable entity/review rows
assert 'not_found' == 'ok'

2 failed in 2.20s
```

Both failures are for the exact predicted reason: `object_id` is
content-independent (`even.parse._stable_id("obj", doc_id, "paragraph",
"0")`), so a reparse silently swaps the content an accepted link resolves to;
and `wipe_catalog()` unconditionally deletes the single `catalog.sqlite` file,
including Layer-4 entity/review rows. This satisfies Milestone 0's gate:
"the semantic-drift test fails for the verified reason."

With the `xfail(strict=True)` markers in place (command:
`python -m pytest tests/test_parse_evidence_drift.py -q -rxX`):

```
XFAIL tests/test_parse_evidence_drift.py::test_accepted_link_survives_reparse_to_changed_source - Milestone 0 trust-gap proof: ...
XFAIL tests/test_parse_evidence_drift.py::test_ordinary_wipe_preserves_accepted_link_and_evidence - Milestone 0 trust-gap proof: ...
2 xfailed in 2.23s
```

### Full suite and lint

- `python -m pytest tests/ -q -rxX` → `94 passed, 2 xfailed, 50 warnings in
  40.24s`. No unexpected failures; the two xfails above are the only
  non-passing outcomes and are intentional Milestone 0 proof artifacts.
- `python -m ruff check src tests evaluation` → `All checks passed!`.

### `catalog.yaml` dataset split sanity

```
python -c "
import yaml
data = yaml.safe_load(open('catalog.yaml', encoding='utf-8'))
for d in data['datasets']:
    print(d['name'], len(d['tables']), [t['name'] for t in d['tables']])
"
```
→ `corpus_cache 21 [...]`, `corpus_state 7 ['entities', 'entity_aliases',
'entity_evidence_links', 'entity_classifications', 'entity_attributes',
'entity_relationships', 'review_tasks']`. `catalog create`/`catalog status`
behavior is unchanged (verified via the full `test_catalog_schema.py`,
`test_routing.py`, `test_config.py`, `test_entities.py` runs above), since
Milestone 0 intentionally still applies both datasets to the single existing
`catalog.sqlite` file.

### Evaluation baseline

Command: `python evaluation/runners/run_milestone0_baseline.py`, run twice
consecutively; `diff` between the two `evaluation/reports/
milestone0-baseline.json` outputs was empty — confirmed deterministic.

Report summary (4-document, 2-root fixture; full report committed at
`evaluation/reports/milestone0-baseline.json`): exhaustive, hybrid, and all
three routed budgets (`low`/`mid`/`high`) reach recall@5/recall@20/nDCG@10/
MRR of `1.0` on all four queries, including the two deliberately cross-root
queries (`q1_northwind_drifter_recovery`, `q4_reef_point_breach`). Routed
search reports `route_status: fallback_all_scopes` for most budget/query
combinations — expected for a fixture this small, since the router correctly
treats a 2-root/4-document corpus as too weak to route confidently and falls
back to exhaustive search rather than guessing; see `implementation.md`'s
Follow-Up Risks. This is the pre-change baseline future milestones must not
regress without documented justification.

### Gaps intentionally left open by Milestone 0

- No runtime behavior changed: `state/state.sqlite`, WAL pragmas, occurrence
  pinning, transactional review, and everything else in the newly-written
  spec sections remain unimplemented until Milestones 1-4. The two `xfail`
  tests are the tracked proof.
- The `importlib.util` latent bug in `src/even/semantic.py` (see
  `implementation.md`) was worked around in the evaluation runner, not fixed
  in production code — out of scope for this milestone's task list.

## Milestone 1 Proof (2026-07-11)

Environment: same as Milestone 0 (Windows, active virtualenv,
`docling`/`tantivy`/`fastembed`/`lancedb` all importable). Web viewer checks
additionally used the project's Node/npm toolchain
(`src/web/node_modules` already installed).

### v10 -> split-store migration

`tests/test_v10_migration.py` (5 tests, all real assertions, no xfail):

```
python -m pytest tests/test_v10_migration.py -q
.....
5 passed in 3.96s
```

Covers: full migration without row loss (source/destination counts equal for
every entity table, `entities`/`entity_evidence_links`/`review_tasks` rows
readable via `even.entities.show_entity` after migration); idempotent re-run
(second `create_catalog()` call reports `status: current` with no
`migration` key, row count unchanged); resume after an interruption
simulated right before the drop step (state populated + migration recorded,
current store still a v10 monolith, then `create_catalog()` finishes the
drop without duplicating state rows); an unresolvable **accepted** link
aborts migration (`status: failed`, `error_kind:
unresolvable_accepted_link`, current store left untouched at
`user_version == 10`); an unresolvable **proposed** link is quarantined and
reported (`quarantined_links`) but migration still completes and the link
row is still copied.

Also manually verified against a real, previously-existing legacy workspace
(this repo's own dev `.cache/`, created before this milestone's code
existed):

```powershell
python -c "from even.catalog import create_catalog; import json; print(json.dumps(create_catalog(), indent=2))"
```

First run: `status: current`, `migration.status: completed`,
`migration.row_counts` all `{source: N, destination: N}` (no loss),
`trust_note` present and honest about the migration-time-only trust
baseline. Re-running the same command: `status: current`, no `migration`
key (idempotent). `journal_mode` reported `wal` on both `catalog.sqlite` and
`state.sqlite` afterward.

### WAL verification

Both stores explicitly report `journal_mode` in their status payloads;
confirmed `wal` on a freshly created workspace, and confirmed the fix that
makes an *already-current* store (created before this milestone, still in
default rollback-journal mode) get WAL applied retroactively on the next
`create_catalog()` call rather than only on first creation (this was a real
gap caught while testing — see `implementation.md` Follow-Up Risks).

### Backup / restore / wipe --include-state

Isolated end-to-end script (proper `os.chdir()` into an empty temp
directory — see `implementation.md` for why plain `os.environ` assignment
isn't sufficient given the repo's own `.env` file):

```
STEP backup_state
BACKUP ok 139264
STEP wipe_catalog include_state
WIPE wiped {'entities': 1, 'entity_aliases': 0, 'entity_evidence_links': 0, 'entity_classifications': 0, 'entity_attributes': 0, 'entity_relationships': 0, 'review_tasks': 0}
STEP restore_state
RESTORE ok {'status': 'ok', 'links_checked': 0, 'unresolved_refs': [], 'unresolved_count': 0}
STEP list_entities
ENTITIES_AFTER_RESTORE {'entities_returned': 1} ['Test Org']
```

Confirms: `backup_state` produces a valid standalone SQLite file;
`wipe_catalog(include_state=True, force=True)` reports the exact accepted-row
counts it is about to destroy *before* destroying them; `restore_state`
validates the backup, restores it, and runs a cross-store integrity check
with zero unresolved refs; the restored entity is readable again through the
normal entity runtime.

A first implementation of `backup_state` deadlocked (see
`implementation.md` for the root cause and fix); this transcript is from the
corrected version.

### Full suite, lint, and CLI

```
python -m pytest tests/ -q -rxX
100 passed, 2 xfailed in 49.08s
```

Both xfails are narrower than Milestone 0's: `test_ordinary_wipe_preserves_entity_and_link_rows`
(new, real pass) proves entity/link survival; the remaining xfail
(`test_ordinary_wipe_still_loses_evidence_hydration_until_occurrence_ledger`)
is scoped specifically to evidence hydration, which needs Milestone 2.

```
python -m ruff check src tests evaluation
All checks passed!
```

CLI: `even catalog status`, `even catalog wipe --help`, `even catalog
backup-state --help`, `even catalog restore-state --help` all inspected
manually; flags and help text match the implementation.

### Web viewer

```
cd src/web && npx astro check
Result (19 files): 0 errors, 0 warnings, 4 hints
npx astro build
✓ built cleanly
```

Ran the actual built server (`node dist/server/entry.mjs`) against three
workspaces and fetched every route with `curl`, inspecting real rendered
output (not just typecheck):

1. This repo's real dev `.cache/` (both stores present and populated):
   Overview's Entities section renders `1` (from `state.sqlite`) instead of
   the pre-fix `n/a`-with-misleading-warning; `/sources/roots`,
   `/sources/items`, and `/api/table/source_items.json` all returned real
   rows unaffected by the store split.
2. A workspace with `catalog.sqlite` present but `state/` entirely absent:
   before the `statValue` fix, this crashed the whole page with
   `TypeError: Cannot read properties of undefined (reading
   'toLocaleString')` (caught in the server log, not the HTTP response —
   `curl` reported a truncated/partial response). After the fix: HTTP 200,
   the new "no durable state store found ..." warning renders, every entity
   stat shows `n/a`, nothing else on the page is affected.
3. Re-verified the first workspace again after the fix to confirm no
   regression on the golden path.

### Gaps intentionally left open by Milestone 1

- Occurrence pinning during migration (plan.md's "pin current-at-migration
  occurrences with audit/trust markers" sub-step) is not implemented — it
  depends on Milestone 2's `evidence_occurrences` table. Migrated
  `entity_evidence_links` rows keep their v10 logical ref verbatim; this is
  stated in the migration's `trust_note` and in
  `test_ordinary_wipe_still_loses_evidence_hydration_until_occurrence_ledger`.
- `holder_category` on locked-store errors is always `"unknown"` — see
  `implementation.md` for why this is an honest limitation, not a stub.
- Fault-injection testing of a dual-store write failing *between* the
  durable commit and the current-mapping update (the "durable-first,
  idempotent-current" pattern the spec requires) is not covered yet: no
  runtime code in this milestone actually performs a dual-store write of
  that shape (the migration's copy step is durable-store-only until the
  final drop; ordinary entity/review writes are state-store-only). This
  becomes exercisable once Milestone 2 introduces real dual-store producer
  writes (revision + occurrence in state, then current-mapping update in
  catalog).

## Milestone 2 Proof (2026-07-11)

### Occurrence-ID derivation, dedupe, immutability, collectibility

`tests/test_ledger.py` (new, 5 tests), run in isolation first:

```
$ python -m pytest tests/test_ledger.py tests/test_parse_evidence_drift.py -q
.........
9 passed in 7.82s
```

Covers: `occurrence_id()` excludes the activity ID and all timestamps (two
separately-started activities against the identical
revision/producer/profile/config/object/content tuple derive the same ID);
`None` vs `""` encode to distinct JSON values (`null` vs `""`), so they are
not conflated; `record_occurrence()`'s first-writer-wins dedupe (a second
write with the identical tuple leaves `first_activity_id`/`created_at`
untouched and only appends a new `activity_occurrences` edge -- both
activities' edges are present afterward); direct `UPDATE`/`DELETE` against
`source_revisions` and `evidence_occurrences` both raise
`sqlite3.IntegrityError` (the `BEFORE UPDATE`/`BEFORE DELETE` triggers);
`occurrence_collectibility_report()` reports `total_occurrences: 1`,
`referenced_occurrences: 1`, `current_occurrences: 1`,
`collectible_occurrences: 0` for one occurrence that is both linked and
currently mapped.

### Accepted-link drift proof, no longer xfail (document and media)

`tests/test_parse_evidence_drift.py` rewritten -- the Milestone 0/1
`xfail(strict=True)` markers are gone; both are now real passing assertions
of the actual fixed behavior, plus a new media-evidence variant:

- `test_accepted_link_survives_reparse_to_changed_source`: writes revision A
  (`text_preview="revision A content"`), accepts a link to it (`add_link`
  returns `evidence_ref` starting with `corpus_state.evidence_occurrences.`
  and `logical_ref` equal to the original `document_objects` coordinate),
  reparses to revision B under the same `object_id` (confirmed still
  content-independent, unchanged from Milestone 0/1), then asserts: (a) the
  *raw* logical ref, resolved directly, now correctly returns revision B's
  content (following current state is an explicit read, not a bug); (b) the
  link's pinned `evidence` (via `show_entity`) still returns revision A's
  `content_text`; (c) `logical_ref_status` reports `"orphaned"` (the logical
  row exists but no longer maps to the pinned occurrence) with
  `current_evidence: null`, matching the Reference Contract exactly.
- `test_ordinary_wipe_preserves_accepted_evidence_hydration`: accepts a link,
  runs `catalog wipe`, and asserts the pinned evidence still hydrates with
  revision A's content, while `logical_ref_status` is `"missing"` (the
  current-catalog row is gone entirely, a different case from `"orphaned"`).
- `test_accepted_link_survives_media_reinspect_to_changed_source`: same
  proof for a real Pillow-backed image asset -- inspects an image, accepts a
  link (`evidence_ref` again pins to `evidence_occurrences`), overwrites the
  source file with different pixel content, reinspects (confirms
  `asset_id` is still unchanged/content-independent, but the row's
  `occurrence_id` changes), and asserts the link's pinned `evidence`
  (`occurrence_id`) still equals the *original* occurrence, with
  `logical_ref_status: "orphaned"`.

### Additive state-store forward migration (real data, not just fixtures)

`tests/test_catalog_schema.py::test_state_store_migrates_additively_from_older_version`:
builds a real Milestone-1-shaped state store (`user_version == 1`, only the
8 original tables) with one entity row, runs `create_catalog()`, and asserts
the four new ledger tables now exist, `user_version == STATE_USER_VERSION`
(2), the entity row is untouched, and a second `create_catalog()` run
reports `status: "current"` with no `migrated` key (idempotent).

Also rehearsed by hand against this repo's own real dev
`.cache/state/state.sqlite` (a genuine Milestone-1-vintage store, not a
synthetic fixture) -- see the note below on how this ended up running
against the *real* file rather than the intended scratch copy:

```
before migration, state tables: [... 8 tables, no ledger tables ...]
before user_version: 1
create_catalog status: created
state report keys: {'status': 'current', 'migrated': True}
after migration, state tables: [... 12 tables including source_revisions,
  provenance_activities, evidence_occurrences, activity_occurrences ...]
after user_version: 2
entity preserved: ('Acme',)
trigger correctly blocked update: source_revisions rows are immutable
second create_catalog status: current current
```

1 real entity row preserved, 0 rows lost, all four ledger tables created
empty, version `1 -> 2`, immutability trigger verified live against a real
occurrence row inserted for the test, and a second run reported clean
`"current"` with no re-migration.

**Unrelated repro note:** this was meant to run against a scratch copy of
the dev cache (`cp -r .cache <scratchpad>/m2-cache-copy/.cache`, then
`EVEN_CACHE=<scratchpad>/... python -m even.cli catalog create`), to avoid
touching the real repo state. It actually ran against the real
`.cache/state/state.sqlite` instead, because of the `.env`-precedence trap
already documented in Milestone 1's implementation log
(`even.paths._configured_value()` checks the repo-root `.env`'s
`EVEN_CACHE=C:\dev\VectorMind\evidence-engine\.cache` before `os.environ`,
so the `EVEN_CACHE` override on the command silently lost). This was caught
immediately by comparing `catalog_path`/`workspace_root` in the command's
own JSON output against the intended scratch path. It was safe because the
additive migration cannot lose data by construction (`CREATE TABLE/INDEX IF
NOT EXISTS`, never a schema rewrite) -- confirmed in practice, not just
argued in theory, since the real entity row survived and every original
table/row was intact afterward. The user was informed of this directly
rather than silently proceeding.

### Full suite, lint, and web viewer

```
$ python -m pytest tests/ -q
109 passed in ~55s
```

Zero `xfail` markers remain in the suite -- both Milestone 0 trust-gap
proofs are now genuinely fixed, not just marked as known gaps.

```
$ python -m ruff check src tests evaluation
All checks passed!
```

```
$ npx astro check   # in src/web
Result (19 files): 0 errors, 0 warnings, 4 hints
```

(The 4 hints are pre-existing, in an unrelated vanilla-JS layout file, and
unaffected by this milestone.)

### Real CLI status output against the migrated dev cache

`even catalog status` against the now-migrated real dev cache confirms the
new `occurrences` collectibility block renders correctly under `state`, and
that the current-catalog store (still `user_version == 11`, unaffected by
this run since only the state store migrates additively) correctly reports
`status: "stale"` pending an ordinary `catalog wipe` + `catalog create` --
current-catalog schema changes remain wipe-and-rebuild by contract, not
migrate:

```json
"state": {
  "occurrences": {
    "total_occurrences": 0,
    "referenced_occurrences": 0,
    "current_occurrences": 0,
    "collectible_occurrences": 0,
    "total_content_bytes": 0
  },
  "status": "current",
  "sqlite_user_version": 2
},
"current": {
  "status": "stale",
  "sqlite_user_version": 11
}
```

### Gaps intentionally left open by Milestone 2

- Occurrence pinning covers documents and image media only; video/3D-model
  assets are not yet pinned (their `media_assets.occurrence_id` stays
  `NULL`, and `add_link` correctly falls back to unpinned logical-ref
  behavior for them, rather than fabricating a pin). See
  `implementation.md`'s Follow-Up Risks for the straightforward extension
  path.
- The full integrity-diagnostics list from plan.md's Milestone 2 item 6 is
  only partially covered: `occurrence_collectibility_report()` gives the
  retention/collectibility half (OP-014); "current mappings pointing at
  missing occurrences," "changed hash," and "incomplete activity" diagnostics
  are deferred, most naturally to land alongside Milestone 3.
- `evidence_occurrences.content_text` is still preview-grade text (the same
  content `document_objects.text_preview` already held) -- occurrence
  pinning is real and content-addressed, but full typed normalized content
  is Milestone 3's job, exactly as plan.md's own sequencing note anticipates.

## Milestone 3 Proof (2026-07-11)

### New/changed test files

```
$ python -m pytest tests/test_docling_normalize.py tests/test_parse_typed_normalization.py tests/test_chunks_occurrence_content.py -q
.....                                                                    [100%]  (test_docling_normalize.py, 5 tests)
....                                                                     [100%]  (test_parse_typed_normalization.py, 4 tests)
..                                                                       [100%]  (test_chunks_occurrence_content.py, 2 tests)
```

`tests/test_docling_normalize.py` builds a synthetic `DoclingDocument` via
Docling's own builder API (`add_title`/`add_heading`/`add_text`/`add_table`/
`add_picture`) with two page-1/page-2 sections, a nested paragraph, a 2x2
table, and a captioned picture, then asserts against `normalize_document`:

- reading-order label mapping: `["section", "section", "paragraph",
  "section", "table", "figure", "caption"]`;
- hierarchy: the paragraph's `parent_self_ref` is the "Findings" heading's
  `self_ref` and its `heading_path == ("Findings",)`; the table's parent is
  "Data" and its `heading_path == ("Data",)`;
- `page_start` 1 for the paragraph, 2 for the table; bbox and
  `row_count`/`col_count` captured correctly on the table;
- the picture's text is its caption text ("Recovered manifest page"), not
  Docling's image-not-available markdown placeholder;
- a document with no items normalizes to `[]`.

`tests/test_parse_typed_normalization.py` calls `_write_typed_document`
directly (bypassing real PDF/OCR conversion) with synthetic two/one-paragraph
documents:

- a document with a title + two paragraphs materializes 3
  `document_objects` rows (`["section", "paragraph", "paragraph"]`); the
  first paragraph's fixture text is 683 characters (padded past the 500-char
  preview truncation) -- `text_preview` is truncated to <=500 chars and
  differs from the source text, but the occurrence's `content_text` equals
  the full 683-character original, proving occurrence content is genuinely
  full-text, not preview-grade, per plan.md's OP-006/item 4;
- reparsing the same document shape (same `self_ref`s) with different
  content for the second paragraph under a new `config_hash` keeps the same
  `object_id` but produces a *different* `occurrence_id`; the original
  occurrence's `content_text` is unchanged ("Original second finding.");
  an entity link accepted against the original occurrence reports, after the
  reparse, `evidence.content_text == "Original second finding."` (the pinned
  content, untouched), `logical_ref_status == "orphaned"` (the `object_id`
  row still exists but now maps to the new occurrence), and
  `current_evidence is None` -- proving the plan.md required-test-matrix
  item "identical reparse dedup and parser-profile/config revision
  behavior";
- reparsing with a document where the second paragraph's `self_ref` is
  dropped entirely (not just changed) removes that `object_id` from
  `document_objects`; a `review_tasks` row is created with
  `json.loads(attrs_json)["reason"] == "typed_normalization_orphan"`,
  `task_status == "open"`, and the correct `link_id`/`doc_id` in its attrs;
  the accepted link's pinned evidence still hydrates in full
  ("Second finding.") via `show_entity`, with `logical_ref_status ==
  "missing"` (the row itself is gone) and `current_evidence is None` --
  proving plan.md item 6 ("open a re-pin/re-review task ... rather than
  silently mapping to a new typed object");
- an empty `DoclingDocument` (`normalize_document` returns `[]`) falls back
  to the single diagnostic-preview object, still with a real occurrence_id
  -- proving the graceful-absence contract (item 5) rather than a crash.

`tests/test_chunks_occurrence_content.py` proves the chunking change
directly: a >500-char occurrence's generated chunk `body` equals the full
occurrence text word-for-word (not the 500-char preview), and a content
change under a new `config_hash` changes both the `occurrence_id` and the
resulting `chunk_id` on the next `chunks_for_root` call, so a stale chunk ID
is never silently reused for changed content.

### Real-Docling smoke test (manual, isolated scratch cache)

Not a committed automated test -- run once by hand against an isolated
scratch `EVEN_CACHE` set explicitly via `os.environ["EVEN_CACHE"]` for that
one Python process (never the real repo `.cache` or the user's real
`~/.even` cache -- see the note below on why that mattered this
time), converting a real two-heading/one-table Markdown file through the
actual `DocumentConverter`:

```
counts: {"documents_parsed": 1, "objects_written": 5}
document_objects:
  section   "Salvage Report"
  section   "Findings"
  paragraph "The crew found a manifest."
  section   "Data"
  table     "|   a |   b |\n|-----|-----|\n|   1 |   2 |"
5 evidence_occurrences rows, one per object above, each content_text matching.
```

Confirms `normalize_document`/`_write_typed_document` work against genuine
Docling output (real markdown-table extraction via `TableItem.export_to_markdown`,
real heading/title detection), not just the synthetic builder-API fixtures
above. One real finding from this run: Docling's own reading-order tree did
not nest the paragraph/table under their preceding headings for this
particular Markdown input (every object came back as a top-level sibling,
`parent_object_id` was `None` throughout) -- the adapter's hierarchy-walk
logic is correct (proven against the synthetic fixtures, which do nest), but
real hierarchy depth is a property of what each Docling backend/format
actually emits, not something this milestone can force uniformly.

**Second unrelated repro note, same class of trap as Milestone 2's**: the
first attempt at this smoke test called `create_catalog()` from a freshly
created `tempfile.mkdtemp()` directory with no repo `.env` file present, and
still got back `status: "reset_required"` against an existing, older-schema
store -- not the fresh tmp directory at all. Inspecting `workspace_root()`
showed it resolved to `~/.even`, not the tmp path. Cause: the
user's own shell environment has a persistent `EVEN_CACHE` environment
variable set (`~/.even`), which `even.paths._configured_value()`
falls back to via `os.environ.get()` once no local `.env` file overrides it --
this is a *different* real store than either the repo's `.cache` (last
session's incident) or any test fixture, evidently the user's own personal
dev workspace. No write occurred (`create_catalog()`'s `reset_required` path
is a status check, not a mutation -- verified by re-reading the same store
afterward: same stale version, same all-zero row counts, nothing changed).
The smoke test was then correctly redone by explicitly setting
`os.environ["EVEN_CACHE"]` to the scratch path *before* any `even` import in
that same process, which resolved and behaved correctly. Flagging this
distinctly from the Milestone 2 incident since it is a different persistent
override (user shell environment, not this repo's checked-in `.env`) that
could resurface for any future ad hoc verification in this environment.

### Full suite, lint, and web check

```
$ python -m pytest tests/ -q
120 passed, 50 warnings in 59.47s   # 109 pre-Milestone-3 + 5 + 4 + 2 new tests
(warnings are pre-existing lancedb/asyncio DeprecationWarnings, unrelated to this milestone)

$ python -m ruff check src tests evaluation
All checks passed!

$ npx astro check   # in src/web
Result (19 files): 0 errors, 0 warnings, 4 hints   # unchanged from Milestone 2; src/web untouched this milestone
```

### Gaps intentionally left open by Milestone 3

- **Orphan vs. missing status label**: the typed-normalization-transition
  case (a `self_ref` disappears entirely across a reparse) reports
  `logical_ref_status: "missing"`, reusing Milestone 2's existing general
  label, rather than a distinct `"orphaned"`-for-this-reason value plan.md's
  prose implies. The concrete "open review work instead of silently
  remapping" requirement is met via the new `review_tasks` row
  (`reason: "typed_normalization_orphan"`); see `implementation.md`'s
  Follow-Up Risks for the reasoning and the easy follow-up if a later
  milestone's UI needs to distinguish the two causes of `"missing"`.
- **No sub-object chunk splitting**: one occurrence still yields exactly one
  chunk (`chunk_offset_start/end` cover the whole text); long-object
  windowing is not implemented.
- **Exact ref promotion stays query-time, not index-time**: `chunks.py`
  still stores the logical ref; `attach_hit_refs` promotes to the exact
  occurrence ref fresh on every query rather than the Tantivy/semantic index
  schemas storing `occurrence_id` directly. Deliberate (avoids a rebuild-time-
  stale exact ref) but means index-internal diagnostics still need one extra
  `document_objects` hop to see a stored chunk's exact occurrence.
- **Media evidence chunking untouched**: `media_chunks_for_root` still
  indexes caption/media-kind/filename text as before; Docling typed
  normalization only applies to document objects. Video/3D-model media
  pinning remains open from Milestone 2.
- **Real-corpus hierarchy richness is Docling/format-dependent**: proven
  correct against synthetic fixtures; real depth varies by backend/format
  and is not something this milestone can guarantee uniformly.
