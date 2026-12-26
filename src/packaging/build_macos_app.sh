#!/bin/bash
# Builds "Places Data Engine.app" on the Mac that will run it.
#
# Unsigned on purpose: no Apple Developer account, no certificate, nothing
# purchased. macOS will therefore quarantine the app on first launch; the guide
# says what to click. Ad-hoc signing below only satisfies the arm64 kernel,
# which refuses to execute an unsigned binary; it is not notarization.
#
# The build is native: arm64 on Apple Silicon, x86_64 on Intel. No flag needed,
# and nothing here assumes which one the machine is.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "$(uname -s)" != "Darwin" ]; then
  echo "This builds a macOS .app and must run on macOS. Current system: $(uname -s)." >&2
  exit 2
fi

UV=$(command -v uv || true)
if [ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ]; then UV="$HOME/.local/bin/uv"; fi
if [ -z "$UV" ]; then
  echo "uv is not installed. Install it with:  brew install uv" >&2
  echo "or:  curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi

echo "arch: $(uname -m)"
"$UV" sync --frozen --extra desktop
"$UV" run --frozen --extra desktop --with pyinstaller==6.22.3 \
  pyinstaller --noconfirm --clean packaging/PlacesDataEngine.spec

APP="dist/Places Data Engine.app"
if [ ! -d "$APP" ]; then
  echo "build finished but $APP is missing" >&2
  exit 1
fi

# Ad-hoc signature (no identity), then drop any quarantine flag we created.
codesign --force --deep --sign - "$APP" || \
  echo "warning: ad-hoc signing failed; the app may still open" >&2
xattr -cr "$APP" 2>/dev/null || true

echo
echo "built: $APP"
echo "size:  $(du -sh "$APP" | cut -f1)"
echo "open it from Finder, or:  open \"$APP\""
