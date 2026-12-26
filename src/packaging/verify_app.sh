#!/bin/bash
# Proves the built "Places Data Engine.app" actually runs on this Mac.
#
# It does not re-run the Python test suite; it drives the frozen binary inside
# the bundle, headless, the way a user's machine would: the workspace, the
# source register, a run the policy gate must refuse, the local server with its
# health endpoint and the three interface designs. Then it tries a real window
# and a screenshot, and says plainly whether the capture is a real picture or a
# blank one.
#
# Run from src/ after packaging/build_macos_app.sh:
#   ./packaging/verify_app.sh
set -uo pipefail

APP="dist/Places Data Engine.app"
BIN="$APP/Contents/MacOS/Places Data Engine"
SHOT="runtime-window.png"
fail=0

say() { printf '\n== %s ==\n' "$1"; }

say "the bundle"
if [ ! -x "$BIN" ]; then
  echo "::error::no executable inside $APP"
  exit 1
fi
ls -ld "$APP"
du -sh "$APP" | cut -f1
file "$BIN"
codesign -dv "$APP" 2>&1 | head -4 || true

WORK="$(mktemp -d)"
DB="$WORK/app.sqlite"
echo "workspace: $DB"

say "1. init"
"$BIN" --db "$DB" init
rc=$?
echo "exit: $rc"
[ "$rc" -eq 0 ] || { echo "::error::init returned $rc"; fail=1; }

say "2. sources"
"$BIN" --db "$DB" sources
rc=$?
echo "exit: $rc"
[ "$rc" -eq 0 ] || { echo "::error::sources returned $rc"; fail=1; }

say "3. a run the policy gate must refuse"
"$BIN" --db "$DB" run --source google_maps --category cafe --bbox "30.00,31.20,30.05,31.25"
rc=$?
echo "exit: $rc (expected 2: policy refusal, not a crash and not a success)"
[ "$rc" -eq 2 ] || { echo "::error::expected exit 2 from the policy gate, got $rc"; fail=1; }

say "4. serve, health, and the three designs"
"$BIN" --db "$DB" serve --port 8765 > "$WORK/serve.log" 2>&1 &
SRV=$!
ready=0
for _ in $(seq 1 40); do
  if curl -fsS "http://127.0.0.1:8765/api/health" > "$WORK/health.json" 2>/dev/null; then
    ready=1
    break
  fi
  sleep 0.5
done
if [ "$ready" -eq 1 ]; then
  echo "health: $(cat "$WORK/health.json")"
else
  echo "::error::the server never answered /api/health"
  cat "$WORK/serve.log" || true
  fail=1
fi
for design in a b c; do
  for lang in ar en; do
    code=$(curl -s -o "$WORK/page-$design-$lang.html" -w '%{http_code}' \
      "http://127.0.0.1:8765/?design=$design&lang=$lang")
    bytes=$(wc -c < "$WORK/page-$design-$lang.html" | tr -d ' ')
    echo "design $design ($lang): HTTP $code, $bytes bytes"
    [ "$code" = "200" ] || { echo "::error::design $design ($lang) returned $code"; fail=1; }
  done
done
code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8765/")
echo "root page: HTTP $code"
[ "$code" = "200" ] || { echo "::error::the root page returned $code"; fail=1; }
kill "$SRV" 2>/dev/null || true
wait "$SRV" 2>/dev/null || true

say "5. a real window, if this machine has a window server"
"$BIN" --db "$DB" desktop --lang ar --design a > "$WORK/desktop.log" 2>&1 &
DPID=$!
sleep 15
rm -f "$SHOT"
if ! command -v python3 > /dev/null 2>&1; then
  echo "no python3 on this runner, so the capture cannot be checked; nothing is kept"
elif screencapture -x -t bmp "$WORK/window.bmp" 2> "$WORK/capture.err"; then
  if python3 - "$WORK/window.bmp" <<'PY'
import struct
import sys

data = open(sys.argv[1], "rb").read()
offset = struct.unpack_from("<I", data, 10)[0]
width = struct.unpack_from("<i", data, 18)[0]
height = abs(struct.unpack_from("<i", data, 22)[0])
bpp = struct.unpack_from("<H", data, 28)[0]
stride = ((width * bpp // 8) + 3) // 4 * 4
step_y = max(1, height // 60)
step_x = max(1, width // 60)
colours = set()
for y in range(0, height, step_y):
    row = offset + y * stride
    for x in range(0, width, step_x):
        i = row + x * (bpp // 8)
        colours.add(bytes(data[i:i + 3]))
print(f"image {width}x{height} {bpp}bpp, {len(colours)} distinct sampled colours")
if len(colours) <= 1:
    print("VERDICT: blank (a single colour, so no window was drawn)")
    sys.exit(1)
if len(colours) < 4:
    print("VERDICT: nearly blank")
    sys.exit(1)
print("VERDICT: a real picture, not a blank screen")
PY
  then
    if sips -s format png "$WORK/window.bmp" --out "$SHOT" > /dev/null 2>&1; then
      echo "screenshot written: $SHOT ($(wc -c < "$SHOT" | tr -d ' ') bytes)"
    else
      echo "could not convert the capture to png; the bmp is at $WORK/window.bmp"
    fi
  else
    echo "the capture is blank, so no screenshot is kept"
  fi
else
  echo "screencapture failed: $(cat "$WORK/capture.err" 2>/dev/null)"
  echo "this runner has no usable window server, which is expected on a headless machine"
fi
echo "desktop log:"
tail -20 "$WORK/desktop.log" 2>/dev/null || true
kill "$DPID" 2>/dev/null || true
wait "$DPID" 2>/dev/null || true

say "result"
if [ "$fail" -eq 0 ]; then
  echo "the frozen app ran: workspace, sources, policy refusal, server, health and all three designs"
else
  echo "::error::at least one headless check failed, see the errors above"
fi
exit "$fail"
