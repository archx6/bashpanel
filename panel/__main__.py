import asyncio
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from . import autostart, window
from .config import DATA, Config
from .web import Panel


async def serve(config):
    await Panel(config).listen()
    logging.info("Listening on %s:%s", config.settings["bind"], config.settings["port"])
    if sys.argv[1:] == ["tray"]:
        if os.name == "nt":
            await window.tray()
        else:
            await window.linux_tray(config)
    else:
        await asyncio.Event().wait()


def main():
    if os.name != "nt":
        os.umask(0o077)
    DATA.mkdir(parents=True, exist_ok=True)
    if os.name == "nt" and sys.argv[1:] == ["shortcut"]:
        autostart.shortcut(autostart.MENU, "-m panel window", window.ICON)
        return print(f"Created: {autostart.MENU}")
    handlers = [RotatingFileHandler(DATA / "panel.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")]
    if sys.stderr:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers, format="%(asctime)s %(levelname)s %(message)s")
    if os.name == "nt" and sys.argv[1:] == ["window"]:
        return window.main()
    lock = open(DATA / "panel.lock", "a")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        logging.warning("Bashpanel is already running.")
        sys.exit(1)
    try:
        asyncio.run(serve(Config()))
    except KeyboardInterrupt:
        pass
    except Exception:
        logging.exception("Bashpanel stopped")
        sys.exit(1)


if __name__ == "__main__":
    main()
