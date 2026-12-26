# Places Data Engine - final handoff

Written 2026-12-25 after Phases 0-5 of GOSOM_INTEGRATION_PLAN.md.

## Complete

| Phase | What is done | Evidence |
|---|---|---|
| 0 Gosom native spike | Source hash verified against the plan; uv 0.14.0 and CPython 3.14.11 at their pins; 41 locked tests reproduced; pinned Gosom v1.33.0 compiled with Go 1.27.5; NewWithResultWriter contract proven (accept plus four rejections plus bad run mode); writer lifecycle proven over the HTTP fetcher with seed correlation, empty-batch zero marker, cancellation and a zero-egress namespace | evidence/PHASE0-REPORT.md, phase0-gosom-2026-12-25-v2.zip |
| 1 Store v3 | Sealed immutable job plan, mandatory worker generation, replay behind the fence (GOS-R01), versioned streaming receipts (GOS-R02), durable seed seal, contiguous completed set, one transaction with ACK after COMMIT, v2 to v3 migration with rollback | evidence/phase1/REPORT.md |
| 2 Worker and bridge | Bounded JSONL protocol with byte cap, duplicate-key/NaN/UTF-8 rejection and credits; subprocess supervision with commit-then-ACK, nack plus kill on violation, seal on end_of_work; real Go worker; failure carried on the control channel | evidence/phase2/REPORT.md |
| 3 Provider model | Per-source allow-list, dropped versus missing, coordinate conflict rejection, typed source-scoped aliases with quarantine, structured hours only, no fuzzy merge; schema v4 place_aliases | evidence/phase3/REPORT.md |
| 4 Coordinator | Unit identity, recorded attempts, bounded explicit retries, pause/cancel, recovery by completed ordinals, one governor admission per unit, round-robin fairness across two providers | evidence/phase4/REPORT.md |
| 5 UI and scale | Bilingual loopback UI exercised and rendered; RTL bidi defect found and fixed; 1k/10k/100k three trials each, 500k one trial, 1m as ten cumulative 100k segments; child-job failures instrumented and proven | evidence/phase5/REPORT.md |

Test suite: 86 tests, all green (41 locked baseline tests unchanged plus 45 added across the phases).

Headline measured numbers, all on fixtures with no network:
- Durable commit path: about 10.1k records/s median, flat from 1k to 1m cumulative records; the cumulative run finished every pass exact with zero errors and the rate fell 2.5 percent across 10.6x database growth.
- Go worker: completed a loopback fixture run end to end, committing 3 records and sealing the seed, with no egress.

## BLOCKED, with the reason

1. Browser transport evidence. The runner always injects a browser fetcher (Chromium, or stealth Firefox in fast mode) and upstream exposes no launch-argument hook, so a locally signed fixture certificate is rejected with ERR_CERT_AUTHORITY_INVALID. The binaries install; trust cannot be arranged without an upstream seam or a TLS-intercepting proxy with a trusted CA.
2. Native packaging (GOS-07, S08). No Mac ARM64 or Windows x64 host exists here; the PyInstaller scripts were never run.
3. Live source operation. Deliberately out of scope for the whole build: no live Google or Overpass traffic, and the Maps permission question was left untouched in both directions as instructed.

## What a successor reads first
1. STATE.md, then this file.
2. evidence/PHASE0-REPORT.md for the two findings that shaped the design: the writer never sees a failed job, and the zero-result signal is an empty batch.
3. PLAN.md, PLAN2.md, PLAN3.md for phase intent, and each phase's REPORT.md for what was actually proven.

## Environment, if the sandbox was rebuilt
- Go 1.27.5 from go.dev (system Go is 1.26.6 and must not be used), uv 0.14.0, CPython 3.14.11 via `uv python install 3.14.11`.
- Gosom clone at commit 0c97c9234ead3cbd1f4d7c7326916129fae9a95f.
- Suite: `cd src && uv sync --frozen && uv run pytest -q` (expect 86 passed).
- Worker: `cd workers/gosom && go build -o gosom-worker .`.

## Open work, in priority order
1. Browser-transport fixture evidence, if upstream exposes an args hook or a trusted-CA path.
2. Native Mac ARM64 and Windows x64 packaging and smoke runs.
3. Join the governor's HTTP slots and the protocol's byte credits into one byte ledger.
4. Live-source feasibility for any source whose permission becomes verifiable; the fail-closed policy gate is in place and Maps stays disabled until then.
