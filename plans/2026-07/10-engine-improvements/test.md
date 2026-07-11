# Test Proof: Evidence Engine Trust, Structure, And Retrieval Improvements

Status: Milestones 0-1 implemented and proven below. Milestones 2-8 remain.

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
