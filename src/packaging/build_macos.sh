#!/bin/sh
# BLOCKED (S08): must run on a real Mac ARM64; Linux evidence is not a pass.
# PyInstaller onedir, no UPX/onefile (RUNTIME_CONTRACTS). Signing/notarization
# is an owner decision before distribution.
set -eu
uv sync --locked
uv run --with pyinstaller pyinstaller --onedir --name PlacesDataEngine \
  --collect-submodules places_data_engine src/places_data_engine/__main__.py
