"""SQLite durable store — one writer, WAL + synchronous=FULL, ACK after commit.

RUNTIME_CONTRACTS: journal_mode=WAL, writer synchronous=FULL (never NORMAL),
foreign_keys=ON everywhere, read connections query_only=ON, busy_timeout=5000,
journal_size_limit=64MiB, mmap_size=0. STRICT tables. Chunk commit is one
transaction containing rows, immutable observations, memberships, counters,
checkpoint and the chunk receipt; the caller is acknowledged only after
COMMIT succeeds.

Integrity rules enforced *inside* the commit transaction (hardening
2026-12-25, external-review defects 1-6):
1. Job results read immutable per-job observations, never the mutable
   `places` current-state table, so later revisions cannot rewrite an
   earlier job's results/export.
2. Generation fence: pause/cancel/resume bump jobs.generation; a commit
   carrying a stale generation, or targeting a paused/cancelled/terminal
   job, is rejected.
3. Every observation's source must equal the job's source.
4. Policy gate is checked transactionally at commit (and at store-level
   job creation), fail-closed — the storage layer cannot bypass it.
5. Chunk receipts store a canonical payload hash computed from the
   observations; replaying a chunk id with different content is rejected,
   identical replay is an idempotent no-op.
6. completed_tiles is the length of the contiguous run of committed tile
   receipts from tile 0; out-of-order commits never skip incomplete tiles.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .models import (BBox, JOB_STATUSES, Job, JobSpec, PlaceObservation,
                     normalize_search)
from .policy import PolicyDenied, PolicyGate

SCHEMA_VERSION = 5

_V1 = """
    CREATE TABLE IF NOT EXISTS jobs(
      id TEXT PRIMARY KEY, source TEXT NOT NULL, category TEXT NOT NULL,
      south REAL NOT NULL, west REAL NOT NULL, north REAL NOT NULL, east REAL NOT NULL,
      status TEXT NOT NULL, total_tiles INTEGER NOT NULL DEFAULT 0,
      completed_tiles INTEGER NOT NULL DEFAULT 0,
      fetched INTEGER NOT NULL DEFAULT 0, accepted INTEGER NOT NULL DEFAULT 0,
      duplicates INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL DEFAULT 0,
      rejected INTEGER NOT NULL DEFAULT 0, memberships INTEGER NOT NULL DEFAULT 0,
      error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    ) STRICT;
    CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status) WHERE status IN ('queued','running','paused');
    CREATE TABLE IF NOT EXISTS places(
      source TEXT NOT NULL, source_id TEXT NOT NULL,
      name TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
      lat REAL NOT NULL, lng REAL NOT NULL,
      address TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
      website TEXT NOT NULL DEFAULT '', opening_hours TEXT NOT NULL DEFAULT '',
      attribution TEXT NOT NULL DEFAULT '', fingerprint TEXT NOT NULL,
      search_text TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 1,
      first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
      PRIMARY KEY(source, source_id)
    ) STRICT;
    CREATE INDEX IF NOT EXISTS idx_places_search ON places(search_text);
    CREATE INDEX IF NOT EXISTS idx_places_category ON places(category);
    CREATE TABLE IF NOT EXISTS memberships(
      job_id TEXT NOT NULL REFERENCES jobs(id), source TEXT NOT NULL, source_id TEXT NOT NULL,
      first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
      PRIMARY KEY(job_id, source, source_id)
    ) STRICT;
    CREATE TABLE IF NOT EXISTS chunk_receipts(
      job_id TEXT NOT NULL REFERENCES jobs(id), tile_index INTEGER NOT NULL,
      chunk_key TEXT NOT NULL, payload_hash TEXT NOT NULL,
      fetched INTEGER NOT NULL, accepted INTEGER NOT NULL, duplicates INTEGER NOT NULL,
      updated INTEGER NOT NULL, rejected INTEGER NOT NULL, memberships INTEGER NOT NULL,
      committed_at TEXT NOT NULL, PRIMARY KEY(job_id, tile_index)
    ) STRICT;
    CREATE TABLE IF NOT EXISTS schema_migrations(
      version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL) STRICT;
    """

# v2: generation fence, canonical chunk hash, immutable observations.
_V2_TABLES = """
    CREATE TABLE IF NOT EXISTS observations(
      job_id TEXT NOT NULL REFERENCES jobs(id), tile_index INTEGER NOT NULL,
      seq INTEGER NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
      name TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
      lat REAL NOT NULL, lng REAL NOT NULL,
      address TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
      website TEXT NOT NULL DEFAULT '', opening_hours TEXT NOT NULL DEFAULT '',
      attribution TEXT NOT NULL DEFAULT '', fingerprint TEXT NOT NULL,
      search_text TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 1,
      committed_at TEXT NOT NULL,
      PRIMARY KEY(job_id, tile_index, seq)
    ) STRICT;
    CREATE INDEX IF NOT EXISTS idx_obs_job_place
      ON observations(job_id, source, source_id, tile_index, seq);
    CREATE INDEX IF NOT EXISTS idx_obs_search ON observations(search_text);
    """


_V3_TABLES = """
    CREATE TABLE IF NOT EXISTS job_plan(
      job_id TEXT NOT NULL REFERENCES jobs(id), seed_id TEXT NOT NULL,
      ordinal INTEGER NOT NULL, task_json TEXT NOT NULL, created_at TEXT NOT NULL,
      PRIMARY KEY(job_id, seed_id, ordinal)
    ) STRICT;
    CREATE TRIGGER IF NOT EXISTS job_plan_no_update BEFORE UPDATE ON job_plan
    BEGIN SELECT RAISE(ABORT, 'job plan is immutable'); END;
    CREATE TRIGGER IF NOT EXISTS job_plan_no_delete BEFORE DELETE ON job_plan
    BEGIN SELECT RAISE(ABORT, 'job plan is immutable'); END;
    CREATE TABLE IF NOT EXISTS chunk_receipts_v3(
      job_id TEXT NOT NULL, seed_id TEXT NOT NULL, chunk_id TEXT NOT NULL,
      ordinal INTEGER NOT NULL, generation INTEGER NOT NULL,
      canonical_hash TEXT NOT NULL,
      fetched INTEGER NOT NULL, accepted INTEGER NOT NULL, duplicates INTEGER NOT NULL,
      updated INTEGER NOT NULL, rejected INTEGER NOT NULL, memberships INTEGER NOT NULL,
      terminal INTEGER NOT NULL DEFAULT 0, committed_at TEXT NOT NULL,
      PRIMARY KEY(job_id, seed_id, chunk_id, ordinal)
    ) STRICT;
    CREATE INDEX IF NOT EXISTS idx_receipts_v3_seed
      ON chunk_receipts_v3(job_id, seed_id, ordinal);
    CREATE TABLE IF NOT EXISTS completed_ordinals(
      job_id TEXT NOT NULL, seed_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
      committed_at TEXT NOT NULL, PRIMARY KEY(job_id, seed_id, ordinal)
    ) STRICT;
    CREATE TABLE IF NOT EXISTS seed_completions(
      job_id TEXT NOT NULL, seed_id TEXT NOT NULL, generation INTEGER NOT NULL,
      terminal_receipts INTEGER NOT NULL, ordinals INTEGER NOT NULL,
      committed_at TEXT NOT NULL, PRIMARY KEY(job_id, seed_id)
    ) STRICT;
    """


_V4_TABLES = """
    CREATE TABLE IF NOT EXISTS place_aliases(
      source TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL,
      source_id TEXT NOT NULL, first_seen TEXT NOT NULL,
      PRIMARY KEY(source, kind, value)
    ) STRICT;
    CREATE INDEX IF NOT EXISTS idx_aliases_place
      ON place_aliases(source, source_id);
    """


_V5_TABLES = """
    CREATE TABLE IF NOT EXISTS unit_attempts(
      job_id TEXT NOT NULL, seed_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
      attempt INTEGER NOT NULL, started_at TEXT NOT NULL,
      ended_at TEXT NOT NULL DEFAULT '', outcome TEXT NOT NULL DEFAULT '',
      detail TEXT NOT NULL DEFAULT '',
      PRIMARY KEY(job_id, seed_id, ordinal, attempt)
    ) STRICT;
    """


class PlanError(RuntimeError):
    """Commit or seal referenced work that is not in the sealed job plan."""


class SealError(RuntimeError):
    """Seed seal refused: planned ordinals still lack a terminal receipt."""


class CommitFenceError(RuntimeError):
    """Commit rejected by the job generation/state fence."""


class ChunkConflictError(RuntimeError):
    """Same chunk id replayed with different payload content."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_payload_hash(observations: list[PlaceObservation]) -> str:
    """Hash of the exact observation content, order-sensitive."""
    payload = json.dumps(
        [[o.source, o.source_id, o.name, o.category, o.lat, o.lng, o.address,
          o.phone, o.website, o.opening_hours, o.attribution]
         for o in observations],
        ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# Statuses in which a chunk commit may land. 'queued' is allowed so a job
# created but not yet flipped to 'running' by the scheduler can commit its
# first chunk; paused/cancelled/terminal/interrupted jobs reject writes.
_COMMITTABLE = ("queued", "running")
# Transitions that invalidate in-flight commits by bumping the generation.
_FENCE_BUMP = ("paused", "cancelled", "queued")


class Store:
    """Single-writer store. All writes serialize through one lock + connection."""

    def __init__(self, db_path: str | Path, gate: PolicyGate | None = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.gate = gate or PolicyGate()
        self._lock = threading.Lock()
        self._writer = self._connect(writer=True)
        self._migrate()
        self._recover_interrupted()

    def _connect(self, writer: bool) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False,
                               isolation_level=None, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_size_limit=67108864")
        conn.execute("PRAGMA mmap_size=0")
        if writer:
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA cache_size=-32768")
        else:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA cache_size=-8192")
        return conn

    def _columns(self, table: str) -> set[str]:
        return {r[1] for r in self._writer.execute(f"PRAGMA table_info({table})")}

    def _migrate(self) -> None:
        with self._lock:
            w = self._writer
            w.executescript(_V1)
            w.execute("INSERT OR IGNORE INTO schema_migrations VALUES (1,?)", (_now(),))
            applied = {r[0] for r in w.execute("SELECT version FROM schema_migrations")}
            if 2 not in applied:
                # executescript implicitly commits, so DDL tables go first.
                w.executescript(_V2_TABLES)
                w.execute("BEGIN IMMEDIATE")
                try:
                    if "generation" not in self._columns("jobs"):
                        w.execute("ALTER TABLE jobs ADD COLUMN generation "
                                  "INTEGER NOT NULL DEFAULT 0")
                    if "canonical_hash" not in self._columns("chunk_receipts"):
                        w.execute("ALTER TABLE chunk_receipts ADD COLUMN canonical_hash "
                                  "TEXT NOT NULL DEFAULT ''")
                    # Backfill immutable observations for pre-v2 memberships
                    # from current place state (best available snapshot).
                    w.execute(
                        "INSERT OR IGNORE INTO observations(job_id,tile_index,seq,source,"
                        "source_id,name,category,lat,lng,address,phone,website,"
                        "opening_hours,attribution,fingerprint,search_text,revision,"
                        "committed_at) SELECT m.job_id,0,ROW_NUMBER() OVER "
                        "(PARTITION BY m.job_id ORDER BY m.source,m.source_id)-1,"
                        "p.source,p.source_id,p.name,p.category,p.lat,p.lng,p.address,"
                        "p.phone,p.website,p.opening_hours,p.attribution,p.fingerprint,"
                        "p.search_text,p.revision,m.last_seen FROM memberships m "
                        "JOIN places p ON p.source=m.source AND p.source_id=m.source_id")
                    # Repair any pre-v2 checkpoint that skipped incomplete tiles.
                    for (job_id,) in w.execute("SELECT id FROM jobs").fetchall():
                        w.execute("UPDATE jobs SET completed_tiles=? WHERE id=?",
                                  (self._contiguous_checkpoint(w, job_id), job_id))
                    w.execute("INSERT OR IGNORE INTO schema_migrations VALUES (2,?)",
                              (_now(),))
                    w.execute("COMMIT")
                except BaseException:
                    try:
                        w.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
            if 5 not in applied:
                w.executescript(_V5_TABLES)
                w.execute("INSERT OR IGNORE INTO schema_migrations VALUES (5,?)",
                          (_now(),))
            if 4 not in applied:
                w.executescript(_V4_TABLES)
                w.execute("INSERT OR IGNORE INTO schema_migrations VALUES (4,?)",
                          (_now(),))
            if 3 not in applied:
                w.executescript(_V3_TABLES)
                w.execute(
                    "INSERT OR IGNORE INTO completed_ordinals(job_id,seed_id,ordinal,"
                    "committed_at) SELECT job_id,'seed-0',tile_index,committed_at "
                    "FROM chunk_receipts")
                # Carry legacy (v2) tile progress forward: a migrated job keeps
                # its contiguous checkpoint even though it has no v3 plan.
                # Legacy jobs stay readable and exportable; committing under v3
                # requires a sealed plan, so they cannot take new work.
                for (job_id,) in w.execute("SELECT id FROM jobs").fetchall():
                    legacy = self._contiguous_checkpoint(w, job_id)
                    current = w.execute("SELECT completed_tiles FROM jobs WHERE id=?",
                                        (job_id,)).fetchone()[0]
                    if legacy > current:
                        w.execute("UPDATE jobs SET completed_tiles=? WHERE id=?",
                                  (legacy, job_id))
                w.execute("INSERT OR IGNORE INTO schema_migrations VALUES (3,?)",
                          (_now(),))

    @staticmethod
    def _contiguous_checkpoint(w: sqlite3.Connection, job_id: str) -> int:
        """Length of the contiguous run of committed receipts from tile 0."""
        tiles = [r[0] for r in w.execute(
            "SELECT tile_index FROM chunk_receipts WHERE job_id=? ORDER BY tile_index",
            (job_id,))]
        done = 0
        for t in tiles:
            if t == done:
                done += 1
            elif t > done:
                break
        return done

    def _recover_interrupted(self) -> None:
        """Jobs left 'running' by a dead process become 'interrupted' (resumable)."""
        with self._lock:
            self._writer.execute(
                "UPDATE jobs SET status='interrupted', generation=generation+1, "
                "updated_at=? WHERE status='running'", (_now(),))

    def pragmas(self) -> dict:
        with self._lock:
            return {k: self._writer.execute(f"PRAGMA {k}").fetchone()[0]
                    for k in ("journal_mode", "synchronous", "foreign_keys")}

    # -- jobs ------------------------------------------------------------
    def create_job(self, spec: JobSpec, total_tiles: int) -> Job:
        # Storage layer enforces policy too: no disabled-source jobs, even
        # when the engine/admission layer is bypassed (defect 4).
        self.gate.check_admission(spec.source, "bbox_category_search")
        job = Job(id=uuid.uuid4().hex[:16], source=spec.source, category=spec.category,
                  bbox=spec.bbox, status="queued", total_tiles=total_tiles,
                  created_at=_now(), updated_at=_now())
        with self._lock:
            self._writer.execute(
                "INSERT INTO jobs(id,source,category,south,west,north,east,status,"
                "total_tiles,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (job.id, job.source, job.category, *spec.bbox.as_tuple(), job.status,
                 total_tiles, job.created_at, job.updated_at))
        return job

    def _row_job(self, row) -> Job:
        return Job(id=row["id"], source=row["source"], category=row["category"],
                   bbox=BBox(row["south"], row["west"], row["north"], row["east"]),
                   status=row["status"], total_tiles=row["total_tiles"],
                   completed_tiles=row["completed_tiles"], fetched=row["fetched"],
                   accepted=row["accepted"], duplicates=row["duplicates"],
                   updated=row["updated"], rejected=row["rejected"],
                   memberships=row["memberships"], error=row["error"],
                   created_at=row["created_at"], updated_at=row["updated_at"],
                   generation=row["generation"] if "generation" in row.keys() else 0)

    def get_job(self, job_id: str) -> Job | None:
        conn = self._connect(writer=False)
        try:
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self._row_job(row) if row else None
        finally:
            conn.close()

    def list_jobs(self, limit: int = 50) -> list[Job]:
        conn = self._connect(writer=False)
        try:
            rows = conn.execute("SELECT * FROM jobs ORDER BY created_at DESC, id DESC LIMIT ?",
                                (limit,)).fetchall()
            return [self._row_job(r) for r in rows]
        finally:
            conn.close()

    def set_job_status(self, job_id: str, status: str, error: str = "") -> None:
        # Stored statuses are the closed set in models.JOB_STATUSES. Derived
        # states such as 'partial' are display-only and must never be written.
        if status not in JOB_STATUSES:
            raise ValueError(f"unknown job status: {status!r}")
        bump = ", generation=generation+1" if status in _FENCE_BUMP else ""
        with self._lock:
            self._writer.execute(
                f"UPDATE jobs SET status=?, error=?, updated_at=?{bump} WHERE id=?",
                (status, error, _now(), job_id))

    def has_receipt(self, job_id: str, tile_index: int) -> bool:
        conn = self._connect(writer=False)
        try:
            return conn.execute(
                "SELECT 1 FROM chunk_receipts WHERE job_id=? AND tile_index=?",
                (job_id, tile_index)).fetchone() is not None
        finally:
            conn.close()

    # -- chunk commit (the ACK boundary) ---------------------------------
    def commit_chunk(self, job_id: str, tile_index: int,
                     observations: list[PlaceObservation],
                     payload_hash: str = "",
                     generation: int | None = None) -> dict:
        """Atomically commit one tile chunk; returns exact counts after COMMIT.

        Idempotent only for identical content: replaying (job_id, tile_index)
        with the same canonical payload returns the stored receipt and changes
        nothing; different content raises ChunkConflictError. The policy gate,
        source match, and generation/state fence are all checked inside the
        transaction, fail-closed.
        """
        counts = dict(fetched=len(observations), accepted=0, duplicates=0,
                      updated=0, rejected=0, memberships=0)
        canonical = canonical_payload_hash(observations)
        now = _now()
        with self._lock:
            w = self._writer
            w.execute("BEGIN IMMEDIATE")
            try:
                job = w.execute(
                    "SELECT source, status, total_tiles, generation FROM jobs WHERE id=?",
                    (job_id,)).fetchone()
                if job is None:
                    raise KeyError(f"unknown job {job_id}")
                if not (0 <= tile_index < max(job["total_tiles"], 1)):
                    raise ValueError(
                        f"tile_index {tile_index} out of range for job {job_id} "
                        f"({job['total_tiles']} tiles)")
                prior = w.execute(
                    "SELECT * FROM chunk_receipts WHERE job_id=? AND tile_index=?",
                    (job_id, tile_index)).fetchone()
                if prior is not None:
                    # Defect 5: identical replay is a no-op; changed content
                    # under the same chunk id is a conflict, never silently
                    # accepted. Legacy receipts (no canonical hash) fall back
                    # to the caller-supplied payload hash when both exist.
                    if prior["canonical_hash"]:
                        if prior["canonical_hash"] != canonical:
                            raise ChunkConflictError(
                                f"chunk {job_id}:{tile_index} already committed "
                                "with different payload")
                    elif payload_hash and prior["payload_hash"] \
                            and payload_hash != prior["payload_hash"]:
                        raise ChunkConflictError(
                            f"chunk {job_id}:{tile_index} already committed "
                            "with different payload hash")
                    w.execute("COMMIT")
                    return {k: prior[k] for k in
                            ("fetched", "accepted", "duplicates", "updated",
                             "rejected", "memberships")} | {"replayed": True}
                # Defect 2: generation/state fence.
                if job["status"] not in _COMMITTABLE:
                    raise CommitFenceError(
                        f"commit fence: job {job_id} is {job['status']}")
                if generation is not None and generation != job["generation"]:
                    raise CommitFenceError(
                        f"commit fence: stale generation {generation} "
                        f"(current {job['generation']}) for job {job_id}")
                # Defect 4: transactional policy enforcement, fail-closed.
                self.gate.check_commit(job["source"])
                # Defect 3: source validation for every observation.
                for obs in observations:
                    if obs.source != job["source"]:
                        raise PolicyDenied(
                            f"observation source {obs.source!r} does not match "
                            f"job source {job['source']!r}")
                for seq, obs in enumerate(observations):
                    if obs.validate() is not None:
                        counts["rejected"] += 1
                        continue
                    fp = obs.fingerprint()
                    search_text = normalize_search(
                        f"{obs.name} {obs.category} {obs.address}")
                    existing = w.execute(
                        "SELECT fingerprint, revision FROM places "
                        "WHERE source=? AND source_id=?",
                        (obs.source, obs.source_id)).fetchone()
                    if existing is None:
                        revision = 1
                        w.execute(
                            "INSERT INTO places(source,source_id,name,category,lat,lng,"
                            "address,phone,website,opening_hours,attribution,fingerprint,"
                            "search_text,revision,first_seen,last_seen) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                            (obs.source, obs.source_id, obs.name, obs.category, obs.lat,
                             obs.lng, obs.address, obs.phone, obs.website,
                             obs.opening_hours, obs.attribution, fp, search_text,
                             now, now))
                        counts["accepted"] += 1
                    elif existing["fingerprint"] == fp:
                        revision = existing["revision"]
                        w.execute("UPDATE places SET last_seen=? WHERE source=? AND source_id=?",
                                  (now, obs.source, obs.source_id))
                        counts["duplicates"] += 1
                    else:
                        revision = existing["revision"] + 1
                        w.execute(
                            "UPDATE places SET name=?,category=?,lat=?,lng=?,address=?,"
                            "phone=?,website=?,opening_hours=?,attribution=?,fingerprint=?,"
                            "search_text=?,revision=revision+1,last_seen=? "
                            "WHERE source=? AND source_id=?",
                            (obs.name, obs.category, obs.lat, obs.lng, obs.address,
                             obs.phone, obs.website, obs.opening_hours, obs.attribution,
                             fp, search_text, now, obs.source, obs.source_id))
                        counts["updated"] += 1
                    # Defect 1: immutable per-job observation snapshot.
                    w.execute(
                        "INSERT INTO observations(job_id,tile_index,seq,source,source_id,"
                        "name,category,lat,lng,address,phone,website,opening_hours,"
                        "attribution,fingerprint,search_text,revision,committed_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (job_id, tile_index, seq, obs.source, obs.source_id, obs.name,
                         obs.category, obs.lat, obs.lng, obs.address, obs.phone,
                         obs.website, obs.opening_hours, obs.attribution, fp,
                         search_text, revision, now))
                    cur = w.execute(
                        "INSERT OR IGNORE INTO memberships VALUES (?,?,?,?,?)",
                        (job_id, obs.source, obs.source_id, now, now))
                    if cur.rowcount:
                        counts["memberships"] += 1
                    else:
                        w.execute("UPDATE memberships SET last_seen=? WHERE job_id=? "
                                  "AND source=? AND source_id=?",
                                  (now, job_id, obs.source, obs.source_id))
                w.execute(
                    "INSERT INTO chunk_receipts(job_id,tile_index,chunk_key,payload_hash,"
                    "canonical_hash,fetched,accepted,duplicates,updated,rejected,"
                    "memberships,committed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (job_id, tile_index, f"{job_id}:{tile_index}", payload_hash,
                     canonical, counts["fetched"], counts["accepted"],
                     counts["duplicates"], counts["updated"], counts["rejected"],
                     counts["memberships"], now))
                # Mirror the legacy receipt into the v3 completed set so the
                # two commit paths stay consistent for the engine and the UI.
                w.execute(
                    "INSERT OR IGNORE INTO completed_ordinals(job_id,seed_id,ordinal,"
                    "committed_at) VALUES (?,?,?,?)", (job_id, "seed-0", tile_index, now))
                # Defect 6: checkpoint advances only over contiguous receipts.
                checkpoint = self._contiguous_checkpoint(w, job_id)
                w.execute(
                    "UPDATE jobs SET completed_tiles=?, "
                    "fetched=fetched+?, accepted=accepted+?, duplicates=duplicates+?, "
                    "updated=updated+?, rejected=rejected+?, memberships=memberships+?, "
                    "updated_at=? WHERE id=?",
                    (checkpoint, counts["fetched"], counts["accepted"],
                     counts["duplicates"], counts["updated"], counts["rejected"],
                     counts["memberships"], now, job_id))
                w.execute("COMMIT")  # ACK only after this succeeds
            except BaseException:
                try:
                    w.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        return counts | {"replayed": False}

    # -- v3: sealed plan, versioned streaming receipts, seed seal ---------
    def create_job_with_plan(self, spec: JobSpec, plan: list[dict]) -> Job:
        """Create a job and seal its task plan in the same transaction.

        plan items: {"seed_id": str, "ordinal": int, "task": dict}
        Ordinals must be exactly 0..n-1. Plan rows can never be updated or
        deleted (schema triggers), so a job's work plan is immutable.
        """
        self.gate.check_admission(spec.source, "bbox_category_search")
        ordinals = [int(p["ordinal"]) for p in plan]
        if len(set(ordinals)) != len(ordinals):
            raise PlanError("duplicate ordinals in job plan")
        if ordinals and sorted(ordinals) != list(range(len(ordinals))):
            raise PlanError("job plan ordinals must be 0..n-1")
        job = Job(id=uuid.uuid4().hex[:16], source=spec.source, category=spec.category,
                  bbox=spec.bbox, status="queued", total_tiles=len(plan),
                  created_at=_now(), updated_at=_now())
        with self._lock:
            w = self._writer
            w.execute("BEGIN IMMEDIATE")
            try:
                w.execute(
                    "INSERT INTO jobs(id,source,category,south,west,north,east,status,"
                    "total_tiles,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (job.id, job.source, job.category, *spec.bbox.as_tuple(), job.status,
                     job.total_tiles, job.created_at, job.updated_at))
                for p in plan:
                    w.execute(
                        "INSERT INTO job_plan(job_id,seed_id,ordinal,task_json,created_at)"
                        " VALUES (?,?,?,?,?)",
                        (job.id, str(p["seed_id"]), int(p["ordinal"]),
                         json.dumps(p.get("task", {}), sort_keys=True,
                                    ensure_ascii=False), job.created_at))
                w.execute("COMMIT")
            except BaseException:
                try:
                    w.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        return job

    def plan_rows(self, job_id: str) -> list[dict]:
        conn = self._connect(writer=False)
        try:
            return [dict(r) for r in conn.execute(
                "SELECT seed_id, ordinal, task_json FROM job_plan WHERE job_id=? "
                "ORDER BY ordinal", (job_id,))]
        finally:
            conn.close()

    @staticmethod
    def _contiguous_ordinals(w: sqlite3.Connection, job_id: str) -> int:
        rows = [r[0] for r in w.execute(
            "SELECT ordinal FROM completed_ordinals WHERE job_id=? ORDER BY ordinal",
            (job_id,))]
        done = 0
        for o in rows:
            if o == done:
                done += 1
            elif o > done:
                break
        return done

    def commit_chunk_v3(self, job_id: str, seed_id: str, chunk_id: str, ordinal: int,
                        observations: list[PlaceObservation], generation: int, *,
                        terminal: bool = False, payload_hash: str = "") -> dict:
        """Commit one streamed chunk under the sealed plan. generation is required.

        Order of checks inside the single transaction: plan membership, then
        replay identity (same chunk id and ordinal), then the generation/state
        fence, then policy, then source match. A replay is acknowledged only
        when the caller holds the current generation and the job is
        committable; a stale-generation replay is rejected (GOS-R01).
        """
        if generation is None:
            raise TypeError("commit_chunk_v3 requires an explicit generation")
        counts = dict(fetched=len(observations), accepted=0, duplicates=0,
                      updated=0, rejected=0, memberships=0)
        canonical = canonical_payload_hash(observations)
        now = _now()
        with self._lock:
            w = self._writer
            w.execute("BEGIN IMMEDIATE")
            try:
                job = w.execute(
                    "SELECT source, status, total_tiles, generation FROM jobs WHERE id=?",
                    (job_id,)).fetchone()
                if job is None:
                    raise KeyError(f"unknown job {job_id}")
                plan = w.execute(
                    "SELECT seed_id FROM job_plan WHERE job_id=? AND ordinal=?",
                    (job_id, ordinal)).fetchone()
                if plan is None:
                    raise PlanError(
                        f"ordinal {ordinal} is not in the sealed plan for job {job_id}")
                if plan["seed_id"] != seed_id:
                    raise PlanError(
                        f"ordinal {ordinal} belongs to seed {plan['seed_id']!r}, "
                        f"not {seed_id!r}")
                prior = w.execute(
                    "SELECT * FROM chunk_receipts_v3 WHERE job_id=? AND seed_id=? "
                    "AND chunk_id=? AND ordinal=?",
                    (job_id, seed_id, chunk_id, ordinal)).fetchone()
                if prior is not None:
                    if job["status"] not in _COMMITTABLE:
                        raise CommitFenceError(
                            f"commit fence: job {job_id} is {job['status']}")
                    if generation != job["generation"]:
                        raise CommitFenceError(
                            f"commit fence: stale generation {generation} "
                            f"(current {job['generation']}) for job {job_id}")
                    if prior["canonical_hash"] != canonical:
                        raise ChunkConflictError(
                            f"chunk {job_id}:{seed_id}:{chunk_id}:{ordinal} already "
                            "committed with different payload")
                    w.execute("COMMIT")
                    return {k: prior[k] for k in
                            ("fetched", "accepted", "duplicates", "updated",
                             "rejected", "memberships")} | {
                        "replayed": True, "ordinal": ordinal,
                        "terminal": bool(prior["terminal"])}
                if job["status"] not in _COMMITTABLE:
                    raise CommitFenceError(
                        f"commit fence: job {job_id} is {job['status']}")
                if generation != job["generation"]:
                    raise CommitFenceError(
                        f"commit fence: stale generation {generation} "
                        f"(current {job['generation']}) for job {job_id}")
                self.gate.check_commit(job["source"])
                for obs in observations:
                    if obs.source != job["source"]:
                        raise PolicyDenied(
                            f"observation source {obs.source!r} does not match "
                            f"job source {job['source']!r}")
                # Streamed chunks append under the same tile: observation seq
                # continues from whatever this ordinal already holds.
                seq_base = w.execute(
                    "SELECT COUNT(*) FROM observations WHERE job_id=? AND tile_index=?",
                    (job_id, ordinal)).fetchone()[0]
                for seq, obs in enumerate(observations, start=seq_base):
                    if obs.validate() is not None:
                        counts["rejected"] += 1
                        continue
                    fp = obs.fingerprint()
                    search_text = normalize_search(
                        f"{obs.name} {obs.category} {obs.address}")
                    existing = w.execute(
                        "SELECT fingerprint, revision FROM places "
                        "WHERE source=? AND source_id=?",
                        (obs.source, obs.source_id)).fetchone()
                    if existing is None:
                        revision = 1
                        w.execute(
                            "INSERT INTO places(source,source_id,name,category,lat,lng,"
                            "address,phone,website,opening_hours,attribution,fingerprint,"
                            "search_text,revision,first_seen,last_seen) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                            (obs.source, obs.source_id, obs.name, obs.category, obs.lat,
                             obs.lng, obs.address, obs.phone, obs.website,
                             obs.opening_hours, obs.attribution, fp, search_text,
                             now, now))
                        counts["accepted"] += 1
                    elif existing["fingerprint"] == fp:
                        revision = existing["revision"]
                        w.execute("UPDATE places SET last_seen=? WHERE source=? AND source_id=?",
                                  (now, obs.source, obs.source_id))
                        counts["duplicates"] += 1
                    else:
                        revision = existing["revision"] + 1
                        w.execute(
                            "UPDATE places SET name=?,category=?,lat=?,lng=?,address=?,"
                            "phone=?,website=?,opening_hours=?,attribution=?,fingerprint=?,"
                            "search_text=?,revision=revision+1,last_seen=? "
                            "WHERE source=? AND source_id=?",
                            (obs.name, obs.category, obs.lat, obs.lng, obs.address,
                             obs.phone, obs.website, obs.opening_hours, obs.attribution,
                             fp, search_text, now, obs.source, obs.source_id))
                        counts["updated"] += 1
                    w.execute(
                        "INSERT INTO observations(job_id,tile_index,seq,source,source_id,"
                        "name,category,lat,lng,address,phone,website,opening_hours,"
                        "attribution,fingerprint,search_text,revision,committed_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (job_id, ordinal, seq, obs.source, obs.source_id, obs.name,
                         obs.category, obs.lat, obs.lng, obs.address, obs.phone,
                         obs.website, obs.opening_hours, obs.attribution, fp,
                         search_text, revision, now))
                    cur = w.execute(
                        "INSERT OR IGNORE INTO memberships VALUES (?,?,?,?,?)",
                        (job_id, obs.source, obs.source_id, now, now))
                    if cur.rowcount:
                        counts["memberships"] += 1
                    else:
                        w.execute("UPDATE memberships SET last_seen=? WHERE job_id=? "
                                  "AND source=? AND source_id=?",
                                  (now, job_id, obs.source, obs.source_id))
                w.execute(
                    "INSERT INTO chunk_receipts_v3(job_id,seed_id,chunk_id,ordinal,"
                    "generation,canonical_hash,fetched,accepted,duplicates,updated,"
                    "rejected,memberships,terminal,committed_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (job_id, seed_id, chunk_id, ordinal, generation, canonical,
                     counts["fetched"], counts["accepted"], counts["duplicates"],
                     counts["updated"], counts["rejected"], counts["memberships"],
                     1 if terminal else 0, now))
                if terminal:
                    w.execute(
                        "INSERT OR IGNORE INTO completed_ordinals(job_id,seed_id,ordinal,"
                        "committed_at) VALUES (?,?,?,?)",
                        (job_id, seed_id, ordinal, now))
                checkpoint = self._contiguous_ordinals(w, job_id)
                w.execute(
                    "UPDATE jobs SET completed_tiles=?, "
                    "fetched=fetched+?, accepted=accepted+?, duplicates=duplicates+?, "
                    "updated=updated+?, rejected=rejected+?, memberships=memberships+?, "
                    "updated_at=? WHERE id=?",
                    (checkpoint, counts["fetched"], counts["accepted"],
                     counts["duplicates"], counts["updated"], counts["rejected"],
                     counts["memberships"], now, job_id))
                w.execute("COMMIT")
            except BaseException:
                try:
                    w.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        return counts | {"replayed": False, "ordinal": ordinal,
                         "terminal": terminal, "checkpoint": checkpoint}

    def seal_seed(self, job_id: str, seed_id: str, generation: int) -> dict:
        """Write the durable completion marker for one seed.

        Refused unless every planned ordinal of that seed holds a terminal
        receipt. A seed with no planned ordinals is an explicit empty seed and
        may be sealed with zero terminal receipts.
        """
        if generation is None:
            raise TypeError("seal_seed requires an explicit generation")
        with self._lock:
            w = self._writer
            w.execute("BEGIN IMMEDIATE")
            try:
                job = w.execute(
                    "SELECT status, generation FROM jobs WHERE id=?", (job_id,)).fetchone()
                if job is None:
                    raise KeyError(f"unknown job {job_id}")
                if job["status"] not in _COMMITTABLE:
                    raise CommitFenceError(
                        f"seal fence: job {job_id} is {job['status']}")
                if generation != job["generation"]:
                    raise CommitFenceError(
                        f"seal fence: stale generation {generation} "
                        f"(current {job['generation']}) for job {job_id}")
                planned = [r[0] for r in w.execute(
                    "SELECT ordinal FROM job_plan WHERE job_id=? AND seed_id=? "
                    "ORDER BY ordinal", (job_id, seed_id))]
                done = {r[0] for r in w.execute(
                    "SELECT ordinal FROM completed_ordinals WHERE job_id=? AND seed_id=?",
                    (job_id, seed_id))}
                missing = [o for o in planned if o not in done]
                if missing:
                    raise SealError(
                        f"seed {seed_id!r} cannot be sealed: {len(missing)} of "
                        f"{len(planned)} ordinals have no terminal receipt")
                terminal = w.execute(
                    "SELECT COUNT(*) FROM chunk_receipts_v3 WHERE job_id=? AND seed_id=? "
                    "AND terminal=1", (job_id, seed_id)).fetchone()[0]
                w.execute(
                    "INSERT OR IGNORE INTO seed_completions(job_id,seed_id,generation,"
                    "terminal_receipts,ordinals,committed_at) VALUES (?,?,?,?,?,?)",
                    (job_id, seed_id, generation, terminal, len(planned), _now()))
                w.execute("COMMIT")
            except BaseException:
                try:
                    w.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        return {"sealed": True, "terminal_receipts": terminal, "ordinals": len(planned)}

    def start_attempt(self, job_id: str, seed_id: str, ordinal: int,
                      attempt: int) -> str:
        now = _now()
        with self._lock:
            self._writer.execute(
                "INSERT OR REPLACE INTO unit_attempts(job_id,seed_id,ordinal,attempt,"
                "started_at) VALUES (?,?,?,?,?)",
                (job_id, seed_id, ordinal, attempt, now))
        return now

    def finish_attempt(self, job_id: str, seed_id: str, ordinal: int, attempt: int,
                       outcome: str, detail: str = "") -> None:
        with self._lock:
            self._writer.execute(
                "UPDATE unit_attempts SET ended_at=?, outcome=?, detail=? "
                "WHERE job_id=? AND seed_id=? AND ordinal=? AND attempt=?",
                (_now(), outcome, detail[:500], job_id, seed_id, ordinal, attempt))

    def attempts_for(self, job_id: str) -> list[dict]:
        conn = self._connect(writer=False)
        try:
            return [dict(r) for r in conn.execute(
                "SELECT seed_id, ordinal, attempt, started_at, ended_at, outcome, detail "
                "FROM unit_attempts WHERE job_id=? ORDER BY ordinal, attempt",
                (job_id,))]
        finally:
            conn.close()

    def record_aliases(self, source: str, source_id: str,
                       aliases: list) -> dict:
        """Record typed source-scoped aliases; quarantine conflicting ones.

        An alias value already owned by a different source_id is not
        overwritten and not merged: it is returned as quarantined so the
        caller can log it. Recording is idempotent for the same owner.
        """
        recorded = 0
        quarantined: list[dict] = []
        now = _now()
        with self._lock:
            w = self._writer
            w.execute("BEGIN IMMEDIATE")
            try:
                for alias in aliases:
                    kind, value = alias.as_row()
                    owner = w.execute(
                        "SELECT source_id FROM place_aliases WHERE source=? AND kind=? "
                        "AND value=?", (source, kind, value)).fetchone()
                    if owner is None:
                        w.execute(
                            "INSERT INTO place_aliases(source,kind,value,source_id,"
                            "first_seen) VALUES (?,?,?,?,?)",
                            (source, kind, value, source_id, now))
                        recorded += 1
                    elif owner["source_id"] != source_id:
                        quarantined.append({"kind": kind, "value": value,
                                            "owner": owner["source_id"]})
                w.execute("COMMIT")
            except BaseException:
                try:
                    w.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        return {"recorded": recorded, "quarantined": quarantined}

    def aliases_for(self, source: str, source_id: str) -> list[dict]:
        conn = self._connect(writer=False)
        try:
            return [dict(r) for r in conn.execute(
                "SELECT kind, value FROM place_aliases WHERE source=? AND source_id=? "
                "ORDER BY kind, value", (source, source_id))]
        finally:
            conn.close()

    def has_completed_ordinal(self, job_id: str, ordinal: int) -> bool:
        conn = self._connect(writer=False)
        try:
            return conn.execute(
                "SELECT 1 FROM completed_ordinals WHERE job_id=? AND ordinal=?",
                (job_id, ordinal)).fetchone() is not None
        finally:
            conn.close()

    def seed_completion(self, job_id: str, seed_id: str) -> dict | None:
        conn = self._connect(writer=False)
        try:
            row = conn.execute(
                "SELECT * FROM seed_completions WHERE job_id=? AND seed_id=?",
                (job_id, seed_id)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    # -- derived display status (read-only; never written) -----------------
    def is_sealed(self, job_id: str) -> bool:
        """True when this job holds at least one durable completion marker."""
        conn = self._connect(writer=False)
        try:
            return conn.execute(
                "SELECT 1 FROM seed_completions WHERE job_id=? LIMIT 1",
                (job_id,)).fetchone() is not None
        finally:
            conn.close()

    def terminal_receipt_count(self, job_id: str) -> int:
        conn = self._connect(writer=False)
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM chunk_receipts_v3 WHERE job_id=? AND terminal=1",
                (job_id,)).fetchone()[0]
        finally:
            conn.close()

    def open_ordinal_count(self, job_id: str) -> int:
        """Planned ordinals that hold no terminal receipt yet."""
        conn = self._connect(writer=False)
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM job_plan p WHERE p.job_id=? AND NOT EXISTS ("
                "SELECT 1 FROM completed_ordinals c WHERE c.job_id=p.job_id "
                "AND c.ordinal=p.ordinal)", (job_id,)).fetchone()[0]
        finally:
            conn.close()

    def ordinal_states(self, job_id: str) -> list[str]:
        """Per-ordinal display state in plan order: committed, failed or open."""
        conn = self._connect(writer=False)
        try:
            planned = [r[0] for r in conn.execute(
                "SELECT ordinal FROM job_plan WHERE job_id=? ORDER BY ordinal",
                (job_id,))]
            done = {r[0] for r in conn.execute(
                "SELECT ordinal FROM completed_ordinals WHERE job_id=?", (job_id,))}
            failed = {r[0] for r in conn.execute(
                "SELECT DISTINCT ordinal FROM unit_attempts WHERE job_id=? "
                "AND outcome='failed'", (job_id,))}
            return ["committed" if o in done else "failed" if o in failed else "open"
                    for o in planned]
        finally:
            conn.close()

    def display_status(self, job: Job) -> str:
        """Effective status for display. 'partial' is derived, never stored.

        Partial means the run stopped on its own (stored status 'failed' or
        'interrupted'), at least one planned ordinal already holds a terminal
        receipt, at least one ordinal is still open, and no seed of the job is
        sealed. Every other case returns the stored status unchanged, so
        paused, cancelled, running, queued and completed are never rewritten.
        """
        if job.status not in ("failed", "interrupted"):
            return job.status
        if (self.terminal_receipt_count(job.id) > 0
                and self.open_ordinal_count(job.id) > 0
                and not self.is_sealed(job.id)):
            return "partial"
        return job.status

    # -- reads -------------------------------------------------------------
    # Job-scoped reads use the latest immutable observation per place within
    # that job (defect 1); unscoped reads use current place state.
    _JOB_LATEST = (
        "SELECT o.source,o.source_id,o.name,o.category,o.lat,o.lng,o.address,"
        "o.phone,o.website,o.opening_hours,o.attribution,o.fingerprint,"
        "o.search_text,o.revision,m.first_seen,o.committed_at AS last_seen "
        "FROM observations o JOIN memberships m ON m.job_id=o.job_id "
        "AND m.source=o.source AND m.source_id=o.source_id "
        "WHERE o.job_id=? AND NOT EXISTS (SELECT 1 FROM observations o2 "
        "WHERE o2.job_id=o.job_id AND o2.source=o.source "
        "AND o2.source_id=o.source_id AND (o2.tile_index,o2.seq)>(o.tile_index,o.seq))")

    def search_places(self, query: str = "", category: str = "", job_id: str = "",
                      cursor: str = "", limit: int = 50) -> dict:
        """Keyset-paginated search over committed places (stable order)."""
        limit = max(1, min(limit, 500))
        where, params = [], []
        if query:
            where.append("p.search_text LIKE ?")
            params.append(f"%{normalize_search(query)}%")
        if category:
            where.append("p.category=?")
            params.append(category)
        if cursor:
            src, sid = cursor.split("\x1f", 1)
            where.append("(p.source, p.source_id) > (?, ?)")
            params += [src, sid]
        if job_id:
            base = f"SELECT * FROM ({self._JOB_LATEST}) p"
            params = [job_id, *params]
        else:
            base = "SELECT p.* FROM places p"
        sql = (base + (" WHERE " + " AND ".join(where) if where else "")
               + " ORDER BY p.source, p.source_id LIMIT ?")
        conn = self._connect(writer=False)
        try:
            rows = conn.execute(sql, (*params, limit + 1)).fetchall()
        finally:
            conn.close()
        page = rows[:limit]
        next_cursor = (f"{page[-1]['source']}\x1f{page[-1]['source_id']}"
                       if len(rows) > limit and page else "")
        return {"places": [dict(r) for r in page], "next_cursor": next_cursor}

    def count_places(self, job_id: str = "") -> int:
        conn = self._connect(writer=False)
        try:
            if job_id:
                return conn.execute("SELECT COUNT(*) FROM memberships WHERE job_id=?",
                                    (job_id,)).fetchone()[0]
            return conn.execute("SELECT COUNT(*) FROM places").fetchone()[0]
        finally:
            conn.close()

    def export_snapshot(self, job_id: str = "") -> list[dict]:
        """Consistent snapshot: single read transaction.

        Job-scoped export reflects exactly what that job committed
        (immutable observations), unaffected by later revisions (defect 1).
        """
        conn = self._connect(writer=False)
        try:
            conn.execute("BEGIN")
            if job_id:
                rows = conn.execute(
                    f"SELECT * FROM ({self._JOB_LATEST}) ORDER BY source, source_id",
                    (job_id,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM places ORDER BY source, source_id").fetchall()
            conn.execute("COMMIT")
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def close(self) -> None:
        with self._lock:
            self._writer.close()
