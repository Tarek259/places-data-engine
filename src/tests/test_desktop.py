"""Desktop shell tests: the server half only, no window, no display.

The window itself is proven by running the frozen build under Xvfb; these tests
cover the parts that must not regress: the ephemeral-port server, the URL the
window opens for each design direction, the per-user workspace path, and the
`desktop --check` path the CLI and CI use.
"""
import sys
import urllib.request

import pytest

from places_data_engine import desktop
from places_data_engine.cli import main as cli_main
from places_data_engine.models import BBox, JobSpec, PlaceObservation
from places_data_engine.store import Store

CAIRO = BBox(30.04, 31.23, 30.05, 31.24)


def _seed(db_path):
    store = Store(str(db_path))
    job = store.create_job_with_plan(JobSpec("osm_overpass", "cafe", CAIRO),
                                     [{"seed_id": "seed-1", "ordinal": 0, "task": {}}])
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [PlaceObservation(
        source="osm_overpass", source_id="node/1", name="مقهى النيل", category="cafe",
        lat=30.045, lng=31.235, attribution="© OpenStreetMap contributors")],
        store.get_job(job.id).generation, terminal=True)
    store.seal_seed(job.id, "seed-1", store.get_job(job.id).generation)
    store.set_job_status(job.id, "completed")
    store.close()


def test_build_server_serves_the_pages(tmp_path):
    db = tmp_path / "sub" / "app.sqlite"      # parent does not exist yet
    _seed(db)
    server, base, engine = desktop.build_server(db)
    try:
        assert server.server_address[0] == "127.0.0.1"
        assert server.server_address[1] != 0
        with urllib.request.urlopen(desktop.start_url(base)) as r:
            body = r.read().decode()
        assert r.status == 200 and 'dir="rtl"' in body
        with urllib.request.urlopen(desktop.start_url(base, "a", "en")) as r:
            design = r.read().decode()
        assert 'data-design="a"' in design and 'dir="ltr"' in design
    finally:
        server.shutdown()


def test_start_url_covers_every_direction():
    base = "http://127.0.0.1:1234/"
    assert desktop.start_url(base) == base + "?lang=ar"
    assert desktop.start_url(base, "plain", "en") == base + "?lang=en"
    for design in ("a", "b", "c"):
        assert desktop.start_url(base, design) == base + f"?design={design}&lang=ar"
        assert desktop.start_url(base, design, "en") == base + f"?design={design}&lang=en"


def test_designs_menu_lists_every_direction():
    assert [d for d, _ in desktop.DESIGNS] == ["plain", "a", "b", "c"]


def test_default_db_path_is_per_user(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "linux")
    path = desktop.default_db_path()
    assert path.is_absolute() and path.name == "app.sqlite"
    assert "places-data-engine" in str(path)


def test_cli_desktop_check_prints_the_url(tmp_path, capsys):
    db = tmp_path / "app.sqlite"
    _seed(db)
    assert cli_main(["--db", str(db), "desktop", "--check", "--design", "b"]) == 0
    out = capsys.readouterr().out
    assert "desktop workspace:" in out
    assert "design=b" in out and "lang=ar" in out


def test_desktop_main_check_does_not_need_a_gui(tmp_path, capsys):
    """--check must work on a machine with no display and no webview installed."""
    db = tmp_path / "app.sqlite"
    _seed(db)
    assert desktop.main(["--check", "--db", str(db)]) == 0
    assert "serving: http://127.0.0.1:" in capsys.readouterr().out


# -- lifecycle pieces -------------------------------------------------------

def test_app_dir_is_per_user(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    assert desktop.app_dir() == tmp_path / "places-data-engine"
    assert desktop.default_db_path() == tmp_path / "places-data-engine" / "app.sqlite"
    assert desktop.logs_dir() == tmp_path / "places-data-engine" / "logs"


def test_geometry_round_trip_and_clamp(tmp_path):
    path = tmp_path / "window.json"
    geo = desktop.Geometry(width=10, height=99999, x=-99999, y=400)
    geo.clamp()
    assert geo.width == 880 and geo.height == 4000
    assert geo.x == -4000 and geo.y == 400
    geo.save(path)
    again = desktop.Geometry.load(path)
    assert (again.width, again.height, again.x, again.y) == (geo.width, geo.height, geo.x, geo.y)


def test_geometry_survives_a_broken_file(tmp_path):
    path = tmp_path / "window.json"
    path.write_text("{not json", encoding="utf-8")
    geo = desktop.Geometry.load(path)
    assert (geo.width, geo.height) == (1280, 800)


def test_single_instance_focuses_the_first(tmp_path):
    import time as _time

    path = tmp_path / "instance.sock"
    first = desktop.SingleInstance(path)
    assert first.acquire() is True
    try:
        seen = []
        first.listen(lambda: seen.append(True))
        second = desktop.SingleInstance(path)
        assert second.acquire() is False
        deadline = _time.time() + 3
        while not seen and _time.time() < deadline:
            _time.sleep(0.05)
        assert seen, "the first instance never heard the focus request"
    finally:
        first.close()


def test_shipped_menu_has_no_design_switcher():
    titles = [node.title for node in desktop.menu_model()]
    assert not any("Design" in title for title in titles)
    assert any(title.startswith("File") for title in titles)
    assert any(title.startswith("View") for title in titles)
    assert any(title.startswith("Job") for title in titles)
    assert any(title.startswith("Help") for title in titles)


def test_debug_flag_brings_the_design_menu_back():
    model = desktop.menu_model(design_switcher=True)
    design_menu = next(node for node in model if "Design" in node.title)
    assert [item.arg for item in design_menu.items] == ["plain", "a", "b", "c"]


def test_view_menu_carries_the_three_screens():
    model = desktop.menu_model()
    view = next(node for node in model if node.title.startswith("View"))
    assert [item.arg for item in view.items] == ["/", "/jobs", "/results"]


def test_app_menu_opens_settings():
    model = desktop.menu_model()
    app_menu = next(node for node in model if node.title == "__app__")
    assert [item.action for item in app_menu.items] == ["preferences"]


def test_logging_writes_a_file(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop, "logs_dir", lambda: tmp_path / "logs")
    logfile = desktop.configure_logging()
    import logging as _logging
    _logging.getLogger("places_data_engine.desktop").info("hello from the test")
    for handler in _logging.getLogger().handlers:
        handler.flush()
    assert logfile.exists()
    assert "hello from the test" in logfile.read_text(encoding="utf-8")


# -- the page-to-shell bridge ----------------------------------------------

def test_reveal_path_refuses_anything_outside_the_data_folder(monkeypatch, tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.setattr(desktop, "app_dir", lambda: root)
    called = []
    monkeypatch.setattr(desktop, "reveal_folder", lambda p: called.append(p))

    api = desktop.DesktopApi()
    assert api.reveal_path(str(outside))["ok"] is False
    assert api.reveal_path(str(root / ".." / "elsewhere"))["ok"] is False
    assert api.reveal_path("/etc")["ok"] is False
    assert called == []


def test_reveal_path_accepts_a_folder_inside_and_reveals_its_parent(monkeypatch, tmp_path):
    root = tmp_path / "data"
    (root / "exports").mkdir(parents=True)
    target = root / "exports" / "places.csv"
    target.write_text("a,b\n", encoding="utf-8")
    monkeypatch.setattr(desktop, "app_dir", lambda: root)
    called = []
    monkeypatch.setattr(desktop, "reveal_folder", lambda p: called.append(p))

    api = desktop.DesktopApi()
    assert api.reveal_path(str(root / "exports"))["ok"] is True
    assert api.reveal_path(str(target))["ok"] is True
    assert called == [root / "exports", root / "exports"]
