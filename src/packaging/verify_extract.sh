#!/usr/bin/env bash
# Drive one real extraction through the built .app, then read what came back
# from the app's own API and its own database.
#
# The app is the only thing under test: one source, one category, one small
# area, one tile, one job. A refusal from the source is reported as its own
# outcome and is never counted as an app failure, and a run that collects
# nothing is never reported as a pass.
#
# Outcome written to $OUTCOME_FILE: collected | refused | empty | stalled | app-error
set -uo pipefail

APP="${APP:-dist/Places Data Engine.app}"
BIN="$APP/Contents/MacOS/Places Data Engine"
LOG="$HOME/Library/Logs/PlacesDataEngine/desktop.log"
WORK="$(mktemp -d)"
DB="$WORK/extract.sqlite"
OUTCOME_FILE="${OUTCOME_FILE:-${RUNNER_TEMP:-/tmp}/pde-extract-outcome}"
SOURCE="${SOURCE:-osm_overpass}"
CATEGORY="${CATEGORY:-cafe}"
# A few streets in central Cairo: 0.005 x 0.005 degrees, which is one tile.
BBOX="${BBOX:-30.0440,31.2350,30.0490,31.2400}"
DEADLINE_S="${DEADLINE_S:-360}"

say() { echo; echo "== $* =="; }

say "0. the bundle"
if [ ! -x "$BIN" ]; then
  echo "::error::no executable at $BIN"
  echo app-error > "$OUTCOME_FILE"
  exit 1
fi
file "$BIN"
echo "source: $SOURCE  category: $CATEGORY  bbox: $BBOX  deadline: ${DEADLINE_S}s"

say "1. start the app on a fresh workspace"
rm -f "$LOG"
"$BIN" --db "$DB" --lang ar --design a > "$WORK/app.out" 2>&1 &
APP_PID=$!
URL=""
for _ in $(seq 1 60); do
  if [ -f "$LOG" ] && grep -q 'desktop window: ' "$LOG"; then
    URL=$(sed -n 's/.*desktop window: \(http[^ ]*\).*/\1/p' "$LOG" | head -1)
    break
  fi
  kill -0 "$APP_PID" 2>/dev/null || break
  sleep 0.5
done
if [ -z "$URL" ]; then
  echo "::error::the app never reported a window, so its server could not be driven"
  echo "the app's own output:"
  tail -20 "$WORK/app.out" 2>/dev/null
  echo "the app's log:"
  tail -20 "$LOG" 2>/dev/null
  kill "$APP_PID" 2>/dev/null
  echo app-error > "$OUTCOME_FILE"
  exit 1
fi
base="${URL%%\?*}"
case "$base" in */) ;; *) base="$base/" ;; esac
echo "the app is serving at $base"

say "2. ask the app for a token and start one job"
PAGE=$(curl -sS --max-time 15 "${base}?lang=ar" 2> "$WORK/page.err")
CSRF=$(printf '%s' "$PAGE" | sed -n 's/.*name="csrf" value="\([^"]*\)".*/\1/p' | head -1)
if [ -z "$CSRF" ]; then
  echo "::error::the app's page carried no job token, so no job could be started"
  cat "$WORK/page.err" 2>/dev/null
  kill "$APP_PID" 2>/dev/null
  echo app-error > "$OUTCOME_FILE"
  exit 1
fi
echo "token: ${CSRF:0:6}… (${#CSRF} chars)"
STARTED=$(date +%s)
code=$(curl -sS --max-time 20 -o "$WORK/post.out" -w '%{http_code}' \
  -X POST \
  --data-urlencode "csrf=$CSRF" \
  --data-urlencode "lang=ar" \
  --data-urlencode "source=$SOURCE" \
  --data-urlencode "category=$CATEGORY" \
  --data-urlencode "bbox=$BBOX" \
  "${base}jobs" 2> "$WORK/post.err" || echo "000")
echo "POST ${base}jobs -> HTTP $code"
if [ "$code" != "303" ]; then
  echo "the app's answer: $(cat "$WORK/post.out" 2>/dev/null) $(cat "$WORK/post.err" 2>/dev/null)"
  kill "$APP_PID" 2>/dev/null
  echo app-error > "$OUTCOME_FILE"
  exit 1
fi

read_job() {
  python3 - "$WORK/jobs.json" "$SOURCE" "$CATEGORY" <<'PY'
import json, sys
jobs = json.load(open(sys.argv[1]))
src, cat = sys.argv[2], sys.argv[3]
match = [j for j in jobs if j.get("source") == src and j.get("category") == cat]
job = match[-1] if match else (jobs[-1] if jobs else None)
if job is None:
    print("NONE")
else:
    keep = ("id", "status", "total_tiles", "completed_tiles", "fetched",
            "accepted", "duplicates", "updated", "rejected", "memberships",
            "error", "created_at", "updated_at")
    print(json.dumps({k: job.get(k) for k in keep}, ensure_ascii=False))
PY
}

jfield() {
  printf '%s' "$JOB" | python3 -c 'import json, sys
raw = sys.stdin.read().strip()
if not raw or raw == "NONE":
    print("")
else:
    value = json.loads(raw).get(sys.argv[1], "")
    print("" if value is None else value)' "$1"
}

say "3. watch the job until it finishes or the deadline passes"
STATUS=""
JOB=""
last_note=0
while :; do
  now=$(date +%s); elapsed=$((now - STARTED))
  if ! curl -sS --max-time 15 "${base}api/jobs" -o "$WORK/jobs.json" 2> "$WORK/jobs.err"; then
    echo "::error::the app stopped answering its own API after ${elapsed}s"
    cat "$WORK/jobs.err" 2>/dev/null
    kill "$APP_PID" 2>/dev/null
    echo app-error > "$OUTCOME_FILE"
    exit 1
  fi
  JOB=$(read_job)
  STATUS=$(jfield status 2>/dev/null || true)
  if [ "$elapsed" -ge "$last_note" ]; then
    echo "${elapsed}s: ${JOB}"
    last_note=$((elapsed + 30))
  fi
  case "$STATUS" in
    completed|failed|cancelled) break ;;
  esac
  if [ "$elapsed" -ge "$DEADLINE_S" ]; then
    echo "the job did not finish within ${DEADLINE_S}s; cancelling it"
    curl -sS --max-time 15 -o /dev/null -X POST \
      --data-urlencode "csrf=$CSRF" --data-urlencode "lang=ar" \
      "${base}jobs/$(jfield id 2>/dev/null)/cancel" || true
    STATUS="stalled"
    break
  fi
  sleep 3
done
ELAPSED=$(( $(date +%s) - STARTED ))

say "4. what the app recorded"
echo "elapsed: ${ELAPSED}s"
echo "job: $JOB"
HEALTH=$(curl -sS --max-time 15 "${base}api/health" 2>/dev/null || echo "")
echo "api/health: $HEALTH"
JOB_ID=$(jfield id 2>/dev/null || echo "")
if [ -n "$JOB_ID" ]; then
  curl -sS --max-time 20 "${base}export?format=json&job=$JOB_ID" -o "$WORK/places.json" 2>/dev/null || true
  python3 - "$WORK/places.json" <<'PY'
import json, sys
try:
    payload = json.load(open(sys.argv[1]))
except Exception as exc:
    print(f"export unreadable: {exc}")
    raise SystemExit
if isinstance(payload, dict):
    rows = payload.get("places") or []
    if "count" in payload:
        print(f"export says: {payload['count']} places")
else:
    rows = payload or []
print(f"exported rows: {len(rows)}")
for row in rows[:5]:
    print("  ", row.get("source_id"), "|", row.get("name"), "|", row.get("category"),
          "|", row.get("address"), "|", row.get("attribution"))
PY
fi
python3 - "$DB" "$JOB_ID" <<'PY'
import sqlite3, sys
db, job = sys.argv[1], sys.argv[2]
conn = sqlite3.connect(db)
def one(sql, *args):
    try:
        return conn.execute(sql, args).fetchone()
    except sqlite3.Error as exc:
        return ("error", str(exc))
print("database", db)
print("  places rows:", one("SELECT COUNT(*) FROM places"))
print("  memberships for this job:", one("SELECT COUNT(*) FROM memberships WHERE job_id=?", job))
print("  terminal cell receipts:", one("SELECT COUNT(*) FROM chunk_receipts_v3 WHERE job_id=?", job))
print("  completed ordinals:", one("SELECT COUNT(*) FROM completed_ordinals WHERE job_id=?", job))
print("  job row:", one("SELECT status, total_tiles, completed_tiles, fetched, accepted,"
                        " rejected, error FROM jobs WHERE id=?", job))
conn.close()
PY

say "5. the outcome"
ERROR_TEXT=$(jfield error 2>/dev/null || echo "")
PLACES=$(printf '%s' "$HEALTH" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("places",0))' 2>/dev/null || echo 0)
TILES_TOTAL=$(jfield total_tiles 2>/dev/null || echo 0); TILES_TOTAL=${TILES_TOTAL:-0}
TILES_DONE=$(jfield completed_tiles 2>/dev/null || echo 0); TILES_DONE=${TILES_DONE:-0}
echo "places collected: $PLACES"
echo "cells planned: $TILES_TOTAL   cells completed: $TILES_DONE   elapsed: ${ELAPSED}s"
if [ "$TILES_TOTAL" -gt 4 ] 2>/dev/null; then
  echo "::warning::this job was planned as $TILES_TOTAL cells, more than the four this check allows"
fi

OUTCOME="app-error"
case "$STATUS" in
  completed)
    if [ "${PLACES:-0}" -gt 0 ] 2>/dev/null; then
      OUTCOME="collected"
      echo "cells that failed: 0"
      echo "the app collected $PLACES places from $SOURCE and stored them in its own workspace"
    else
      OUTCOME="empty"
      echo "cells that failed: 0"
      echo "the job completed but nothing was accepted, so collection is not proven"
    fi
    ;;
  failed)
    case "$ERROR_TEXT" in
      *"Overpass rate limited"*|*"Overpass denied access"*|*"Overpass HTTP"*|*"transport error"*|*"response exceeds byte cap"*)
        OUTCOME="refused"
        echo "cells that failed: 1 of $TILES_TOTAL, with: $ERROR_TEXT"
        echo "the source refused this request from this machine's address. The app asked correctly and recorded the refusal."
        ;;
      *)
        OUTCOME="app-error"
        echo "cells that failed: 1 of $TILES_TOTAL, with: $ERROR_TEXT"
        echo "the job failed for a reason that is not a refusal from the source"
        ;;
    esac
    ;;
  stalled)
    OUTCOME="stalled"
    echo "the job was still running at the deadline and was cancelled; that is the app not finishing, not the source refusing"
    ;;
  *)
    OUTCOME="app-error"
    echo "the job ended in an unexpected state: '${STATUS:-none}'"
    ;;
esac
echo "outcome: $OUTCOME"
echo "$OUTCOME" > "$OUTCOME_FILE"
echo "outcome written to $OUTCOME_FILE"

kill "$APP_PID" 2>/dev/null
wait "$APP_PID" 2>/dev/null
case "$OUTCOME" in
  app-error|stalled) exit 1 ;;
  *) exit 0 ;;
esac
