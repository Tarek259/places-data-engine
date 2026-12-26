# Places build state

Single working root: /workspace/places-build (persistent).
Ephemeral build area: /tmp (toolchain, venv at /tmp/phase1/venv, cloned gosom, harness binaries). Regenerate per HANDOFF.md if missing.

| Phase | Status | Evidence |
|---|---|---|
| 0 Gosom native spike | DONE (browser leg BLOCKED) | evidence/PHASE0-REPORT.md, phase0-gosom-2026-12-25-v2.zip |
| 1 Store v3 (sealed plan, streaming receipts, seal) | DONE - 57 tests pass, engine wired | evidence/phase1/REPORT.md |
| 2 Go worker + bridge | DONE - 68 tests pass, native worker run green | evidence/phase2/REPORT.md |
| 3 Provider data model | DONE - 79 tests pass, native run green | evidence/phase3/REPORT.md |
| 4 Coordinator + budgets | DONE - 86 tests pass, native run green | evidence/phase4/REPORT.md |
| 5 UI, scale, packaging | PARTIAL - UI fixed and rendered, ladder 1k-500k plus 1m cumulative, child-job gap closed, packaging BLOCKED | evidence/phase5/REPORT.md |
| 6 Partial display status + Mac archive | DONE - 98 tests pass, archive verified from a fresh extraction | evidence/phase6-partial/REPORT.md, Places_Data_Engine_Mac_2026-12-25.zip |
| 7 Three dashboard directions | DONE - 109 tests pass, three pages at /?design=a|b|c, rendered and inspected | evidence/phase7-designs/REPORT.md |
| 8 Dependency trim + one Linux freeze | DONE - default install 422MB -> 32MB (97 pass, 2 skip; 109 with extras), onedir 37MB / 15,092,778 bytes tar.gz | evidence/phase8-desktop-prep/REPORT.md |

Standing rules from the owner via main: Maps permission untouched in either direction; no network for source collection (fixtures and loopback only); no invented numbers; BLOCKED is never dressed as PASS.

## Phase 9 — desktop shell (2026-12-26 15:53 EET)
- Status: **shell stands**, proven on the frozen onedir build under Xvfb with a seeded workspace (8 jobs / 42 places).
- Code: `src/places_data_engine/desktop.py` (new), `cli.py` `desktop` subcommand (`--db --width --height --design --lang --check`), `pyproject.toml` `desktop` extra + `places-data-engine-desktop` script, `tests/test_desktop.py`. Suite: **115 passed**.
- Evidence: `/downloads/shell-proof/q1-plain.png` … `q5-design-c.png` (window, Design menu with 4 entries, Design A, B, C all rendering real data). App log URL: `http://127.0.0.1:46229/?lang=ar`.
- Size (measured): CLI onedir 38,363,303 B / 53 files → desktop onedir 583,655,036 B / 2,706 files, delta +545,291,733 B. This is the Linux Qt route (bundled Chromium) because this box has no `gi`/WebKit2. pywebview-only freeze 38 MB (+0.5 MB) but no window opens here. macOS/Windows expected ~+0.5 MB, **not proven here**.
- Not done: shell not yet in the Mac archive (awaiting Main's word). No signing, no accounts bought.
- Observed, not fixed: Design C top nav clipped at 1280px width.

## Phase 9b — Mac archive re-cut with the desktop shell (2026-12-26 15:59 EET)
- Deliverable: `Places_Data_Engine_Mac_2026-12-26.zip`, **213,257 bytes, 85 files**, SHA-256 `9d82df6637ee527c4851c3e993065ea1f71826c8d6c8af40383ee21342500e19` (supersedes the 202,893-byte 12-25 archive).
- Added: `src/places_data_engine/desktop.py`, `tests/test_desktop.py`, `desktop` extra in pyproject, regenerated uv.lock, cli.py `desktop` subcommand, MANIFEST.sha256 now 59 files.
- Verified from a clean extract: manifest **59/59 OK**; default `uv sync --frozen` venv 28,663,272 B → `103 passed, 2 skipped`; all three extras 416 MB → `115 passed`; `desktop --check` exit 0 prints workspace + loopback URL; no absolute paths in code/config (two historical evidence docs quote `~/workspace/...`); go.mod replace stays relative; darwin/arm64 cross-build **33,106,114 B** Mach-O arm64 with scraper at 0c97c9234ead3cbd1f4d7c7326916129fae9a95f.
- Guide: new section 15 (desktop: install, run, backend identification, pyobjc fix, Linux Qt trap with measured sizes), extras table row (`desktop` +6.1 MB), test counts updated, section 8 gained the desktop launch line.
- Code: `desktop.py` prints `desktop backend: <cocoa|qt|gtk|winforms>` when the window is ready. Not observed live here (no backend in the dev venv; the frozen build predates the line); the expression is read from pywebview 6.2.1's own `webview.guilib` module name.

## Phase 9c — native shell + macOS UX study, in progress (2026-12-26 16:14 EET)
- Child-process supervisor: backed out at Main's instruction (user said keep it as it is). supervisor.py and its tests deleted; cli/web/entry reverted; engine stays in-process with the server. Honest consequence to report: an engine crash takes the window with it.
- Desktop shell now has: Application Support + ~/Library/Logs paths and file logging, geometry persistence, single-instance focus (unix socket), menu model (App/File/View/Job/Help, Design only behind --design-switcher), macOS NSMenu patch (process name, own About, Settings Cmd+,, View Cmd+L/Cmd+R, Design Cmd+1..4 when enabled), App Nap activity assertion while a job runs (polls /api/jobs every 3s), hidden-until-drawn window, Settings window (Cmd+,) and Help window.
- Icon: plain marker chosen by Main; packaging/make_icon.py writes the .icns (7 sizes); wired into the spec's BUNDLE.
- Suite: 124 passed. Files: desktop.py (in-process main), desktop_native.py, packaging/{make_icon.py,PlacesDataEngine.spec,build_macos_app.sh,entry_desktop.py}, "Places Data Engine.command" at archive root, tests/test_desktop.py (12 tests).
- TODO next: Tier 1 #1/#5 type (13px base, rem scale, SF Arabic, zero tracking, Arabic line-height token) with before/after screenshots; Tier 2 #7-#13; Tier 3 #14-#17/#19; Tier 4 #20-#24; #25 numerals blocked on the user's decision 1.
- Then: Linux lifecycle proof (close -> no orphan, port closed; second launch focuses first), guide updates, archive re-cut with zip -y + manifest + clean-extract tests + symlink check, and the proved-vs-unverified report.
- Tool note: two heredocs in one bash call get rejected by the harness; use one heredoc per call.

## Phase 9d — archive re-cut with the shell and the UX tiers (2026-12-26 16:25 EET)
- **Deliverable**: `Places_Data_Engine_Mac_2026-12-26.zip`, 363,402 bytes, 99 files, SHA-256 `86ac322f5cd574508b38e122fa744b8031de31953c4f822d30033917d2951ad9`. Supersedes the 213,257-byte cut.
- Verified from a clean extract: MANIFEST 67/67 OK; all Python compiles; icon valid (116,993 bytes, plain marker); launcher `bash -n`; default venv 28,664,065 B → **119 passed, 2 skipped**; all extras 427,575,565 B → **131 passed**; `desktop --check` exit 0; workflow parses (test on ubuntu-latest, app on macos-14).
- In the tree: `desktop.py`, `desktop_native.py`, `table_ui.py`, packaging/{spec, build_macos_app.sh, entry_desktop.py, make_icon.py, PlacesDataEngine.icns}, `Places Data Engine.command`, `.github/workflows/macos.yml`, `.gitignore`, `README.md`, guide sections 0.1/15/16/17.
- Done against the UX study: Tier 1 #1-#6; Tier 2 #7-#13 (Reveal + Export Selected via the approved bridge and the `ids` parameter); Tier 3 #14-#19; Tier 4 #20/#21/#23, with #22/#24 needing no change and #25 blocked on the user's numerals decision.
- Not provable here: anything macOS — the .app build, WKWebView, NSMenu patch, badge, notification, App Nap, signing, Gatekeeper, geometry/single-instance on macOS, bundle size. The `macos-14` workflow is the first real Mac build once GitHub is connected.
- Open with the user: numerals (#25), header language toggle (#4), design direction A/B/C. Native toolbar deferred per the study.
- Honest limit recorded in guide 17.5: engine runs in-process, so an engine crash takes the window with it.
- Tool notes: one heredoc per bash call (two get rejected); avoid `'''` inside heredocs; prefer the write tool for files with mixed Arabic/quotes/backslashes.
