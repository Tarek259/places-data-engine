"""Environment inventory.

Requires the `browser` extra (`uv sync --extra browser`): it imports scrapling.
Record the actual spike environment as evidence (not a product lock)."""
import json
import platform
import sqlite3
import subprocess
import sys
import sysconfig
from importlib import metadata
from pathlib import Path

PACKAGES = ["scrapling", "patchright", "httpx", "msgspec", "pydantic", "pytest"]


def main() -> None:
    con = sqlite3.connect(":memory:")
    inventory = {
        "purpose": "spike environment inventory on Muse Linux sandbox; not a product/release lock",
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version,
        "python_executable": sys.executable,
        "gil_disabled": sysconfig.get_config_var("Py_GIL_DISABLED"),
        "sqlite_version": sqlite3.sqlite_version,
        "sqlite_compile_options": [r[0] for r in con.execute("PRAGMA compile_options")],
        "uv_version": subprocess.run(
            ["uv", "--version"], capture_output=True, text=True, check=False
        ).stdout.strip(),
        "packages": {},
    }
    for name in PACKAGES:
        try:
            inventory["packages"][name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            inventory["packages"][name] = None
    # Scrapling 0.5.4 API surface check (Handoff v1.5 correction).
    try:
        import scrapling.fetchers as fetchers

        inventory["scrapling_fetchers_exports"] = sorted(
            n for n in dir(fetchers) if not n.startswith("_")
        )
        inventory["async_dynamic_session_present"] = hasattr(
            fetchers, "AsyncDynamicSession"
        )
    except Exception as exc:  # record, don't hide
        inventory["scrapling_import_error"] = repr(exc)

    out = Path(__file__).resolve().parent.parent / "evidence" / "environment.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(inventory, indent=2) + "\n")
    print(out)
    print(json.dumps({k: inventory[k] for k in
                      ("python", "gil_disabled", "sqlite_version", "packages",
                       "async_dynamic_session_present") if k in inventory}, indent=2))


if __name__ == "__main__":
    main()
