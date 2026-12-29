import asyncio
import ctypes
import http.client
import json
import logging
import subprocess
import sys
import time
from pathlib import Path

from .config import DATA, ROOT, Config

ICON = Path(__file__).with_name("static") / "bashpanel.ico"
TITLE = "Bashpanel"


def is_panel(host, port):
    c = http.client.HTTPConnection(host, port, timeout=5)
    try:
        c.request("GET", "/api/session")
        return "csrf" in json.loads(c.getresponse().read())
    except ConnectionRefusedError:
        return None
    except (OSError, ValueError, TypeError, http.client.HTTPException):
        return False
    finally:
        c.close()


def local_host(settings):
    return {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(settings["bind"], settings["bind"])


def ensure_server(settings):
    host = local_host(settings)
    port = settings["port"]
    found = is_panel(host, port)
    if found is None:
        argv = [str(Path(sys.prefix) / "Scripts" / "pythonw.exe"), "-m", "panel", "tray"]
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(argv, cwd=ROOT, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB)
        except PermissionError:
            subprocess.Popen(argv, cwd=ROOT, creationflags=flags)
        end = time.monotonic() + 20
        while not found and time.monotonic() < end:
            time.sleep(0.2)
            found = is_panel(host, port)
    if not found:
        raise RuntimeError(f"Cannot reach Bashpanel on port {port}. See {DATA / 'panel.log'}")
    return f"http://{f'[{host}]' if ':' in host else host}:{port}/"


async def linux_tray(config):
    """Optional indicator for desktops with GTK and Ayatana AppIndicator."""
    import webbrowser
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import Gtk, AyatanaAppIndicator3 as Indicator
        if not Gtk.init_check()[0]:
            raise RuntimeError("No desktop session")
    except (ImportError, ValueError, RuntimeError) as exc:
        logging.warning("Tray unavailable (%s). Serving in browser mode.", exc)
        return await asyncio.Event().wait()

    def show(*_):
        host = local_host(config.settings)
        if ":" in host:
            host = f"[{host}]"
        webbrowser.open(f"http://{host}:{config.settings['port']}/")

    tray = Indicator.Indicator.new("bashpanel", str(ICON.with_name("icon.png")),
                                   Indicator.IndicatorCategory.APPLICATION_STATUS)
    menu = Gtk.Menu()
    quit_event = asyncio.Event()
    for label, callback in [("Open Bashpanel", show), ("Quit server", lambda *_: quit_event.set())]:
        item = Gtk.MenuItem(label=label)
        item.connect("activate", callback)
        menu.append(item)
    menu.show_all()
    tray.set_menu(menu)
    tray.set_status(Indicator.IndicatorStatus.ACTIVE)
    while not quit_event.is_set():
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        await asyncio.sleep(.1)


async def tray():
    """Keep the Windows notification icon on the server's main thread."""
    import clr
    clr.AddReference("System.Drawing")
    clr.AddReference("System.Windows.Forms")
    from System.Drawing import Icon
    from System.Windows.Forms import Application, ContextMenuStrip, NotifyIcon

    def show(*_):
        subprocess.Popen([sys.executable, "-m", "panel", "window"], cwd=ROOT)

    icon = NotifyIcon()
    icon.Icon = Icon(str(ICON))
    icon.Text = TITLE
    menu = ContextMenuStrip()
    menu.Items.Add("Open Bashpanel").Click += show
    menu.Items.Add("Quit server").Click += lambda *_: setattr(icon, "Visible", False)
    icon.ContextMenuStrip = menu
    icon.DoubleClick += show
    icon.Visible = True
    try:
        while icon.Visible:
            Application.DoEvents()
            await asyncio.sleep(0.1)
    finally:
        icon.Dispose()
        menu.Dispose()


def main():
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    mutex = None
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Bashpanel.Desktop")
        url = ensure_server(Config().settings)
        ctypes.set_last_error(0)
        mutex = kernel.CreateMutexW(None, False, "BashpanelDesktop")
        error = ctypes.get_last_error()
        if not mutex:
            raise ctypes.WinError(error)
        if error == 183:  # ERROR_ALREADY_EXISTS
            if handle := user32.FindWindowW(None, TITLE):
                user32.ShowWindow(handle, 9)
                user32.SetForegroundWindow(handle)
            return
        import webview
        webview.create_window(TITLE, url, width=1100, height=800, min_size=(480, 400))
        webview.start(private_mode=False, storage_path=str(DATA / "webview"), icon=str(ICON))
    except Exception as exc:
        logging.exception("Window closed")
        user32.MessageBoxW(None, str(exc), TITLE, 0x10)
        sys.exit(1)
    finally:
        if mutex:
            kernel.CloseHandle(mutex)
