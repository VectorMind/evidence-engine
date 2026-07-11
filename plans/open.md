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
  and an evaluation harness. Milestone 0 (spec update, schema-contract split,
  failing trust-gap regression proof, deterministic evaluation baseline) and
  Milestone 1 (physical `catalog.sqlite`/`state.sqlite` split, versioned
  idempotent/resumable v10 migration, WAL on both stores, protected wipe,
  `backup-state`/`restore-state`, web viewer dual-store reads) are done — see
  `implementation.md`/`test.md`. Milestones 2-8 (immutable occurrence ledger,
  typed Docling normalization, transactional review, rank fusion, recursive
  retrieval, bounded visual routing, evaluation gates) remain, gated on
  Milestones 0-1 in that order.
