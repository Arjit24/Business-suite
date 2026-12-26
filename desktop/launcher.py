"""Start Orvel as a desktop app.

    python desktop/launcher.py              open the app in its own window
    python desktop/launcher.py --browser    open it in the default browser instead
    python desktop/launcher.py --no-window  only run the local server and print its address
    python desktop/launcher.py --check      start, load the first page in a window, quit
    (add --port N to use a fixed port)

What it does, in order:
  1. on the very first start, asks where to keep the data (desktop/location.py)
  2. makes sure only one copy runs per data folder (desktop/single_instance.py)
  3. brings the database up to date, saving a backup first whenever an update
     has changes to apply, and putting the database back if they fail; a
     database already updated by a newer version is refused, and when several
     computers share one (team mode) only one of them updates it
     (core.schema_guard)
  4. serves the app on 127.0.0.1 only, on a free port, with waitress
  5. saves a backup once a day while it runs (core.backup.auto_backup; once
     per business in team mode), runs the daily jobs (core.daily), and
     sends an encrypted copy off the computer if that's set up (core.cloud_backup),
     keeps signed-in people's Orvel accounts checked (core.orvel_account),
     and looks once a day for a newer version (core.updates)
  6. shows the app in a native window; closing the window quits the app

This is also the entry point PyInstaller packages (desktop/business_suite.spec).
"""

import argparse
import atexit
import contextlib
import html
import logging
import os
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FROZEN = getattr(sys, "frozen", False)
if not FROZEN and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop import location, single_instance  # noqa: E402
from suite import APP_NAME, __version__  # noqa: E402

log = logging.getLogger("desktop")
BACKUP_CHECK_SECONDS = 60 * 60
# Team mode: more often, so emails waiting for an Owner's computer go soon.
TEAM_CHECK_SECONDS = 5 * 60
UPDATE_NEEDED = f"Update {APP_NAME} to keep working"


def page(title, body) -> str:
    return (
        '<body style="font-family:system-ui,sans-serif;padding:2rem;max-width:640px;margin:auto">'
        f"<h2>{html.escape(title)}</h2>{body}</body>"
    )


# --- first start: where the data goes ---------------------------------------


class ChooserApi:
    """Called from the first-start window's buttons (pywebview js_api)."""

    def __init__(self):
        self.window = None
        self.chosen = None

    def use_default(self):
        return self._use(None)

    def pick_folder(self):
        import webview

        picked = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        if not picked:
            return {"ok": False, "message": ""}
        return self._use(Path(picked[0]))

    def _use(self, folder):
        try:
            self.chosen = location.choose(folder)
        except ValueError as error:
            return {"ok": False, "message": str(error)}
        self.window.destroy()
        return {"ok": True}


def chooser_page() -> str:
    default = html.escape(str(location.default_dir()))
    return page(
        f"Welcome to {APP_NAME}",
        f"<p>Where should {html.escape(APP_NAME)} keep your data (the database, pictures and "
        "backups)?</p>"
        f"<p><button onclick='go(\"use_default\")'>Use the standard folder</button><br>"
        f"<small><code>{default}</code></small></p>"
        "<p><button onclick='go(\"pick_folder\")'>Choose another folder…</button><br>"
        "<small>For example an external drive. Not a Dropbox, Google Drive, OneDrive or "
        "iCloud folder.</small></p>"
        "<p id='problem' style='color:#b00020'></p>"
        "<script>function go(name){window.pywebview.api[name]().then(function(r){"
        "document.getElementById('problem').textContent=r&&!r.ok?r.message:'';});}</script>",
    )


def ask_where_to_keep_data() -> bool:
    """First-start window. False if it was closed without a choice."""
    import webview

    api = ChooserApi()
    api.window = webview.create_window(
        APP_NAME, html=chooser_page(), js_api=api, width=640, height=440
    )
    webview.start()
    return api.chosen is not None


# --- start-up ---------------------------------------------------------------


def configure(data_dir: Path) -> None:
    os.environ["DJANGO_SETTINGS_MODULE"] = "suite.settings.desktop"
    handler = logging.FileHandler(data_dir / "app.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    if sys.stdout is None or sys.stderr is None:  # a windowed app has no console
        stream = open(data_dir / "app.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream


def prepare_database(on_wait=None) -> None:
    """Bring the database up to date for this version (core.schema_guard).

    A database from a newer version is refused (schema_guard.DatabaseTooNew).
    Pending migrations run once, even when other computers share the database
    (team mode), with a backup first; `on_wait(message)` is called while
    another install is doing it."""
    import django

    django.setup()
    from core import schema_guard, team

    if team.is_on():
        # Nobody is signed in yet, and only the gate login is here: the
        # version check and any update happen at sign-in (core.team_auth).
        return
    if schema_guard.prepare(apply_migrations, on_wait=on_wait):
        log.info("Database updated")


def apply_migrations() -> None:
    """Save a copy, migrate; on SQLite put the file back if migrating fails."""
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection, connections

    from core import backup

    snapshot = backup.snapshot_before_update()
    if snapshot:
        log.info("Saved %s before updating the database", snapshot.name)
    try:
        call_command("migrate", interactive=False, verbosity=0)
    except Exception:
        if snapshot and connection.vendor == "sqlite":
            log.exception("Update failed; putting the database back from %s", snapshot.name)
            import zipfile

            connections.close_all()
            db_path = Path(settings.DATABASES["default"]["NAME"])
            for suffix in ("-wal", "-shm"):
                Path(str(db_path) + suffix).unlink(missing_ok=True)
            with (
                zipfile.ZipFile(snapshot) as archive,
                archive.open(backup.SQLITE) as source,
                open(db_path, "wb") as dest,
            ):
                shutil.copyfileobj(source, dest)
        elif snapshot:
            log.exception("Update failed; a copy from before it is in %s", snapshot.name)
        raise


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def check_port(port: int) -> None:
    """Refuse a fixed port that something else is using, rather than talk to it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise RuntimeError(f"Port {port} is already in use. Choose another one.") from None


def start_server(port, token):
    """Serve the app to this computer only, in a background thread."""
    from waitress import serve

    from suite.wsgi import application

    app = single_instance.FocusEndpoint(application, token)
    threading.Thread(
        target=serve,
        kwargs={"app": app, "host": "127.0.0.1", "port": port, "threads": 8, "_quiet": True},
        daemon=True,
        name="suite-server",
    ).start()
    return app


def wait_until_ready(url, timeout=30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2).close()  # noqa: S310 (local server)
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("The app didn't start in time.")


def keep_daily_backups() -> None:
    """While the app runs: an automatic backup once a day."""
    from django.db import close_old_connections

    from core import backup

    def loop():
        while True:
            try:
                from core import cloud_backup, daily, mailer, team
                from core.roles import Role
                from core.team_auth import background

                # In team mode: only while an Owner (backups) or a Manager
                # (daily jobs) is signed in here, as them (core.team_auth).
                with background(Role.OWNER) as can:
                    made = backup.auto_backup() if can else None
                    if made:
                        log.info("Saved automatic backup %s", made.name)
                    sent = cloud_backup.auto_send() if can else None
                    if sent:
                        log.info("Sent encrypted backup %s", sent)
                    # Emails other people's computers left for an Owner's
                    # (only Owners' logins read the mail password).
                    for line in mailer.send_waiting() if can else ():
                        log.info("Email: %s", line)
                with background(Role.MANAGER) as can:
                    if can:
                        daily.run()  # recurring invoices, reminders: once a day
            except Exception:
                log.exception("Automatic backup failed")
            finally:
                close_old_connections()
            time.sleep(TEAM_CHECK_SECONDS if team.is_on() else BACKUP_CHECK_SECONDS)

    threading.Thread(target=loop, daemon=True, name="suite-backups").start()


ACCOUNT_CHECK_SECONDS = 5 * 60


def keep_accounts_in_step() -> None:
    """While the app runs: refresh the Orvel account token of everyone signed
    in here every 4 hours (core.orvel_account), never inside a request. A
    sign-in wakes it straight away."""
    from django.db import close_old_connections

    from core import orvel_account

    def loop():
        while True:
            try:
                for line in orvel_account.refresh_due():
                    log.info("Orvel account: %s", line)
            except Exception:
                log.exception("Orvel account check failed")
            finally:
                close_old_connections()
            orvel_account.wait_for_work(ACCOUNT_CHECK_SECONDS)

    threading.Thread(target=loop, daemon=True, name="suite-accounts").start()


UPDATE_CHECK_SECONDS = 60 * 60


def keep_updates_checked() -> None:
    """While the app runs: ask once a day whether a newer version exists
    (core.updates.check decides when), never inside a request."""
    from core import updates

    def loop():
        while True:
            try:
                updates.check()
            except Exception:
                log.exception("Update check failed")
            time.sleep(UPDATE_CHECK_SECONDS)

    threading.Thread(target=loop, daemon=True, name="suite-updates").start()


# --- the window -------------------------------------------------------------


def native_window_available() -> bool:
    """False on a Windows PC without the Edge WebView2 runtime (then the app
    opens in the browser instead). Any doubt counts as available."""
    if not sys.platform.startswith("win"):
        return True
    try:
        import winreg
    except ImportError:
        return True
    client = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    places = (
        (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + client),
        (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + client),
        (winreg.HKEY_CURRENT_USER, "SOFTWARE\\" + client),
    )
    for hive, key in places:
        try:
            with winreg.OpenKey(hive, key) as handle:
                version, _ = winreg.QueryValueEx(handle, "pv")
            if version and version != "0.0.0.0":  # noqa: S104 (a version number)
                return True
        except OSError:
            continue
    return False


def bring_to_front(window) -> None:
    for action in ("restore", "show"):
        with contextlib.suppress(Exception):
            getattr(window, action)()
    if sys.platform == "darwin":
        try:
            from AppKit import NSApplication
            from PyObjCTools import AppHelper

            AppHelper.callAfter(
                lambda: NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            )
        except Exception:  # noqa: S110
            pass
    else:
        try:
            window.on_top = True
            window.on_top = False
        except Exception:  # noqa: S110
            pass


def show_message(title, body, width=640, height=420) -> None:
    import webview

    webview.create_window(APP_NAME, html=page(title, body), width=width, height=height)
    webview.start()


def boot(args, data_dir, on_wait=None) -> tuple[str, object]:
    """Migrate, start the server and wait for it: returns (url, focus listener)."""
    prepare_database(on_wait)
    port = args.port or free_port()
    check_port(port)
    token = single_instance.new_token()
    focus = start_server(port, token)
    url = f"http://127.0.0.1:{port}/"
    wait_until_ready(url + "healthz")
    single_instance.write_info(data_dir, port, token)
    atexit.register(single_instance.remove_info, data_dir)
    keep_daily_backups()
    keep_accounts_in_step()
    keep_updates_checked()
    return url, focus


def failure_body(details) -> str:
    return (
        "<p>Your data hasn't been changed. Close this window and try again. If it keeps "
        "happening, send the details below when you ask for help.</p>"
        f"<pre style='white-space:pre-wrap'>{html.escape(details)}</pre>"
    )


def mark_svg() -> str:
    """The animated mark (static/suite/mark-live.svg), or "" if it isn't there."""
    bundle = Path(getattr(sys, "_MEIPASS", ROOT))
    for folder in (bundle, ROOT):
        path = folder / "static" / "suite" / "mark-live.svg"
        if path.exists():
            return path.read_text(encoding="utf-8")
    return ""


def too_new_body() -> str:
    return (
        f"<p>Someone on your team has installed a newer version of {html.escape(APP_NAME)} "
        "and it has updated your shared database. This version can't use it safely, so it "
        "hasn't opened it.</p>"
        f"<p>Install the latest {html.escape(APP_NAME)} on this computer, then open it again. "
        "Nothing has been changed.</p>"
    )


def splash_page(message="") -> str:
    """Shown while the database is checked and the server starts."""
    message = message or f"Starting {APP_NAME}…"
    return (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        "html,body{height:100%;margin:0}"
        "body{display:grid;place-items:center;background:#12141C;color:#A4A9BC;"
        "font:15px system-ui,-apple-system,'Segoe UI',sans-serif}"
        ".box{display:grid;justify-items:center;gap:18px}"
        ".box svg{width:96px;height:96px}"
        "</style></head><body><div class='box'>"
        f"{mark_svg()}<div>{html.escape(message)}</div>"
        "</div></body></html>"
    )


def run_in_window(args, data_dir) -> int:
    """Open the window at once with the start-up screen, start the app behind it,
    then show the app (or what went wrong) in the same window."""
    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True  # backups, CSV and PDF downloads
    window = webview.create_window(
        APP_NAME, html=splash_page(), width=1280, height=820, min_size=(900, 600)
    )

    shown = []

    def waiting(message):
        if not shown:  # once: reloading would restart the animation
            shown.append(message)
            window.load_html(splash_page(f"{message}…"))

    def work():
        from core.schema_guard import DatabaseTooNew

        try:
            url, focus = boot(args, data_dir, on_wait=waiting)
        except DatabaseTooNew as error:
            log.error("%s Unknown migrations: %s", error, error.unknown)
            window.load_html(page(UPDATE_NEEDED, too_new_body()))
            return
        except Exception:
            details = traceback.format_exc()
            log.error("Could not start:\n%s", details)
            window.load_html(page(f"{APP_NAME} could not start", failure_body(details)))
            return
        focus.handler = lambda: bring_to_front(window)
        window.load_url(url)

    webview.start(work)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=f"Start {APP_NAME}.")
    parser.add_argument("--browser", action="store_true", help="open in the default browser")
    parser.add_argument("--no-window", action="store_true", help="only run the local server")
    parser.add_argument("--check", action="store_true", help="load the first page, then quit")
    parser.add_argument("--port", type=int, default=0, help="use this port instead of a free one")
    args = parser.parse_args(argv)
    headless = args.browser or args.no_window or args.check

    if location.needs_choice() and not headless and not ask_where_to_keep_data():
        return 0  # closed without choosing
    data_dir = location.apply()
    data_dir.mkdir(parents=True, exist_ok=True)
    configure(data_dir)
    log.info("%s %s starting with data in %s", APP_NAME, __version__, data_dir)

    lock = single_instance.InstanceLock(data_dir)
    if not lock.acquire():
        if single_instance.ask_running_copy_to_focus(data_dir):
            print(f"{APP_NAME} is already open; brought it to the front.", flush=True)
            return 0
        if headless:
            print(f"{APP_NAME} is already open for this data folder but didn't answer.")
            return 1
        show_message(
            f"{APP_NAME} is already open",
            "<p>Another copy is running for the same data but didn't respond. Quit it (or "
            "restart the computer), then open the app again.</p>",
            height=320,
        )
        return 1

    if not headless and native_window_available():
        return run_in_window(args, data_dir)
    from core.schema_guard import DatabaseTooNew

    shown = []

    def waiting(message):
        if not shown:
            shown.append(message)
            print(f"{message}; waiting for it to finish…", flush=True)

    try:
        url, focus = boot(args, data_dir, on_wait=waiting)
    except DatabaseTooNew as error:
        log.error("%s Unknown migrations: %s", error, error.unknown)
        if headless:
            print(str(error), file=sys.stderr)
            return 1
        show_message(UPDATE_NEEDED, too_new_body(), height=360)
        return 1
    except Exception:
        details = traceback.format_exc()
        log.error("Could not start:\n%s", details)
        if headless:
            print(details, file=sys.stderr)
            return 1
        show_message(f"{APP_NAME} could not start", failure_body(details), width=760, height=560)
        return 1

    if not headless:
        args.browser = True  # no native window on this system

    if args.browser or args.no_window:
        print(f"{APP_NAME} {__version__} is running at {url}  (Ctrl-C to quit)", flush=True)
        if args.browser:
            webbrowser.open(url)
            focus.handler = lambda: webbrowser.open(url)
        else:
            focus.handler = lambda: print("Another copy asked this one to come forward.")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0

    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True  # backups, CSV and PDF downloads
    window = webview.create_window(APP_NAME, url, width=1280, height=820, min_size=(900, 600))
    focus.handler = lambda: bring_to_front(window)
    result = {}
    if args.check:

        def report():
            result["title"] = window.evaluate_js("document.title")
            window.destroy()

        window.events.loaded += report
    webview.start()
    if args.check:
        print(f"window loaded: {result.get('title')}")
        return 0 if result.get("title") else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
