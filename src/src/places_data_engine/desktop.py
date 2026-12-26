"""Desktop shell: the loopback server in-process, shown in a native window.

The window is the operating system's webview, not a bundled browser engine:
WKWebView on macOS, WebView2 through WinForms on Windows, and GTK/WebKit or Qt
on Linux (pywebview picks whichever the machine provides). The server is the
same one the CLI serves; nothing about the engine or the pages changes.

The CLI stays headless. `places-data-engine desktop` is the only path that
opens a window, and `--check` builds the server, prints the URL and exits
without touching the GUI toolkit, so tests and CI never need a display.

What the shell owns, and the engine does not:
  * where data lives (per-user application support, never next to the bundle)
  * a log file under the user's log directory
  * the window's size and position across launches
  * one instance per user: a second launch focuses the first window
  * a clean quit: closing the window stops the server and frees the port

The three dashboard directions stay reachable from the window's menu, so the
owner can compare them inside the app instead of in a browser. The shell does
not pick one.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from .engine import JobEngine
from .store import Store
from .web import make_server

APP_NAME = "Places Data Engine"
APP_VERSION = "1.0.0"
APP_TITLE = "محرك بيانات الأماكن · Places Data Engine"
BUNDLE_ID = "com.placesdataengine.app"

# Menu entries for the design directions. "plain" is the dashboard that shipped
# before the exploration; the three lettered ones are the directions.
DESIGNS = (
    ("plain", "Dashboard (as it is) · لوحة التحكم الحالية"),
    ("a", "A · Ledger"),
    ("b", "B · Control room"),
    ("c", "C · Catalogue"),
)

#: The app's own screens, reachable from the View menu (⌘1/⌘2/⌘3).
SCREENS = (
    ("dashboard", "Dashboard · لوحة التحكم", "/"),
    ("jobs", "Jobs · المهام", "/jobs"),
    ("results", "Results · النتائج", "/results"),
)

log = logging.getLogger("places_data_engine.desktop")


# --------------------------------------------------------------------------
# Places on disk
# --------------------------------------------------------------------------

def app_dir() -> Path:
    """Per-user data directory, the way a desktop app is expected to behave."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PlacesDataEngine"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home()) / "PlacesDataEngine"
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "places-data-engine"


def logs_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "PlacesDataEngine"
    return app_dir() / "logs"


def default_db_path() -> Path:
    return app_dir() / "app.sqlite"


def configure_logging(level: int = logging.INFO) -> Path:
    """Send logs to a file under the log directory, and to stderr if there is one.

    A windowed bundle has no console: sys.stdout and sys.stderr are None, and a
    stray print() would raise. This makes the file the record.
    """
    path = logs_dir()
    path.mkdir(parents=True, exist_ok=True)
    logfile = path / "desktop.log"

    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = logging.FileHandler(logfile, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    if sys.stderr is not None:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(formatter)
        root.addHandler(stream)
    else:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w")

    return logfile


# --------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------

def start_url(base: str, design: str = "plain", lang: str = "ar") -> str:
    """The page the window opens: the plain dashboard or one design direction."""
    query = f"lang={lang}"
    if design != "plain":
        query = f"design={design}&{query}"
    return f"{base}?{query}"


def build_server(db_path: str | Path, host: str = "127.0.0.1") -> tuple:
    """Create the store and engine, bind the server on an ephemeral port, serve.

    Returns (server, base_url, engine). The server runs on a daemon thread; the
    caller shuts it down when the window closes.
    """
    path = Path(db_path)
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)

    engine = JobEngine(Store(str(path)))
    server = make_server(engine, port=0)
    if server.server_address[0] != host:
        server.shutdown()
        raise RuntimeError(f"server bound to {server.server_address[0]}, not {host}")
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, name="places-server",
                     daemon=True).start()
    return server, f"http://127.0.0.1:{port}/", engine


# --------------------------------------------------------------------------
# Window geometry
# --------------------------------------------------------------------------

@dataclass
class Geometry:
    width: int = 1280
    height: int = 800
    x: int | None = None
    y: int | None = None

    @classmethod
    def load(cls, path: Path) -> "Geometry":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        geo = cls(
            width=int(data.get("width", 1280)),
            height=int(data.get("height", 800)),
            x=data.get("x"),
            y=data.get("y"),
        )
        return geo.clamp()

    def clamp(self, min_w: int = 880, min_h: int = 560,
              max_w: int = 6000, max_h: int = 4000) -> "Geometry":
        self.width = max(min_w, min(max_w, self.width))
        self.height = max(min_h, min(max_h, self.height))
        if self.x is not None:
            self.x = max(-4000, min(8000, int(self.x)))
        if self.y is not None:
            self.y = max(-4000, min(8000, int(self.y)))
        return self

    def save(self, path: Path) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(
                {"width": self.width, "height": self.height, "x": self.x, "y": self.y},
                indent=2), encoding="utf-8")
        except OSError:
            log.exception("could not save the window geometry")


def capture_geometry(window, geo: Geometry) -> None:
    """Read the live window bounds into `geo`, ignoring any failure."""
    for attr in ("width", "height", "x", "y"):
        try:
            value = getattr(window, attr)
        except Exception:
            continue
        if isinstance(value, (int, float)) and value:
            setattr(geo, attr, int(value))


# --------------------------------------------------------------------------
# One instance per user
# --------------------------------------------------------------------------

class SingleInstance:
    """A unix-socket guard: the first window listens, later launches knock."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._socket = None
        self._thread = None

    @property
    def supported(self) -> bool:
        return hasattr(socket, "AF_UNIX")

    def acquire(self) -> bool:
        """True when this process owns the guard, False when someone else does."""
        if not self.supported:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists():
                if self.request_focus(self.path):
                    return False
                self.path.unlink(missing_ok=True)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.bind(str(self.path))
            sock.listen(4)
            self._socket = sock
            return True
        except OSError:
            log.exception("could not take the instance socket")
            return False

    def listen(self, on_focus) -> None:
        if self._socket is None:
            return

        def serve():
            while True:
                try:
                    conn, _ = self._socket.accept()
                except OSError:
                    return
                try:
                    data = conn.recv(64)
                except OSError:
                    data = b""
                finally:
                    conn.close()
                if b"focus" in data:
                    try:
                        on_focus()
                    except Exception:
                        log.exception("focus handler failed")

        self._thread = threading.Thread(target=serve, name="places-instance",
                                        daemon=True)
        self._thread.start()

    def close(self) -> None:
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:
                pass
            self._socket = None
        if self.supported:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def request_focus(path: Path) -> bool:
        """Ask the running instance to come forward. True if it answered."""
        if not hasattr(socket, "AF_UNIX"):
            return False
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(2.0)
            sock.connect(str(path))
            sock.sendall(b"focus\n")
            sock.close()
            return True
        except OSError:
            return False


# --------------------------------------------------------------------------
# Menu model
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class MenuItemNode:
    title: str
    action: str
    arg: object = None


@dataclass(frozen=True)
class SeparatorNode:
    pass


@dataclass(frozen=True)
class MenuNode:
    title: str
    items: tuple


def menu_model(designs=DESIGNS, design_switcher: bool = False) -> list:
    """The menu the shell asks for, as data, so it can be checked without a GUI.

    '__app__' is pywebview's marker for "these items belong in the application
    menu", which on macOS is where Settings belongs. The Design menu is a
    developer tool: it is only built when the shell is started with
    --design-switcher, so the shipped app never offers it.
    """
    menus = [
        MenuNode("__app__", (
            MenuItemNode("Settings… · الإعدادات", "preferences"),
        )),
        MenuNode("File · ملف", (
            MenuItemNode("New Job… · مهمة جديدة", "new_job"),
            MenuItemNode("Export Results… · تصدير النتائج", "export"),
            MenuItemNode("Close Window · إغلاق النافذة", "close_window"),
        )),
        MenuNode("View · عرض", tuple(
            MenuItemNode(title, "screen", path) for _key, title, path in SCREENS
        )),
        MenuNode("Job · المهمة", (
            MenuItemNode("Reveal Data Folder in Finder · إظهار مجلد البيانات", "reveal"),
        )),
        MenuNode("Help · مساعدة", (
            MenuItemNode("Places Data Engine Help · مساعدة التطبيق", "help"),
        )),
    ]
    if design_switcher:
        menus.append(MenuNode("Design · التصميم", tuple(
            MenuItemNode(label, "design", key) for key, label in designs
        )))
    return menus


def to_webview_menu(model, webview, actions: dict) -> list:
    """Convert the menu model into pywebview's Menu objects."""
    from webview.menu import Menu, MenuAction, MenuSeparator

    def handler(name, arg):
        def call():
            fn = actions.get(name)
            if fn is None:
                log.warning("menu action %s has no handler", name)
                return
            fn(arg) if arg is not None else fn()
        return call

    menus = []
    for node in model:
        items = []
        for item in node.items:
            if isinstance(item, SeparatorNode):
                items.append(MenuSeparator())
            else:
                items.append(MenuAction(item.title, handler(item.action, item.arg)))
        menus.append(Menu(node.title, items))
    return menus


def reveal_folder(path: Path) -> None:
    """Show a folder in the platform's file manager."""
    import subprocess

    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    try:
        if sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
        elif os.name == "nt":
            subprocess.run(["explorer", str(path)], check=False)
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
    except OSError:
        log.exception("could not reveal %s", path)


# --------------------------------------------------------------------------
# Preferences window
# --------------------------------------------------------------------------

def open_preferences(webview, db_path: Path, state: dict, set_language) -> None:
    """A small window with the facts a user needs: version, paths, language."""
    html = f"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<style>
 body {{ font: 14px/1.6 -apple-system, "SF Pro Text", "Segoe UI", sans-serif;
        margin: 0; padding: 22px 24px; background: #14171c; color: #e6e9ee; }}
 h1 {{ font-size: 16px; margin: 0 0 14px; font-weight: 600; }}
 dl {{ margin: 0; }}
 dt {{ color: #9aa3b2; font-size: 12px; margin-top: 12px; }}
 dd {{ margin: 2px 0 0; word-break: break-all; font-family: ui-monospace, Menlo, monospace;
       font-size: 12px; direction: ltr; text-align: right; }}
 .row {{ margin-top: 18px; display: flex; gap: 8px; }}
 button {{ font: inherit; padding: 6px 14px; border-radius: 8px; cursor: pointer;
           border: 1px solid #2b3340; background: #1d232c; color: #e6e9ee; }}
 button.primary {{ background: #1f9d63; border-color: #1f9d63; color: #fff; }}
</style></head><body>
<h1>التفضيلات · Preferences</h1>
<dl>
  <dt>الإصدار · Version</dt><dd>{APP_VERSION}</dd>
  <dt>قاعدة البيانات · Database</dt><dd>{db_path}</dd>
  <dt>السجلات · Logs</dt><dd>{logs_dir() / 'desktop.log'}</dd>
  <dt>اللغة · Language</dt><dd>{state['lang']}</dd>
</dl>
<div class="row">
  <button class="primary" onclick="pywebview.api.reveal()">إظهار مجلد البيانات</button>
  <button onclick="pywebview.api.language('ar')">العربية</button>
  <button onclick="pywebview.api.language('en')">English</button>
</div>
</body></html>"""

    class Api:
        def reveal(self):
            reveal_folder(app_dir())

        def language(self, lang):
            set_language(lang)

    webview.create_window("Preferences · التفضيلات", html=html, width=520,
                          height=380, js_api=Api())


HELP_HTML = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
 body { font: 13px/1.7 -apple-system, "SF Arabic", system-ui, sans-serif;
        background: #14171c; color: #e6e9ee; margin: 0; padding: 24px 28px; }
 h1 { font-size: 15px; margin: 0 0 12px; }
 table { border-collapse: collapse; width: 100%; }
 td { padding: 5px 0; border-bottom: 1px solid #232a34; }
 td:first-child { color: #9aa3b2; width: 9em; }
 kbd { font: 12px ui-monospace, Menlo, monospace; background: #1d232c;
       border: 1px solid #2b3340; border-radius: 5px; padding: 1px 6px; }
</style></head><body>
<h1>Places Data Engine - مساعدة</h1>
<table>
<tr><td><kbd>Cmd+1</kbd> <kbd>Cmd+2</kbd> <kbd>Cmd+3</kbd></td><td>لوحة التحكم · المهام · النتائج</td></tr>
<tr><td><kbd>Cmd+,</kbd></td><td>الإعدادات</td></tr>
<tr><td><kbd>Cmd+R</kbd></td><td>إعادة تحميل الصفحة</td></tr>
<tr><td><kbd>Cmd+L</kbd></td><td>تبديل اللغة</td></tr>
<tr><td><kbd>Cmd+Q</kbd></td><td>إنهاء التطبيق</td></tr>
</table>
<p style="color:#9aa3b2;margin-top:16px">يعمل المحرك محليا على هذا الجهاز فقط.</p>
</body></html>"""




class DesktopApi:
    """What the page may ask the shell to do. Nothing else is exposed.

    The page can ask for the app's own data folder to be revealed. It cannot
    hand the shell an arbitrary path: reveal_path resolves the argument and
    refuses anything that is not inside app_dir().
    """

    def reveal_data_folder(self):
        reveal_folder(app_dir())
        return {"ok": True}

    def reveal_path(self, path):
        try:
            resolved = Path(str(path)).expanduser().resolve()
        except (OSError, RuntimeError):
            return {"ok": False, "error": "unresolved path"}
        root = app_dir().resolve()
        if resolved != root and root not in resolved.parents:
            log.warning("refused to reveal %s: outside the app data folder", resolved)
            return {"ok": False, "error": "outside the app data folder"}
        if not resolved.exists():
            return {"ok": False, "error": "missing"}
        reveal_folder(resolved if resolved.is_dir() else resolved.parent)
        return {"ok": True}

def open_help(webview) -> None:
    webview.create_window("Help · مساعدة", html=HELP_HTML, width=520, height=380)


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="places-data-engine-desktop",
        description="Places Data Engine in a native window (OS webview).")
    parser.add_argument("--db", default=None,
                        help="SQLite workspace (default: per-user data directory)")
    parser.add_argument("--design", default="plain", choices=[d for d, _ in DESIGNS],
                        help="dashboard direction to open (default: plain)")
    parser.add_argument("--lang", default="ar", choices=["ar", "en"],
                        help="interface language (default: ar)")
    parser.add_argument("--width", type=int, default=None,
                        help="window width on first run (default 1280)")
    parser.add_argument("--height", type=int, default=None,
                        help="window height on first run (default 800)")
    parser.add_argument("--check", action="store_true",
                        help="build the server, print the URL, exit; no window")
    parser.add_argument("--design-switcher", action="store_true",
                        help="show the Design menu (developer tool; off in the app)")
    args = parser.parse_args(argv)

    logfile = configure_logging()
    db_path = Path(args.db) if args.db else default_db_path()
    log.info("desktop start: db=%s log=%s", db_path, logfile)

    server, base, _engine = build_server(db_path)
    url = start_url(base, args.design, args.lang)
    instance = None
    geometry = Geometry.load(app_dir() / "window.json")
    if args.width:
        geometry.width = args.width
    if args.height:
        geometry.height = args.height
    geometry.clamp()

    try:
        if args.check:
            print(f"desktop workspace: {db_path}")
            print(f"serving: {url}")
            return 0

        try:
            import webview
        except ImportError:
            print("pywebview is not installed; install the desktop extra: "
                  "uv sync --extra desktop", file=sys.stderr)
            return 2

        from . import desktop_native

        instance = SingleInstance(app_dir() / "instance.sock")
        if not instance.acquire():
            if SingleInstance.request_focus(instance.path):
                log.info("another instance is running; asked it to come forward")
                print("Places Data Engine is already running; brought its window forward.")
                return 0
            log.warning("instance socket was busy but unreachable; starting anyway")
            instance = None

        state = {"lang": args.lang, "design": args.design, "running": False}

        def goto(design):
            state["design"] = design
            if webview.windows:
                webview.windows[0].load_url(start_url(base, design, state["lang"]))

        def set_language(lang):
            state["lang"] = lang
            if webview.windows:
                webview.windows[0].load_url(start_url(base, state["design"], lang))

        def reload_page():
            if webview.windows:
                webview.windows[0].load_url(
                    start_url(base, state["design"], state["lang"]))

        def go_screen(path):
            if webview.windows:
                webview.windows[0].load_url(f"{base.rstrip('/')}{path}?lang={state['lang']}")

        actions = {
            "screen": go_screen,
            "new_job": lambda: go_screen("/"),
            "export": lambda: go_screen("/export"),
            "close_window": lambda: webview.windows and webview.windows[0].destroy(),
            "help": lambda: open_help(webview),
            "design": goto,
            "language": lambda: set_language("en" if state["lang"] == "ar" else "ar"),
            "reload": reload_page,
            "reveal": lambda: reveal_folder(app_dir()),
            "preferences": lambda: open_preferences(webview, db_path, state, set_language),
            "about": lambda: desktop_native.show_about(
                APP_NAME, APP_VERSION, str(db_path), str(logfile)),
        }

        kwargs = {
            "width": geometry.width,
            "height": geometry.height,
            "min_size": (880, 560),
            "menu": to_webview_menu(
                menu_model(design_switcher=args.design_switcher), webview, actions),
            "js_api": DesktopApi(),
        }
        if geometry.x is not None and geometry.y is not None:
            kwargs["x"] = geometry.x
            kwargs["y"] = geometry.y

        kwargs["hidden"] = True
        window = webview.create_window(APP_TITLE, url, **kwargs)

        def show_when_drawn(*_args):
            try:
                window.show()
            except Exception:
                log.exception("could not show the window")
            desktop_native.activate()

        window.events.loaded += show_when_drawn

        def save_geometry(*_args):
            capture_geometry(window, geometry)
            geometry.save(app_dir() / "window.json")

        def on_closed(*_args):
            log.info("window closed; stopping the server")
            save_geometry()
            if instance is not None:
                instance.close()
            try:
                server.shutdown()
            except Exception:
                log.exception("server shutdown failed")

        def on_closing(*_args):
            if state.get("running"):
                try:
                    ok = window.create_confirmation_dialog(
                        "A job is still running",
                        "Closing stops the engine and the job where it is. Close anyway?")
                except Exception:
                    log.exception("could not ask about the running job")
                    return True
                if not ok:
                    log.info("close cancelled: a job is running")
                    return False
            return True

        window.events.closing += on_closing
        window.events.resized += save_geometry
        window.events.moved += save_geometry
        window.events.closed += on_closed

        def watch_jobs():
            """Hold an App Nap assertion while a job runs, release when idle."""
            import json as _json
            import time as _time
            import urllib.request

            holding = None
            previously_running = False
            while True:
                _time.sleep(3.0)
                running = False
                try:
                    with urllib.request.urlopen(f"{base}api/jobs", timeout=5) as r:
                        payload = _json.loads(r.read().decode("utf-8"))
                    jobs = payload.get("jobs", payload) if isinstance(payload, dict) else payload
                    running = any(j.get("status") == "running" for j in jobs)
                except Exception:
                    running = holding is not None
                if running and holding is None:
                    holding = desktop_native.begin_activity()
                    log.info("job running: holding an activity assertion")
                elif not running and holding is not None:
                    desktop_native.end_activity(holding)
                    holding = None
                    log.info("no job running: released the activity assertion")

                state["running"] = running
                if running:
                    busy = [j for j in jobs if j.get("status") == "running"]
                    if busy:
                        one = busy[0]
                        done = one.get("completed_tiles", 0)
                        total_tiles = one.get("total_tiles", 0)
                        desktop_native.set_badge(str(done) + "/" + str(total_tiles))
                elif previously_running:
                    total = sum(int(j.get("memberships", 0)) for j in jobs)
                    desktop_native.set_badge(str(total))
                    desktop_native.notify("Places Data Engine",
                                          "Finished: " + str(total) + " places")
                    log.info("job finished; badged %s places", total)
                previously_running = running

        def focus_window():
            try:
                window.show()
                window.restore()
            except Exception:
                log.exception("could not focus the window")
            desktop_native.activate()

        def ready():
            try:
                from webview import guilib
                name = getattr(guilib, "__name__", str(guilib)).rsplit(".", 1)[-1]
                print(f"desktop backend: {name}", flush=True)
                log.info("webview backend: %s", name)
            except Exception:
                log.exception("could not report the webview backend")
            if desktop_native.available():
                try:
                    desktop_native.polish(
                        APP_NAME, APP_VERSION, actions,
                        [label for _key, label in DESIGNS])
                except Exception:
                    log.exception("menu polish failed; keeping pywebview's menu")
            if instance is not None:
                instance.listen(focus_window)
            threading.Thread(target=watch_jobs, name="job-activity", daemon=True).start()

        print(f"desktop window: {url} (workspace {db_path})", flush=True)
        log.info("desktop window: %s (workspace %s)", url, db_path)
        webview.start(ready)
        return 0
    finally:
        if instance is not None:
            instance.close()
        try:
            server.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
