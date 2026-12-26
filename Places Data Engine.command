#!/bin/bash
# Places Data Engine — double-click launcher (macOS, Apple Silicon).
#
# What it does: opens a Terminal window, installs the environment from the
# frozen lockfile the first time (about a minute, ~35 MB), then opens the
# application window. The engine runs inside this process and serves only
# 127.0.0.1. Closing the window quits the app; Ctrl+C in this Terminal also
# quits it.
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE/src" || {
  echo "لم أجد مجلد src بجانب هذا الملف. فك ضغط الحزمة كاملة ثم انقر على الملف من داخلها."
  read -r -p "اضغط Enter للإغلاق..." _ || true
  exit 1
}

pause_on_error() {
  echo
  echo "-----------------------------------------------"
  read -r -p "اضغط Enter لإغلاق هذه النافذة..." _ || true
}

find_uv() {
  if command -v uv >/dev/null 2>&1; then command -v uv; return 0; fi
  for candidate in "$HOME/.local/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv; do
    if [ -x "$candidate" ]; then echo "$candidate"; return 0; fi
  done
  return 1
}

UV=$(find_uv) || {
  echo "uv غير مثبّت على هذا الجهاز، وهو أداة التثبيت التي تعتمد عليها الحزمة."
  echo
  echo "ثبّته بأحد الأمرين ثم انقر على هذا الملف مرة أخرى:"
  echo "  brew install uv"
  echo "  curl -LsSf https://astral.sh/uv/install.sh | sh"
  pause_on_error
  exit 1
}

if [ ! -f uv.lock ] || [ ! -f pyproject.toml ]; then
  echo "لم أجد uv.lock أو pyproject.toml داخل src."
  pause_on_error
  exit 1
fi

if [ ! -d .venv ]; then
  echo "التثبيت الأول: تهيئة البيئة من ملف القفل (نحو دقيقة، مرة واحدة فقط)..."
  echo
  if ! "$UV" sync --frozen --extra desktop; then
    echo
    echo "فشل تثبيت البيئة. النص أعلاه هو سبب الفشل."
    pause_on_error
    exit 1
  fi
  echo
fi

echo "تشغيل محرك بيانات الأماكن..."
echo
"$UV" run --frozen --extra desktop places-data-engine desktop "$@"
status=$?

if [ "$status" -ne 0 ]; then
  echo
  echo "خرج التطبيق برمز $status. النص أعلاه يوضح السبب."
  pause_on_error
fi
exit "$status"
