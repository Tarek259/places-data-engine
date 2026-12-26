"""macOS-only polish for the desktop window: app menu, shortcuts, About.

pywebview 6.2.1 builds a usable menu (About, Quit with Cmd+Q, Services, an Edit
menu with cut/copy/paste/select-all, and a View menu with Enter Full Screen)
but its ``MenuAction`` has no shortcut support, so Preferences (Cmd+,) and the
per-design shortcuts cannot come from the documented API. This module patches
the live NSMenu after the window exists, inside the GUI thread.

Every step is guarded on its own: if an AppKit call fails, the app keeps the
menu pywebview built and the failure lands in the log. Nothing here runs on
Linux or Windows, and none of it has been executed on macOS from this build
environment.
"""

from __future__ import annotations

import logging
import sys

log = logging.getLogger("places_data_engine.desktop")

# Kept alive for the process lifetime: an NSMenuItem target that gets garbage
# collected would leave dead menu items behind.
_target_ref = None


def available() -> bool:
    return sys.platform == "darwin"


def _nsapp():
    import AppKit

    return AppKit.NSApplication.sharedApplication()


def _menu_item_titles(menu) -> list[str]:
    out = []
    for i in range(menu.numberOfItems()):
        out.append(str(menu.itemAtIndex_(i).title()))
    return out


def _find_menu(main_menu, titles: tuple[str, ...]):
    for i in range(main_menu.numberOfItems()):
        sub = main_menu.itemAtIndex_(i).submenu()
        if sub is not None and str(sub.title()) in titles:
            return sub
    return None


def polish(app_name: str, version: str, actions: dict, design_titles: list[str],
           view_titles: tuple[str, ...] = ("View", "عرض", "العرض")) -> list[str]:
    """Patch the running app's menu. Returns the list of steps that worked."""
    done: list[str] = []
    if not available():
        return done

    try:
        import AppKit
        import objc
    except Exception:
        log.exception("pyobjc is not importable; leaving pywebview's menu alone")
        return done

    global _target_ref

    class _Target(AppKit.NSObject):
        def initWithActions_(self, acts):  # noqa: N802 (Objective-C selector)
            self = objc.super(_Target, self).init()
            if self is None:
                return None
            self._acts = acts
            return self

        def showAboutPanel_(self, sender):  # noqa: N802
            try:
                self._acts["about"]()
            except Exception:
                log.exception("About action failed")

        def showPreferences_(self, sender):  # noqa: N802
            try:
                self._acts["preferences"]()
            except Exception:
                log.exception("Preferences action failed")

        def revealData_(self, sender):  # noqa: N802
            try:
                self._acts["reveal"]()
            except Exception:
                log.exception("Reveal action failed")

        def toggleLanguage_(self, sender):  # noqa: N802
            try:
                self._acts["language"]()
            except Exception:
                log.exception("Language action failed")

        def reloadPage_(self, sender):  # noqa: N802
            try:
                self._acts["reload"]()
            except Exception:
                log.exception("Reload action failed")

        def openDesign_(self, sender):  # noqa: N802
            try:
                self._acts["design"](int(sender.tag()))
            except Exception:
                log.exception("Design action failed")

    try:
        _target_ref = _Target.alloc().initWithActions_(actions)
    except Exception:
        log.exception("could not create the menu target; leaving the menu alone")
        return done

    # 1. Process name: the menu bar, Force Quit and About must not say Python.
    try:
        AppKit.NSProcessInfo.processInfo().setProcessName_(app_name)
        done.append("process-name")
    except Exception:
        log.exception("could not set the process name")

    main_menu = _nsapp().mainMenu()
    if main_menu is None:
        log.warning("no main menu yet; skipping the menu patch")
        return done

    # 2. About: our own panel, so it shows the app name and version even when
    #    the process runs from a script rather than from the bundle.
    app_menu = None
    try:
        if main_menu.numberOfItems() > 0:
            app_menu = main_menu.itemAtIndex_(0).submenu()
        if app_menu is not None:
            for i in range(app_menu.numberOfItems()):
                item = app_menu.itemAtIndex_(i)
                if str(item.action()) == "orderFrontStandardAboutPanel:":
                    item.setTarget_(_target_ref)
                    item.setAction_("showAboutPanel:")
                    done.append("about")
                    break
    except Exception:
        log.exception("could not replace the About item")

    # 3. Preferences (Cmd+,) right after About, then Reveal Data Folder.
    try:
        if app_menu is not None:
            prefs = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                f"Preferences… · التفضيلات", "showPreferences:", ","
            )
            prefs.setTarget_(_target_ref)
            app_menu.insertItem_atIndex_(prefs, 1)
            done.append("settings")
    except Exception:
        log.exception("could not add Preferences / Reveal to the app menu")

    # 4. View menu: language toggle and reload next to pywebview's fullscreen.
    try:
        view_menu = _find_menu(main_menu, view_titles)
        if view_menu is None:
            view_menu = AppKit.NSMenu.alloc().init()
            view_menu.setTitle_("View")
            holder = AppKit.NSMenuItem.alloc().init()
            holder.setSubmenu_(view_menu)
            main_menu.addItem_(holder)
        view_menu.addItem_(AppKit.NSMenuItem.separatorItem())
        lang_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Switch Language · تبديل اللغة", "toggleLanguage:", "l"
        )
        lang_item.setTarget_(_target_ref)
        view_menu.addItem_(lang_item)
        reload_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Reload · إعادة التحميل", "reloadPage:", "r"
        )
        reload_item.setTarget_(_target_ref)
        view_menu.addItem_(reload_item)
        done.append("view")
    except Exception:
        log.exception("could not extend the View menu")

    # 5. Design menu: Cmd+1..4 on the four directions.
    try:
        design_menu = _find_menu(main_menu, ("Design", "التصميم"))
        if design_menu is not None:
            for index in range(design_menu.numberOfItems()):
                item = design_menu.itemAtIndex_(index)
                if index < len(design_titles):
                    item.setKeyEquivalent_(str(index + 1))
                    item.setKeyEquivalentModifierMask_(AppKit.NSCommandKeyMask)
                    item.setTarget_(_target_ref)
                    item.setAction_("openDesign:")
                    item.setTag_(index)
            done.append("design-shortcuts")
    except Exception:
        log.exception("could not add the design shortcuts")

    log.info("menu polish steps: %s", ", ".join(done) or "none")
    return done


def activate() -> None:
    """Bring the app forward when a second launch asks for the window."""
    if not available():
        return
    try:
        import AppKit

        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception:
        log.exception("could not activate the app")


def show_about(app_name: str, version: str, db_path: str, log_path: str) -> None:
    """Our own About panel, so it never says Python."""
    text = f"Workspace: {db_path}\nLog: {log_path}\n\nLocal-first places data engine.\n"
    if not available():
        log.info("about %s %s: %s", app_name, version, text.replace("\n", " "))
        return
    try:
        import AppKit

        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(f"{app_name} {version}")
        alert.setInformativeText_(text)
        alert.setAlertStyle_(AppKit.NSInformationalAlertStyle)
        alert.addButtonWithTitle_("OK")
        alert.runModal()
    except Exception:
        log.exception("could not show the About panel")


def begin_activity(reason: str = "job running"):
    """Hold an App Nap assertion so a job is not throttled when hidden."""
    if not available():
        return None
    try:
        import AppKit
        options = (AppKit.NSActivityUserInitiatedAllowingIdleSystemSleep
                   | AppKit.NSActivitySuddenTerminationDisabled)
        return AppKit.NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            options, reason)
    except Exception:
        log.exception("could not take an activity assertion")
        return None


def end_activity(token) -> None:
    if not available() or token is None:
        return
    try:
        import AppKit
        AppKit.NSProcessInfo.processInfo().endActivity_(token)
    except Exception:
        log.exception("could not release the activity assertion")


def set_badge(text: str) -> None:
    """Dock badge: a job count when done, n/m while a job runs."""
    if not available():
        return
    try:
        import AppKit
        AppKit.NSApplication.sharedApplication().dockTile().setBadgeLabel_(text or None)
    except Exception:
        log.exception("could not set the Dock badge")


def notify(title: str, message: str) -> None:
    """A notification, but only when the app is not the frontmost one."""
    if not available():
        return
    try:
        import AppKit
        app = AppKit.NSApplication.sharedApplication()
        if app.isActive():
            log.info("app is frontmost; not posting a notification")
            return
        center = AppKit.NSUserNotificationCenter.defaultUserNotificationCenter()
        notification = AppKit.NSUserNotification.alloc().init()
        notification.setTitle_(title)
        notification.setInformativeText_(message)
        center.deliverNotification_(notification)
    except Exception:
        log.exception("could not post a notification")
