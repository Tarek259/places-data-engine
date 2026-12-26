# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: Places Data Engine.app (macOS, unsigned).

Run it through packaging/build_macos_app.sh, which sets the working directory to
the archive root, so the paths below stay relative.

Why PyInstaller and not Briefcase or a hand-rolled .app wrapper:
  * The engine already freezes cleanly with PyInstaller (measured on Linux:
    onedir 38,363,303 bytes for the CLI), so the same tool carries the desktop
    entry without a second packaging pipeline to keep in sync.
  * PyInstaller's BUNDLE step writes a real .app with an Info.plist, a Dock
    icon slot and a bundle identifier, which is exactly what "opens as an
    application" means on macOS.
  * pywebview ships its own PyInstaller hook (entry point `pyinstaller40`,
    `webview/__pyinstaller/hook-webview.py`), so its JS payload is collected
    without hand-written data rules.
  * Briefcase would mean a second project layout and its own template to
    maintain for one app; a shell wrapper around the source tree gives a
    Terminal window, not a Dock application.

The webview on macOS is WKWebView, part of the OS: nothing Chromium-sized is
bundled. pyobjc frameworks come from pywebview's own darwin-only dependencies.
"""
from PyInstaller.utils.hooks import collect_submodules

APP_NAME = "Places Data Engine"
BUNDLE_ID = "com.placesdataengine.app"

hiddenimports = [
    # pywebview imports its backend inside a function, so modulegraph cannot
    # see it. On macOS the backend is cocoa (WKWebView).
    "webview.platforms.cocoa",
]
hiddenimports += collect_submodules("places_data_engine")

# Spike-only and build-only packages must never ride along in the bundle.
EXCLUDES = [
    "tkinter",
    "playwright",
    "patchright",
    "scrapling",
    "curl_cffi",
    "pytest",
    "PyQt6",
    "PySide6",
]

a = Analysis(
    ["packaging/entry_desktop.py"],
    pathex=["src"],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,          # native: arm64 on Apple Silicon, x86_64 on Intel
    codesign_identity=None,    # no certificate, no purchase
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)

app = BUNDLE(
    coll,
    name=f"{APP_NAME}.app",
    icon="packaging/PlacesDataEngine.icns",
    bundle_identifier=BUNDLE_ID,
    info_plist={
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1",
        "CFBundleInfoDictionaryVersion": "6.0",
        "LSMinimumSystemVersion": "11.0",
        "LSApplicationCategoryType": "public.app-category.productivity",
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": False,
        "NSHumanReadableCopyright": "Places Data Engine",
    },
)
