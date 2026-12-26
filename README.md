# Places Data Engine

A local-first places data engine: one SQLite database, a bilingual (Arabic RTL /
English) interface served on loopback only, a command line, and a native macOS
window that hosts the interface in the system webview (WKWebView, not a bundled
browser).

محرك جمع بيانات الأماكن: قاعدة SQLite واحدة، واجهة عربية وإنجليزية على
`127.0.0.1` فقط، سطر أوامر، ونافذة macOS تستخدم webview النظام.

## Requirements

- macOS 14 or later on Apple Silicon (arm64). The bundle is built for the
  machine it is built on; there is no Intel or universal build.
- [uv](https://docs.astral.sh/uv/) 0.14.0. Python itself is installed by uv.
- Xcode Command Line Tools, only to build the Go worker.

## Run it

The shortest path is the double-clickable launcher at the top of the folder:

```
Places Data Engine.command
```

It installs the environment on first run (about a minute) and opens the window.
Full instructions, including the first-launch step macOS requires for an
unsigned app, are in `RUN-ON-MAC.md` (Arabic).

From a terminal:

```sh
cd src
uv sync --frozen --extra desktop
uv run places-data-engine desktop        # window
uv run places-data-engine serve          # headless, then open the printed URL
uv run places-data-engine --help         # the rest of the CLI
```

`desktop --check` builds the server in-process, prints the URL and exits
without opening a window; that is the path tests and CI use.

Data lives in `~/Library/Application Support/PlacesDataEngine/`, logs in
`~/Library/Logs/PlacesDataEngine/`, never next to the bundle.

## Build the .app

```sh
cd src
./packaging/build_macos_app.sh
open "dist/Places Data Engine.app"
```

PyInstaller in onedir mode, ad-hoc signed (`codesign --sign -`), no Apple
Developer account and no notarization. The icon is generated from code:
`python3 packaging/make_icon.py`.

## Tests

```sh
cd src
uv sync --frozen && uv run pytest -q
```

## Continuous integration

`.github/workflows/macos.yml` runs the suite on every push and pull request on
Linux, and builds the `.app` on `macos-14` — a real Apple Silicon runner — on a
tag (`v*`) or a manual run, then uploads the zipped bundle as an artifact.

## Layout

```
src/                 the Python package, tests, packaging, fixtures
workers/gosom/       Go worker that bridges the Gosom scraper
RUN-ON-MAC.md        the runbook, in Arabic
GOSOM-NOTICE.md      licence notice for the Gosom dependency (MIT)
```
