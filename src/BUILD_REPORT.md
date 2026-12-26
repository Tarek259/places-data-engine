# Places Data Engine v1 — Build Report (2026-12-25)

Owner decision 2026-12-25: build the whole project. This is a complete,
working v1 in this repo, following Architecture v1.8 + RUNTIME_CONTRACTS,
reusing spike-proven patterns (S02 HTTPX streaming byte caps + duplicate-key
guard; S07 governor credit model). Linux sandbox evidence only.

## What was built

`src/places_data_engine/` package:

- **models.py** — BBox (validation + bounded tile splitting), PlaceObservation
  (validation, fingerprint), JobSpec/Job with exact counters, symmetric
  Arabic/English search normalization v1 (display originals retained; never
  used as dedup identity).
- **store.py** — SQLite single writer, WAL + `synchronous=FULL`,
  foreign_keys=ON, read connections query_only, busy_timeout, STRICT tables,
  versioned migrations, dedupe/revision logic (new/duplicate/updated/rejected),
  per-job memberships, idempotent chunk receipts, keyset pagination, Arabic
  search, consistent-snapshot export reads, interrupted-job recovery on open.
  Chunk commit = one transaction (rows + memberships + counters + checkpoint
  + receipt); ACK only after COMMIT.
- **governor.py** — S07 governor promoted: 4 global HTTP / 2 per host /
  1 browser / 2 CPU, bounded queues with byte accounting, fair admission,
  429 host cooldown, 403 adapter+host stop, pause/pressure drain, heartbeat
  reservation, credit reconciliation.
- **policy.py** — fail-closed source policy gate checked at admission, commit,
  and export. Sources: `osm_overpass` enabled; `overture_places` stub-disabled;
  `google_maps` contract-only disabled.
- **adapters/osm.py** — Overpass targeted adapter: bbox+category QL
  (friendly names or `key=value`), HTTPX streaming with 8 MiB incremental byte
  cap, retries=0, no redirects, TLS verify (explicit CA bundle honoured),
  honest User-Agent, duplicate-JSON-key rejection, 429→cooldown / 403→stop
  classification, normalization to name/category/lat/lng/address/phone/
  website/opening_hours/source_id/attribution (ODbL).
- **adapters/google_maps.py** — GM contract only (see below).
- **adapters/overture.py** — stub with clear status; execution refused.
- **engine.py** — one scheduler: create/run/pause/resume/cancel, tile
  checkpoints, resume after restart from `completed_tiles`, bounded 429
  retry under governor cooldown, exact counts from committed receipts only.
- **export.py** — CSV + JSON from a consistent snapshot, attribution column,
  CSV formula-injection guard, policy check per source.
- **cli.py** — `init, sources, run, jobs, status, pause, resume, cancel,
  search, export, serve`.
- **web.py** — bilingual Arabic RTL / English loopback-only workbench
  (127.0.0.1, Host check, CSRF token on POST): dashboard, new-job form
  (disabled sources shown disabled), jobs with progress + pause/resume/cancel,
  results grid with search + keyset pagination, CSV/JSON export download,
  `/api/jobs`, `/api/health`. Dependency-light server-rendered + vanilla JS
  (deviation from React/TanStack candidate; no new dependencies, no Node lock
  to maintain in v1).
- **packaging/** — PyInstaller onedir build scripts for macOS/Windows with
  BLOCKED (S08) notes; not run, not claimed.

## Google Maps (GM) — contract only, never run live

Implemented to the fullest non-executing level:

- Provider descriptor in the registry, shown disabled in CLI/UI with reason.
- `validate_plan`: structural checks, then policy gate (default deny).
- Field schema/mapping for Maps fields only: place_id, name, category,
  address, phone, website, opening_hours, lat, lng. No photos/reviews/ratings.
- Normalization from synthetic fixture payloads (unknown fields dropped).
- Governor integration points (`governor_resources()`, accounting host key
  `google_maps.disabled` — never resolved or contacted).
- `PermissionScope` config surface (issuer, dates, granted_to, operations,
  fields, channel, rate/volume limits, geographic scope, storage/export
  terms, evidence reference), empty by default; `healthcheck()` reports
  exactly which fields are missing. Filling it in enables nothing by itself.
- Execution entry point (`fetch_tile`/`execute`) raises `PolicyDenied`
  before any network activity; the adapter holds no HTTP client.
- No DOM selectors, no search/scroll automation, no stealth/anti-bot config,
  no code path that contacts Google. Tests prove default deny + zero network
  + fixture normalization.

**To activate if permission becomes verifiable:** (1) record the verifiable
evidence and complete `PermissionScope` with the exact covered operation,
fields, channel, limits, storage/export terms; (2) owner/reviewer approval
recorded against S01; (3) implement the transport for exactly that scope
under the governor + policy gate (separate reviewed change); (4) flip the
descriptor to enabled for that scope only; (5) contract + live-scope tests.
Until then the adapter stays disabled and any job attempt is denied.

## Verification (2026-12-25, Linux sandbox)

- `uv run pytest -q` → **34 passed** (22 spike tests + 12 v1 tests:
  store pragmas/dedupe/revision/replay, Arabic search + keyset, interrupted
  recovery, OSM parse + duplicate-key guard, 429/403 classification, policy
  deny, GM zero-network + fixture normalization, engine exact counts/export,
  pause/resume/cancel fence, checkpoint resume, web loopback/CSRF/RTL).
- CLI smoke: `init` (WAL/FULL pragmas), `sources`, `jobs`, `search`, `export`.
- Web smoke: server on 127.0.0.1, `/api/health` ok, EN dashboard title,
  AR results page contains demo rows.
- **Demo (one small live OSM job, single Overpass request):** cafés,
  bbox 30.04,31.23,30.05,31.24 (central Cairo), 1 tile →
  fetched **19**, accepted **19**, duplicates 0, updated 0, rejected 0,
  memberships **19**, status completed. Exports:
  `places_data/exports/demo_cafes.csv` + `.json` (19 rows, ODbL attribution).

## Hardening — storage/job integrity (2026-12-25, external review)

An external review (ChatGPT, shared by the owner) claimed 6 defects from
synthetic tests. Each was reproduced against the v1 code before fixing:
**all 6 confirmed**. Fixes are enforced inside the store's commit
transaction (schema v2 migration; WAL + `synchronous=FULL`, single writer,
exact counts unchanged). Regression tests in `tests/test_hardening.py`
(7 tests; each fails on pre-hardening code).

1. **Earlier job results mutated by later revisions — CONFIRMED.**
   Job search/export joined memberships to the mutable `places` table.
   Fix: immutable per-job `observations` snapshots written in the commit
   transaction; job-scoped search/export read the latest observation per
   place *within that job*. Global search still reads current state.
   Pre-v2 memberships backfilled from current state on migration.
2. **Writes accepted while paused — CONFIRMED** (only `cancelled` fenced).
   Fix: `jobs.generation` fence — pause/cancel/resume bump it; the engine
   captures the generation at run start and every commit carries it.
   Commits to paused/cancelled/terminal/interrupted jobs, or with a stale
   generation, raise `CommitFenceError`; the engine treats a mid-tile
   fence as durable intent, not failure.
3. **Foreign-source data accepted — CONFIRMED.** Fix: every observation's
   source must equal the job's source, checked in-transaction; mismatch
   rolls back the whole chunk (`PolicyDenied`, no partial writes/receipt).
4. **Policy gate bypassable via storage layer — CONFIRMED** (direct
   `Store.create_job` + `commit_chunk` accepted `google_maps` data).
   Fix: the store holds the `PolicyGate` (engine injects its own) and
   checks admission at store-level job creation and `check_commit`
   inside the commit transaction, fail-closed. A job row planted
   directly in SQLite with a disabled source still cannot commit.
5. **Duplicate batch accepted with changed content — CONFIRMED**
   (replay returned the stored receipt without comparing payloads).
   Fix: receipts store a canonical hash computed from the exact
   observation content; identical replay is an idempotent no-op, changed
   content under the same chunk id raises `ChunkConflictError`
   (legacy receipts fall back to caller payload-hash comparison).
   Note: one v1 test replayed a *subset* chunk expecting a no-op; it now
   replays identical content, per the corrected invariant.
6. **Incomplete segments skipped in progress — CONFIRMED**
   (`completed_tiles=MAX(tile+1)`; committing tile 2 alone reported 3/3).
   Fix: checkpoint = length of the contiguous run of committed receipts
   from tile 0, recomputed in-transaction; migration repairs existing
   checkpoints. Out-of-range tile indices are rejected. Resume fills
   gaps and skips already-receipted tiles without refetching.

Verification: `uv run pytest -q` → **41 passed** (34 prior + 7 hardening;
fixtures only, zero live traffic). The six-case reproduction script now
shows earlier-job immutability and explicit rejection for defects 2–5,
with checkpoint 0 after a tile-2-only commit. A copy of the demo DB
migrated v1→v2 cleanly (19 places, job export 19 rows, reopen OK).
Google Maps adapter unchanged and still disabled; no Gosom integration.

## Remaining gaps vs Architecture v1.8

- Google Maps live: BLOCKED (S01, unverified attestation) — contract only.
- Overture: stub; needs pinned-release GeoParquet reader (PyArrow not bundled).
- OSM bulk PBF (PyOsmium): not implemented; Overpass targeted only, per its
  usage rules (not a bulk feed).
- Native Mac ARM64 / Windows x64 packaging + signing: BLOCKED (S08), scripts only.
- Provider process isolation/IPC: v1 is in-process adapters under one
  scheduler/writer/governor; subprocess isolation is a later hardening step.
- Frontend: dependency-light shell instead of React/TanStack; no virtualized
  grid, map panel, or SSE (polling instead).
- Scale: no 100k/1m integrated run yet; exact-count/checkpoint design is in
  place, capacity evidence is still spike-scoped.
- Final dependency lock for native targets, SBOM, Playwright UI tests: open.
