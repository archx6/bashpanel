import glob
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import psutil

from .config import check_batch, command_prefix, read_json, write_json

RUNNER = Path(__file__).with_name("runner.py")
SHELLS = re.compile(r"^(python[\d.w]*|pyw?|powershell|pwsh|cmd|bash|dash|sh)(?:\.exe)?$", re.I)
ACTIVE = ("running", "starting", "unresponsive")


class Problem(Exception):
    def __init__(self, text, conflicts=None):
        super().__init__(text)
        self.conflicts = conflicts


class Snapshot:
    details = {}

    def __init__(self):
        # On Windows a separate ppid() call per PID would walk the system process list repeatedly.
        attrs = ["pid", "name", "create_time"]
        if os.name != "nt":
            attrs.extend(["ppid", "status"])
        found = [p.info for p in psutil.process_iter(attrs) if p.info.get("status") != psutil.STATUS_ZOMBIE]
        parents = psutil._psplatform.ppid_map() if os.name == "nt" else {i["pid"]: i["ppid"] for i in found}
        self.procs = {i["pid"]: (parents.get(i["pid"], 0), i["name"] or "", i["create_time"] or 0) for i in found}
        self.ports = {}
        for c in psutil.net_connections("tcp"):
            if c.status == psutil.CONN_LISTEN and c.pid in self.procs:
                self.ports.setdefault(c.laddr.port, set()).add(c.pid)
        self.children = {}
        for pid, (ppid, _, created) in self.procs.items():
            if ppid in self.procs and self.procs[ppid][2] <= created:
                self.children.setdefault(ppid, []).append(pid)
        alive = {(pid, v[2]) for pid, v in self.procs.items()}
        for key in list(Snapshot.details):
            if key not in alive:
                Snapshot.details.pop(key, None)

    def created(self, pid):
        return self.procs[pid][2] if pid in self.procs else None

    def detail(self, pid):
        key = (pid, self.created(pid))
        found = Snapshot.details.get(key)
        if found is None:
            values = []
            p = None
            try:
                p = psutil.Process(pid)
            except psutil.Error:
                pass
            for get in ("exe", "cmdline", "cwd"):
                try:
                    v = getattr(p, get)() if p else ""
                    value = " ".join(v) if isinstance(v, list) else v or ""
                    values.append(value.lower() if os.name == "nt" else value)
                except (psutil.Error, OSError):
                    values.append("")
            found = Snapshot.details[key] = tuple(values)
        return found

    def tree(self, pids):
        found, todo = set(), [p for p in pids if p in self.procs]
        while todo:
            pid = todo.pop()
            if pid not in found:
                found.add(pid)
                todo += self.children.get(pid, [])
        return found

    def parent(self, pid):
        ppid = self.procs[pid][0]
        return ppid if pid in self.children.get(ppid, []) else None


class Manager:
    def __init__(self, config):
        self.config = config
        self.runs_root = config.data / "runs"
        self.locks, self.locks_guard = {}, threading.Lock()
        self.busy = {}
        self.cache, self.cache_lock = (0, None), threading.Lock()

    def runs(self, entry_id):
        folder = self.runs_root / entry_id
        return sorted((p for p in folder.iterdir() if (p / "meta.json").exists()), reverse=True) \
            if folder.is_dir() else []

    def last_run(self, entry_id):
        return next((r for r in self.runs(entry_id) if not r.name.endswith("-stop")), None)

    def read_run(self, folder, snap):
        meta = read_json(folder / "meta.json", {})
        status = read_json(folder / "status.json") or {"pids": [], "exit_code": None, "main_ended": None,
                                                       "ended": None, "updated": 0}
        pid, created = meta["runner"]
        now = snap.created(pid)
        alive = now is not None and abs(now - created) < 0.01 and not status["ended"]
        pids = {p for p in status["pids"] if alive and p in snap.procs and snap.created(p) <= status["updated"] + 1}
        return {"folder": folder, "meta": meta, "status": status, "alive": alive, "runner": pid, "pids": pids,
                "stopped": (folder / "stopped").exists()}

    def runs_script(self, snap, pid, entry):
        if not SHELLS.match(snap.procs[pid][1]):
            return False
        _, cmd, cwd = snap.detail(pid)
        path = os.path.normcase(entry["path"])
        folder, name = os.path.split(path)
        if not re.search(rf"(^|[\s\"']){re.escape(path)}($|[\s\"'])", cmd) and not (cwd.rstrip("\\") == folder and
                                    re.search(rf"(^|[\s\"'\\/]){re.escape(name)}($|[\s\"'])", cmd)):
            return False
        return all(re.search(rf"""(^|[\s"']){re.escape(a.lower() if os.name == "nt" else a)}($|[\s"'])""", cmd) for a in entry["args"])

    def is_service(self, snap, pid, entry):
        exe, cmd, _ = snap.detail(pid)
        if entry["match"]:
            return bool(re.search(entry["match"], f"{exe}\n{cmd}", re.I))
        folder = os.path.join(os.path.normcase(os.path.dirname(entry["path"])), "")
        while pid:
            exe, cmd, _ = snap.detail(pid)
            # Generic Linux directories such as /usr/bin do not identify a service.
            if self.runs_script(snap, pid, entry) or (os.name == "nt" and (folder in exe or folder in cmd)):
                return True
            pid = snap.parent(pid)
        return False

    def externals(self, snap, entry, skip):
        return {p for p in snap.procs if p not in skip and SHELLS.match(snap.procs[p][1])
                and self.runs_script(snap, p, entry)}

    def inspect(self, entry, snap, panel_pids=frozenset()):
        folder = next(iter(self.runs(entry["id"])), None) if entry["kind"] == "switch" \
            else self.last_run(entry["id"])
        run = self.read_run(folder, snap) if folder else None
        alive = bool(run and run["alive"])
        owned = snap.tree(run["pids"] | {run["runner"]}) - {run["runner"]} if alive else set()
        r = {"state": "stopped", "since": None, "external": False, "exit_code": None, "ended": None,
             "run": folder.name if folder else None, "pids": set(owned), "runner": run["runner"] if alive else None,
             "alive": alive, "pid": None, "holder": None, "stop_requested": bool(run and run["stopped"])}
        if run:
            r["exit_code"], r["ended"] = run["status"]["exit_code"], run["status"]["main_ended"]
        if entry["kind"] == "switch":
            off = bool(run and folder.name.endswith("-stop"))
            busy = alive and not run["status"]["main_ended"]
            r.update(alive=busy, since=run["meta"]["started"] if busy else None,
                     pids=r["pids"] if busy else set())
            if busy:
                r["state"] = "stopping" if off else "starting"
            elif run:
                r["state"] = "failed" if r["exit_code"] != 0 else "stopped" if off else "on"
            return r
        if entry["kind"] == "task":
            # A launcher can exit before the last child in its run.
            if alive:
                r.update(state="running", since=run["meta"]["started"], ended=None, exit_code=None)
            elif ext := self.externals(snap, entry, panel_pids):
                r.update(state="running", external=True, pids=snap.tree(ext), since=min(map(snap.created, ext)))
            elif run:
                r["ended"] = run["status"]["ended"] or r["ended"]
                r["state"] = "aborted" if run["stopped"] else "failed" if r["exit_code"] != 0 else "ok"
            return r

        mine, foreign = set(), set()
        for port in entry["ports"]:
            for pid in snap.ports.get(port, ()):
                if pid in owned:
                    mine.add(pid)
                elif entry["group"] and any(
                    other["id"] != entry["id"] and other["group"] == entry["group"]
                    and other["ports"][:1] == [port] and other["match"] and self.is_service(snap, pid, other)
                    for other in self.config.entries
                ):
                    continue
                elif self.is_service(snap, pid, entry):
                    mine.add(pid)
                else:
                    foreign.add(pid)
        r["pids"] |= snap.tree(mine)
        first = [p for p in snap.ports.get(entry["ports"][0], ()) if p in mine] if entry["ports"] else []
        if first:
            pid = min(first, key=snap.created)
            fresh = alive and time.time() - snap.created(pid) < 1
            r.update(state="running", pid=pid, since=snap.created(pid), external=pid not in owned and not fresh)
        elif foreign:
            pid = min(foreign)
            r.update(state="foreign", holder=f"{snap.procs[pid][1]} (PID {pid})")
        elif alive:
            waited = time.time() - run["meta"]["started"]
            limit = entry["start_timeout"] or self.config.settings["start_timeout"]
            r.update(since=run["meta"]["started"], pid=min(run["pids"], default=None),
                     state="running" if not entry["ports"] else "starting" if waited < limit else "unresponsive")
        elif not entry["ports"] and (ext := self.externals(snap, entry, panel_pids)):
            r.update(state="running", external=True, pids=snap.tree(ext), since=min(map(snap.created, ext)))
        elif mine:
            r["state"] = "unresponsive"
        elif run and not run["stopped"]:
            if run["meta"]["started"] > psutil.boot_time():
                r["state"] = "crashed"
        return r

    def panel_pids(self, snap):
        pids = {os.getpid()}
        for entry in self.config.entries:
            for folder in self.runs(entry["id"])[:3]:
                run = self.read_run(folder, snap)
                if run["alive"]:
                    pids |= snap.tree(run["pids"]) | {run["runner"]}
        return pids

    def states(self, fresh=False):
        with self.cache_lock:
            when, value = self.cache
            entries = self.config.entries
            if fresh or value is None or time.monotonic() - when > 1 or {e["id"] for e in entries} != set(value):
                snap = Snapshot()
                panel = self.panel_pids(snap)
                value = {e["id"]: self.inspect(e, snap, panel) for e in entries}
                self.cache = (time.monotonic(), value)
            return value

    def one(self, entry):
        snap = Snapshot()
        return snap, self.inspect(entry, snap, self.panel_pids(snap))

    def is_active(self, state):
        return state["state"] in (*ACTIVE, "stopping") or state["alive"]

    def choices(self, entry):
        return sorted(os.path.basename(p) for p in glob.glob(entry["choice_glob"])) if entry["choice_glob"] else []

    @contextmanager
    def lock(self, entry):
        key = ("group", entry["group"]) if entry["group"] else ("entry", entry["id"])
        with self.locks_guard:
            lock = self.locks.setdefault(key, threading.Lock())
        if not lock.acquire(blocking=False):
            raise Problem("An action is already in progress. Try again shortly.")
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def marked(self, entry, state):
        self.busy[entry["id"]] = state
        try:
            yield
        finally:
            self.busy.pop(entry["id"], None)
            self.cache = (0, None)

    def command(self, path, args, interpreter):
        s, ext = self.config.settings, os.path.splitext(path)[1].lower()
        if ext in (".cmd", ".bat"):
            check_batch(path, args)
            quoted = " ".join(f'"{a}"' for a in [path, *args])
            return f'cmd.exe /d /s /c "{quoted}"'
        prefix = command_prefix(interpreter or s["interpreter_" + ext[1:]])
        exe = shutil.which(prefix[0])
        if not exe:
            raise Problem(f"Interpreter not found: {prefix[0]}")
        return [exe, *prefix[1:], path, *args]

    def launch(self, entry, args, stop=False):
        path = (stop and entry["stop_path"]) or entry["path"]
        if not os.path.isfile(path):
            raise Problem(f"File not found: {path}")
        same = os.path.splitext(path)[1].lower() == os.path.splitext(entry["path"])[1].lower()
        cmd = self.command(path, args, entry["interpreter"] if same else "")
        drop = {"NODEFAULTCURRENTDIRECTORYINEXEPATH", "__PYVENV_LAUNCHER__", "BASHPANEL_DATA"}
        env = {k: v for k, v in os.environ.items() if k.upper() not in drop}
        env.update({"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", **entry["env"]})
        spec = {"cmd": cmd, "cwd": entry["cwd"] or os.path.dirname(path), "env": env, "redact": entry["redact"],
                "log_bytes": self.config.settings["log_mb"] * 1024 * 1024}
        now = time.time()
        name = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03}"
        folder = self.runs_root / entry["id"] / (name + ("-stop" if stop else ""))
        folder.mkdir(parents=True)
        base = getattr(sys, "_base_executable", sys.executable)
        exe = os.path.join(os.path.dirname(base), "python.exe") if os.name == "nt" else sys.executable
        options = dict(cwd=self.config.data, stdin=subprocess.PIPE, stderr=open(folder / "runner.err", "wb"),
                       stdout=subprocess.DEVNULL, env=env)
        argv = [exe, "-I", str(RUNNER), str(folder)]
        try:
            if os.name == "nt":
                flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
                try:
                    p = subprocess.Popen(argv, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
                except PermissionError:
                    p = subprocess.Popen(argv, creationflags=flags, **options)
            else:
                p = subprocess.Popen(argv, start_new_session=True, **options)
        finally:
            options["stderr"].close()
        write_json(folder / "meta.json", {"runner": [p.pid, psutil.Process(p.pid).create_time()], "started": now})
        p.stdin.write(json.dumps(spec).encode())
        p.stdin.close()
        threading.Thread(target=p.wait, daemon=True).start()
        self.prune(entry["id"])
        return folder

    def prune(self, entry_id):
        snap = Snapshot()
        for folder in self.runs(entry_id)[self.config.settings["keep_runs"]:]:
            if folder != self.last_run(entry_id) and not self.read_run(folder, snap)["alive"]:
                shutil.rmtree(folder, ignore_errors=True)

    def conflicts(self, entry):
        if not entry["group"]:
            return []
        states = self.states(fresh=True)
        return [e for e in self.config.entries if e["group"] == entry["group"] and e["id"] != entry["id"]
                and self.is_active(states[e["id"]])]

    def start(self, entry_id, choice=None, switch=False, restart=False):
        entry = self.entry(entry_id)
        with self.lock(entry), self.marked(entry, "starting"):
            args = list(entry["args"])
            if entry["choice_glob"]:
                if choice not in self.choices(entry):
                    raise Problem("Choose a file first.")
                args.append(choice)
            _, state = self.one(entry)
            if state["state"] == "foreign":
                raise Problem(f"Port in use by another process: {state['holder']}")
            if self.is_active(state) and not restart:
                raise Problem("Already running.")
            if entry["requires"]:
                needed = self.entry(entry["requires"])
                if self.one(needed)[1]["state"] != "running":
                    raise Problem(f"Start this first: {needed['name']}")
            others = self.conflicts(entry)
            if others and not switch:
                names = ", ".join(o["name"] for o in others)
                raise Problem(f"Still running in group {entry['group']}: {names}", [o["name"] for o in others])
            if self.is_active(state):
                self.busy[entry_id] = "stopping"
                self.halt(entry)
            for other in others:
                with self.marked(other, "stopping"):
                    self.halt(other)
            if others and self.one(entry)[1]["state"] == "foreign":
                raise Problem("Port is still in use.")
            self.busy[entry_id] = "starting"
            return self.launch(entry, args).name

    def stop(self, entry_id):
        entry = self.entry(entry_id)
        with self.lock(entry), self.marked(entry, "stopping"):
            if entry["kind"] != "switch":
                self.halt(entry)
            elif self.is_active(self.one(entry)[1]):
                self.halt({**entry, "stop_path": ""})
            else:
                self.launch(entry, entry["stop_args"], stop=True)

    def entry(self, entry_id):
        entry = self.config.get(entry_id)
        if not entry:
            raise Problem("Entry not found.")
        return entry

    def targets(self, entry, snap, state):
        pids = set(state["pids"])
        for pid in list(pids):
            parent = snap.parent(pid) if pid in snap.procs else None
            while parent and self.runs_script(snap, parent, entry):
                pids |= snap.tree([parent])
                parent = snap.parent(parent)
        safe, pid = {os.getpid(), state["runner"]}, os.getpid()
        while pid := snap.parent(pid):
            safe.add(pid)
        return pids - safe

    def halt(self, entry):
        run = self.last_run(entry["id"])
        if run:
            (run / "stopped").touch()
        snap, state = self.one(entry)
        if not self.is_active(state):
            return
        known = {(p, snap.created(p)) for p in self.targets(entry, snap, state)}
        timeout = entry["stop_timeout"] or self.config.settings["stop_timeout"]
        kill_at = time.monotonic()
        stopper = None
        if entry["stop_path"]:
            stopper = self.launch(entry, entry["stop_args"], stop=True)
            kill_at += timeout
        deadline = kill_at + timeout
        while True:
            snap, state = self.one(entry)
            known |= {(p, snap.created(p)) for p in self.targets(entry, snap, state)}
            left = [(p, c) for p, c in known if snap.created(p) == c]
            if not left and not self.is_active(state):
                break
            if time.monotonic() > deadline:
                raise Problem("Could not stop these processes: " +
                              ", ".join(f"{snap.procs[p][1]} (PID {p})" for p, _ in left))
            if time.monotonic() >= kill_at:
                for pid, created in sorted(left, key=lambda t: t[1]):
                    try:
                        p = psutil.Process(pid)
                        if p.create_time() == created:
                            p.kill()
                    except psutil.NoSuchProcess:
                        pass
                    except psutil.AccessDenied:
                        pass
            time.sleep(0.2)
        while stopper and self.read_run(stopper, Snapshot())["alive"] and time.monotonic() < deadline:
            time.sleep(0.2)

    def log(self, entry, run, cursor):
        first = not cursor
        if run == "external":
            if not entry["log_file"] or not os.path.isfile(entry["log_file"]):
                return "", "0:0"
            files, n = {0: entry["log_file"]}, 0
        else:
            folder = self.runs_root / entry["id"] / run
            if not re.fullmatch(r"\d{8}-\d{6}-\d{3}(-stop)?", run) or not folder.is_dir():
                raise Problem("Run not found.")
            files = {int(p.name.split(".")[1]): p for p in folder.glob("out.*.log")}
            if not files:
                return "", ""
            n = max(files)
        pos = 0
        if first:
            pos = max(0, os.path.getsize(files[n]) - 131072)
        else:
            n, pos = map(int, cursor.split(":"))
            if n not in files:
                n, pos = min(files), 0
        try:
            with open(files[n], "rb") as f:
                size = f.seek(0, 2)
                if pos > size:
                    pos = 0
                f.seek(pos)
                data = f.read(262144)
        except OSError:
            return "", cursor or "0:0"
        if first and pos:
            cut = data.find(b"\n") + 1
            data, pos = data[cut:], pos + cut
        if len(data) < 262144:
            data = data[:data.rfind(b"\n") + 1]
        pos += len(data)
        if not data and n + 1 in files:
            return self.log(entry, run, f"{n + 1}:0")
        text = data.decode("utf-8", "replace")
        if run == "external":
            for rule in entry["redact"]:
                text = re.sub(rule, lambda m: m[0].replace(m[1], "•••") if m.re.groups and m[1] else "•••",
                              text, flags=re.M)
        return text, f"{n}:{pos}"

    def run_list(self, entry):
        snap = Snapshot()
        result = []
        for folder in self.runs(entry["id"]):
            r = self.read_run(folder, snap)
            result.append({"id": folder.name, "stop": folder.name.endswith("-stop"), "alive": r["alive"],
                           "started": r["meta"]["started"], "ended": r["status"]["ended"] or r["status"]["main_ended"],
                           "exit_code": r["status"]["exit_code"]})
        return result
