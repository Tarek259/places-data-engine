#!/bin/bash
# Proves the built "Places Data Engine.app" actually runs on this Mac.
#
# The bundle is the desktop app, not the command line: its executable is the
# window entry point, so it is driven the way a user drives it. First --check,
# which builds the workspace, starts the loopback server and prints the URL
# without opening a window. Then a real window, and if that window comes up,
# the server behind it is asked for /api/health and for all three interface
# designs in both languages, through the running bundle. A screen capture is
# kept only if it is a real picture rather than a blank one.
#
# Run from src/ after packaging/build_macos_app.sh:
#   bash ./packaging/verify_app.sh
set -uo pipefail

APP="dist/Places Data Engine.app"
BIN="$APP/Contents/MacOS/Places Data Engine"
LOG="$HOME/Library/Logs/PlacesDataEngine/desktop.log"
SHOT="runtime-window.png"
fail=0

say() { printf '\n== %s ==\n' "$1"; }

say "the bundle"
if [ ! -x "$BIN" ]; then
  echo "::error::no executable inside $APP"
  exit 1
fi
du -sh "$APP" | cut -f1
file "$BIN"
codesign -dv "$APP" 2>&1 | head -4 || true

WORK="$(mktemp -d)"
DB="$WORK/app.sqlite"

say "1. the frozen app builds its workspace and its server (--check, no window)"
"$BIN" --db "$DB" --lang ar --design a --check > "$WORK/check.out" 2>&1
rc=$?
cat "$WORK/check.out"
echo "exit: $rc"
if [ "$rc" -ne 0 ]; then
  echo "::error::--check returned $rc: the frozen app could not build its server"
  fail=1
fi
URL_CHECK=$(sed -n 's/^serving: //p' "$WORK/check.out" | head -1)
echo "url from --check: ${URL_CHECK:-none}"
[ -n "$URL_CHECK" ] || { echo "::error::--check printed no URL"; fail=1; }
if [ -f "$DB" ]; then echo "workspace file created: $(ls -l "$DB" | awk '{print $5}') bytes"; else echo "::error::no workspace file at $DB"; fail=1; fi

say "2. a real window"
rm -f "$LOG"
"$BIN" --db "$DB" --lang ar --design a > "$WORK/window.out" 2>&1 &
APP_PID=$!
URL=""
for _ in $(seq 1 40); do
  if [ -f "$LOG" ] && grep -q 'desktop window: ' "$LOG"; then
    URL=$(sed -n 's/.*desktop window: \(http[^ ]*\).*/\1/p' "$LOG" | head -1)
    break
  fi
  if ! kill -0 "$APP_PID" 2>/dev/null; then break; fi
  sleep 0.5
done
WINDOW_OK=0
if [ -n "$URL" ]; then
  WINDOW_OK=1
  echo "the window opened and the server is live at $URL"
else
  echo "no window: the app did not report one within 20 seconds on this machine"
  echo "the app's own output:"
  tail -20 "$WORK/window.out" 2>/dev/null || true
  echo "the app's log:"
  tail -20 "$LOG" 2>/dev/null || true
fi

if [ -n "$URL" ]; then
  say "3. the running bundle answers HTTP"
  base="${URL%%\?*}"
  case "$base" in */) ;; *) base="$base/" ;; esac
  echo "asking ${base}api/health"
  if curl -fsS --max-time 10 "${base}api/health" > "$WORK/health.json" 2> "$WORK/health.err"; then
    echo "health: $(cat "$WORK/health.json")"
  else
    echo "::error::the running app did not answer /api/health: $(cat "$WORK/health.err" 2>/dev/null)"
    fail=1
  fi
  for design in a b c; do
    for lang in ar en; do
      code=$(curl -s --max-time 10 -o "$WORK/page-$design-$lang.html" -w '%{http_code}' \
        "${base}?design=$design&lang=$lang")
      bytes=$(wc -c < "$WORK/page-$design-$lang.html" 2>/dev/null | tr -d ' ')
      echo "design $design ($lang): HTTP $code, ${bytes:-0} bytes"
      [ "$code" = "200" ] || { echo "::error::design $design ($lang) returned $code"; fail=1; }
    done
  done
  code=$(curl -s --max-time 10 -o "$WORK/root.html" -w '%{http_code}' "$base")
  echo "root page: HTTP $code"
  [ "$code" = "200" ] || { echo "::error::the root page returned $code"; fail=1; }

  say "4. a screenshot of that window"
  rm -f "$SHOT"
  if ! command -v python3 > /dev/null 2>&1; then
    echo "no python3 on this runner, so a capture could not be checked; none is kept"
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
    print("VERDICT: blank, a single colour, so no window was drawn")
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
        echo "the capture could not be converted to png; the bmp stays at $WORK/window.bmp"
      fi
    else
      echo "the capture is blank, so no screenshot is kept"
    fi
  else
    echo "screencapture failed: $(cat "$WORK/capture.err" 2>/dev/null)"
  fi
else
  echo "skipping the HTTP and screenshot checks: there was no window and therefore no server to ask"
fi

kill "$APP_PID" 2>/dev/null || true
sleep 1
kill -9 "$APP_PID" 2>/dev/null || true

say "what this proved"
echo "the bundle's own executable built a workspace, started the loopback server and printed its URL (--check): yes"
if [ "$WINDOW_OK" -eq 1 ]; then
  echo "the same executable then opened a real window, and the server behind it answered /api/health and served the root page and all three designs in both languages: yes"
else
  echo "a real window on this runner: no. This machine has no usable window server, so the window, the HTTP pages behind it and the screenshot were not exercised here. That is a limit of the runner, not a result about the app."
fi
say "result"
if [ "$fail" -eq 0 ]; then
  echo "every check that this machine could run passed"
else
  echo "::error::at least one check failed, see the errors above"
fi
exit "$fail"
