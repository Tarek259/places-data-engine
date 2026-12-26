# Places Data Engine v1

Local-first POI collection engine (Architecture v1.8 / Handoff v1.5).
One scheduler, one SQLite writer (WAL + synchronous=FULL, ACK after commit),
one resource governor, bounded queues, exact counts, pause/resume/cancel,
bilingual Arabic RTL / English loopback workbench + CLI.

Live source: **OpenStreetMap (Overpass, targeted queries, ODbL)**.
Google Maps is a contract-only adapter, disabled pending verifiable
permission evidence (S01). Overture is a stub. See `BUILD_REPORT.md`.

## Run

```sh
export PATH="$HOME/.local/bin:$PATH"
uv sync --locked
# optional: --extra spikes (S02 decoder fixtures), --extra browser (Scrapling
# fetchers and the S02 evidence runner). Neither is needed to run the engine.
uv run places-data-engine init
uv run places-data-engine sources
uv run places-data-engine run --source osm_overpass --category cafe \
    --bbox 30.04,31.23,30.05,31.24
uv run places-data-engine jobs
uv run places-data-engine search "cafe"
uv run places-data-engine export --format csv --out places_data/exports/places.csv
uv run places-data-engine serve --port 8765   # http://127.0.0.1:8765/ (loopback only)
```

Workspace DB defaults to `places_data/app.sqlite` (`--db` to override).
Categories: cafe, restaurant, pharmacy, hospital, school, bank, fuel,
parking, hotel, supermarket, bakery, mosque, gym, park — or any OSM
`key=value` tag. BBox is `south,west,north,east`, max 2° per side, split
into checkpointed tiles.

## Layout

- `src/places_data_engine/` — the application (models, store, governor,
  policy, adapters, engine, export, CLI, web)
- `spikes/` + `evidence/` — S01–S10 spike code and measured evidence
  (S02 extraction, S07 governor, S01 attestation addendum)
- `tests/` — spike tests + v1 tests (fixtures/mocks, zero live traffic)
- `packaging/` — PyInstaller onedir scripts (Mac/Windows; S08 BLOCKED —
  must run on native hardware, not claimed from Linux)

## Verify

```sh
uv run pytest -q        # 34 tests
uv run pip-audit
```

## Blocked / stubbed (honest status)

- **Google Maps live**: disabled, contract only, zero network. Activation
  steps in `BUILD_REPORT.md`.
- **Overture**: stub (pinned-release GeoParquet reader not in v1).
- **Native packaging/signing**: scripts only, needs real Mac/Windows (S08).
- Environment: uv 0.14.0, CPython 3.14.11 GIL, Scrapling 0.5.4 `[fetchers]`,
  httpx/msgspec/pydantic pinned in `uv.lock`; no orjson, no paid APIs.
