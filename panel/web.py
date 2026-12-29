import asyncio
import ipaddress
import logging
import os
import secrets
import socket
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import autostart
from .auth import Auth
from .config import EXTENSIONS, clean_settings, suggest
from .manager import Manager, Problem

STATIC = Path(__file__).with_name("static")
FILES = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css", "/bashpanel.ico": "bashpanel.ico"}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self' data:; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
}
log = logging.getLogger("bashpanel")


def access(peer, host, settings):
    try:
        ip = ipaddress.ip_address((peer or "").split("%")[0])
        name = (urlsplit("//" + host).hostname or "").lower()
    except ValueError:
        return None
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_loopback and name in ("localhost", "127.0.0.1", "::1", str(ip)):
        return "local"
    if str(ip) == name == settings["bind"]:
        return "local"
    if not ip.is_loopback and not any(ip in ipaddress.ip_network(n) for n in settings["networks"]):
        return None
    pc = socket.gethostname().lower()
    try:
        ipaddress.ip_address(name)
        known = True
    except ValueError:
        known = name in {pc, f"{pc}.local", f"{pc}.fritz.box", *(h.lower() for h in settings["hosts"])}
    return "lan" if known else None


class Panel:
    def __init__(self, config):
        self.config, self.manager = config, Manager(config)
        self.csrf = secrets.token_urlsafe()
        self.auth = Auth(config.data)
        self.auth_lock = asyncio.Lock()
        self.cookie = f"bashpanel-{config.settings['port']}"
        self.runner = self.site = None
        self.app = web.Application(middlewares=[self.guard], client_max_size=256 * 1024)
        r = self.app.router
        for path in FILES:
            r.add_get(path, self.static)
        r.add_get("/api/session", self.get_session)
        r.add_post("/api/login", self.login)
        r.add_post("/api/logout", self.logout)
        r.add_post("/api/password", self.password)
        r.add_get("/api/status", self.status)
        r.add_post("/api/entries/{id}/{action:start|stop|restart}", self.act)
        r.add_get("/api/entries/{id}/runs", self.runs)
        r.add_get("/api/entries/{id}/log", self.log)
        r.add_get("/api/edit/config", self.get_config)
        r.add_put("/api/edit/settings", self.put_settings)
        r.add_post("/api/edit/entries", self.add_entry)
        r.add_put("/api/edit/entries/{id}", self.put_entry)
        r.add_delete("/api/edit/entries/{id}", self.delete_entry)
        r.add_post("/api/edit/entries/{id}/move", self.move_entry)
        r.add_get("/api/edit/browse", self.browse)
        r.add_get("/api/edit/suggest", self.suggest)
        r.add_get("/api/edit/discover", self.discover)

    @web.middleware
    async def guard(self, request, handler):
        try:
            response = await self.checked(request, handler)
        except web.HTTPException as exc:
            response = web.json_response({"error": exc.reason}, status=exc.status)
        except Problem as exc:
            response = web.json_response({"error": str(exc), "conflicts": exc.conflicts}, status=409)
        except (ValueError, KeyError, TypeError, StopIteration) as exc:
            log.info("Rejected %s: %r", request.path, exc)
            response = web.json_response({"error": str(exc) or "Invalid request"}, status=400)
        except Exception:
            log.exception("Error in %s", request.path)
            response = web.json_response({"error": "Server error. Check data/panel.log"}, status=500)
        response.headers.update(HEADERS)
        return response

    async def checked(self, request, handler):
        where = access(request.remote, request.host, self.config.settings)
        if not where:
            raise web.HTTPForbidden(reason="Network access denied")
        request["local"] = where == "local"
        request["edit"] = request["local"] or (self.auth.configured and self.config.settings["remote_edit"])
        session = self.auth.session(request.cookies.get(self.cookie))
        request["csrf"] = session["csrf"] if session else None
        if not self.auth.configured:
            request["csrf"] = self.csrf
        path = request.path
        if path.startswith("/api/"):
            if request["csrf"] is None and path not in ("/api/session", "/api/login"):
                raise web.HTTPUnauthorized(reason="Sign in to continue")
            if request.method != "GET":
                origin = request.headers.get("Origin")
                if origin and urlsplit(origin).netloc != request.host:
                    raise web.HTTPForbidden(reason="Origin mismatch")
                if request.content_type != "application/json":
                    raise web.HTTPUnsupportedMediaType(reason="Expected JSON")
                if path != "/api/login" and request.headers.get("X-CSRF-Token") != request["csrf"]:
                    raise web.HTTPForbidden(reason="Reload the page and try again")
            if path.startswith("/api/edit/") and not request["edit"]:
                raise web.HTTPForbidden(reason="Editing is restricted to this PC")
        return await handler(request)

    async def static(self, request):
        return web.FileResponse(STATIC / FILES[request.path])

    async def get_session(self, request):
        return web.json_response({"edit": request["edit"], "local": request["local"], "extensions": EXTENSIONS,
                                  "protected": self.auth.configured, "csrf": request["csrf"]})

    async def verify(self, request, password):
        if self.auth.wait(request.remote):
            raise web.HTTPTooManyRequests(reason="Too many attempts. Try again later.")
        if not await asyncio.to_thread(self.auth.verify, password):
            self.auth.failed(request.remote)
            raise web.HTTPUnauthorized(reason="Incorrect password")

    async def login(self, request):
        data = await request.json()
        async with self.auth_lock:
            await self.verify(request, data["password"])
            hours = self.config.settings["session_hours"]
            token = self.auth.open(request.remote, hours)
            response = web.json_response({"ok": True})
            response.set_cookie(self.cookie, token, httponly=True, samesite="Strict", max_age=hours * 3600)
            return response

    async def logout(self, request):
        self.auth.close(request.cookies.get(self.cookie))
        response = web.json_response({"ok": True})
        response.del_cookie(self.cookie)
        return response

    async def password(self, request):
        if not request["local"]:
            raise web.HTTPForbidden(reason="Change the password on the host PC.")
        data = await request.json()
        async with self.auth_lock:
            if self.auth.configured:
                await self.verify(request, data["old"])
            if data["new"] == "" and self.config.settings["remote_edit"]:
                raise ValueError("Turn off remote editing first.")
            await asyncio.to_thread(self.auth.set_password, data["new"])
            self.csrf = secrets.token_urlsafe()
        return web.json_response({"ok": True})

    async def status(self, request):
        return web.json_response(await asyncio.to_thread(self.build_status))

    def build_status(self):
        states, out = self.manager.states(), []
        for e in self.config.entries:
            s = states.get(e["id"])
            if not s:
                continue
            out.append({k: e[k] for k in ("id", "name", "kind", "group", "ports", "path")} | {
                "state": self.manager.busy.get(e["id"], s["state"]), "busy": e["id"] in self.manager.busy,
                **{k: s[k] for k in ("since", "external", "exit_code", "ended", "pid", "holder", "run")},
                "choices": self.manager.choices(e), "needs_choice": bool(e["choice_glob"]),
                "external_log": bool(e["log_file"])})
        return {"entries": out, "host": socket.gethostname()}

    async def act(self, request):
        data, action, entry_id = await request.json(), request.match_info["action"], request.match_info["id"]
        log.info("%s %s from %s", action, entry_id, request.remote)
        if action == "stop":
            await asyncio.to_thread(self.manager.stop, entry_id)
            return web.json_response({"ok": True})
        run = await asyncio.to_thread(self.manager.start, entry_id, data.get("choice"),
                                      data.get("switch") is True, action == "restart")
        return web.json_response({"ok": True, "run": run})

    async def runs(self, request):
        entry = self.manager.entry(request.match_info["id"])
        return web.json_response(await asyncio.to_thread(self.manager.run_list, entry))

    async def log(self, request):
        entry = self.manager.entry(request.match_info["id"])
        text, cursor = await asyncio.to_thread(self.manager.log, entry, request.query["run"],
                                               request.query.get("cursor", ""))
        return web.json_response({"text": text, "cursor": cursor})

    async def get_config(self, request):
        return web.json_response({"settings": self.config.settings, "entries": self.config.entries,
                                  "autostart": autostart.enabled()})

    async def put_settings(self, request):
        if not request["local"]:
            raise web.HTTPForbidden(reason="Change settings on the host PC.")
        data = await request.json()
        wanted = data.pop("autostart", None)
        settings = clean_settings(data, self.config.settings)
        if settings["remote_edit"] and not self.auth.configured:
            raise ValueError("Set a password before enabling remote editing.")
        old = self.config.settings
        if (settings["bind"], settings["port"]) != (old["bind"], old["port"]):
            await self.rebind(settings)
        self.config.save_settings(settings)
        if wanted is not None and wanted != autostart.enabled():
            await asyncio.to_thread(autostart.enable if wanted else autostart.disable)
        return web.json_response({"ok": True, "port": settings["port"]})

    async def add_entry(self, request):
        return web.json_response({"id": self.config.put(await request.json())})

    async def idle_entry(self, request):
        entry = self.manager.entry(request.match_info["id"])
        states = await asyncio.to_thread(self.manager.states, True)
        if self.manager.is_active(states[entry["id"]]) or entry["id"] in self.manager.busy:
            raise Problem("Stop this entry first.")
        return entry

    async def put_entry(self, request):
        entry = await self.idle_entry(request)
        self.config.put(await request.json(), entry["id"])
        self.manager.cache = (0, None)
        return web.json_response({"id": entry["id"]})

    async def delete_entry(self, request):
        self.config.delete((await self.idle_entry(request))["id"])
        self.manager.cache = (0, None)
        return web.json_response({"ok": True})

    async def move_entry(self, request):
        self.config.move(request.match_info["id"], 1 if (await request.json())["delta"] > 0 else -1)
        return web.json_response({"ok": True})

    async def browse(self, request):
        return web.json_response(await asyncio.to_thread(self.list_folder, request.query.get("path", "")))

    async def suggest(self, request):
        return web.json_response(await asyncio.to_thread(suggest, request.query["path"]))

    async def discover(self, request):
        return web.json_response(await asyncio.to_thread(self.scan))

    def scan(self):
        known = {Path(e[k]) for e in self.config.entries for k in ("path", "stop_path") if e[k]}
        folders = {p.parent for p in known} | set(map(Path, self.config.settings["scan_dirs"]))
        files, missing = [], []
        for folder in sorted(folders):
            try:
                for p in folder.iterdir():
                    if p in known or p.suffix.lower() not in EXTENSIONS or p.name == "__init__.py":
                        continue
                    if p.is_file() and not p.is_symlink():
                        files.append({"path": str(p), "modified": p.stat().st_mtime})
            except OSError:
                missing.append(str(folder))
        files.sort(key=lambda f: f["modified"], reverse=True)
        return {"files": files, "folders": len(folders), "missing": missing}

    def list_folder(self, path):
        if not path and os.name != "nt":
            path = str(Path.home())
        if not path:
            return {"path": "", "parent": None, "folders": [d for d in os.listdrives()], "files": []}
        if not os.path.isabs(path) or path.startswith("\\\\") or not os.path.isdir(path):
            raise ValueError("Folder not found")
        path = os.path.normpath(path)
        try:
            items = sorted(os.scandir(path), key=lambda i: i.name.lower())
        except OSError:
            raise ValueError("Cannot read folder") from None
        up = os.path.dirname(path)
        return {"path": path, "parent": "" if up == path else up,
                "folders": [i.path for i in items if i.is_dir()],
                "files": [i.path for i in items if i.name.lower().endswith(EXTENSIONS)]}

    async def listen(self):
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        s = self.config.settings
        self.site = web.TCPSite(self.runner, s["bind"], s["port"], shutdown_timeout=2)
        await self.site.start()

    async def rebind(self, settings):
        old = self.site
        same_port = settings["port"] == self.config.settings["port"]
        if same_port:
            await old.stop()
        site = web.TCPSite(self.runner, settings["bind"], settings["port"], shutdown_timeout=2)
        try:
            await site.start()
        except OSError as exc:
            if same_port:
                s = self.config.settings
                self.site = web.TCPSite(self.runner, s["bind"], s["port"], shutdown_timeout=2)
                await self.site.start()
            raise ValueError(f"Cannot bind to this address or port: {exc.strerror}") from None
        self.site = site
        if not same_port:
            asyncio.get_running_loop().call_later(2, lambda: asyncio.ensure_future(old.stop()))
