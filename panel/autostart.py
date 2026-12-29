import os
import subprocess
import sys
from pathlib import Path

from .config import ROOT

if os.name == "nt":
    LINK = Path(os.environ["APPDATA"]) / r"Microsoft\Windows\Start Menu\Programs\Startup\Bashpanel Desktop.lnk"
    MENU = LINK.parents[1] / LINK.name
else:
    LINK = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart/bashpanel.desktop"


def enabled():
    return LINK.exists()


def shortcut(link, args, icon=""):
    script = ("$l=(New-Object -ComObject WScript.Shell).CreateShortcut($env:BP_LINK);"
              "$l.TargetPath=$env:BP_EXE;$l.Arguments=$env:BP_ARGS;$l.WorkingDirectory=$env:BP_ROOT;"
              "if($env:BP_ICON){$l.IconLocation=$env:BP_ICON};$l.Save()")
    env = {**os.environ, "BP_LINK": str(link), "BP_ROOT": str(ROOT), "BP_ARGS": args, "BP_ICON": str(icon),
           "BP_EXE": str(Path(sys.prefix) / "Scripts" / "pythonw.exe")}
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], env=env, check=True,
                   stdin=subprocess.DEVNULL, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)


def enable():
    if os.name == "nt":
        shortcut(LINK, "-m panel tray", ROOT / "panel/static/bashpanel.ico")
    else:
        LINK.parent.mkdir(parents=True, exist_ok=True)
        LINK.write_text(f'[Desktop Entry]\nType=Application\nName=Bashpanel\nPath={ROOT}\n'
                        f'Exec="{sys.executable}" -m panel tray\nIcon={ROOT}/panel/static/icon.png\n', encoding="utf-8")


def disable():
    LINK.unlink(missing_ok=True)
