# BLOCKED (S08): must run on real Windows x64; Linux evidence is not a pass.
# PyInstaller onedir, no UPX/onefile (RUNTIME_CONTRACTS).
uv sync --locked
uv run --with pyinstaller pyinstaller --onedir --name PlacesDataEngine `
  --collect-submodules places_data_engine src/places_data_engine/__main__.py
