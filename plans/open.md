# Open Plans

Plan packets with work still outstanding. See each folder for details.

- [Web UI Viewer](./2026-07/04-webui-viewer/plan.md) — all decisions locked;
  Milestones 0–1 implemented and proven (`src/web` + `even serve`, overview
  and server-paginated source tables); Milestone 2+ (entities, search, runs,
  review actions) remains. Note: `2026-07/10-engine-improvements` Milestone 1
  already touched `src/web/src/lib/catalog.ts` (replaced the cached
  `catalog()` connection with short-lived `withCatalog()`/`withState()`) and
  `index.astro` (entity counts now read from `state/state.sqlite`); future
  webui-viewer work should build on that API, not reintroduce a cached
  connection or read entity tables from `catalog.sqlite`.
- [Evidence Engine Trust, Structure, And Retrieval Improvements](./2026-07/10-engine-improvements/plan.md)
  — implementation-ready plan for immutable reviewed evidence, split durable
  state, typed Docling objects, auditable review, calibrated/routed retrieval,
  and an evaluation harness. Milestones 0-3 are done — see
  `implementation.md`/`test.md`: Milestone 0 (spec update, schema-contract
  split, failing trust-gap regression proof, deterministic evaluation
  baseline); Milestone 1 (physical `catalog.sqlite`/`state.sqlite` split,
  versioned idempotent/resumable v10 migration, WAL on both stores, protected
  wipe, `backup-state`/`restore-state`, web viewer dual-store reads);
  Milestone 2 (immutable `evidence_occurrences`/`source_revisions`/
  `provenance_activities`/`activity_occurrences` ledger, content-addressed
  occurrence IDs, pin-at-write entity links with `logical_ref`/
  `logical_ref_status`, additive state-store forward migration, occurrence
  collectibility reporting — document and image-media evidence only; video/3D
  pinning and full typed content remain open, see `implementation.md`);
  Milestone 3 (`even/docling_normalize.py` typed-object walker over Docling's
  stable exported model, per-object immutable occurrences with full content
  and locator/hierarchy, transactional `document_objects` replace with
  graceful fallback for unsupported documents, occurrence-content chunking in
  `chunks.py`, and re-review task reconciliation when typed reparse drops a
  previously-linked object — see `implementation.md`'s Follow-Up Risks for the
  orphan-label and media-chunking gaps left open).
  Milestones 4-8 (transactional review, rank fusion, recursive retrieval,
  bounded visual routing, evaluation gates) remain, gated on Milestones 0-3 in
  that order.
