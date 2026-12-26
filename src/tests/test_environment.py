"""Smoke tests proving the prepared environment matches Handoff v1.5 contracts."""
import sqlite3
import sys
import sysconfig

import pytest


def test_python_314_gil():
    assert sys.version_info[:2] == (3, 14)
    assert not sysconfig.get_config_var("Py_GIL_DISABLED")


def test_sqlite_floor_and_features():
    assert sqlite3.sqlite_version_info >= (3, 51, 3)
    con = sqlite3.connect(":memory:")
    options = {r[0] for r in con.execute("PRAGMA compile_options")}
    assert "ENABLE_FTS5" in options
    assert "ENABLE_RTREE" in options


def test_scrapling_api_surface():
    """Environment contract for the S02 browser transport.

    Needs the `browser` extra (`uv sync --extra browser`); skipped otherwise so
    a default install stays runtime-only.
    """
    fetchers = pytest.importorskip("scrapling.fetchers")

    assert hasattr(fetchers, "FetcherSession")
    assert hasattr(fetchers, "AsyncStealthySession")
    # Removed in Scrapling v0.5 — Handoff v1.5 correction.
    assert not hasattr(fetchers, "AsyncDynamicSession")


def test_no_orjson():
    import importlib.util

    assert importlib.util.find_spec("orjson") is None
