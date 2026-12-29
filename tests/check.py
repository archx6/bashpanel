"""Run with python tests/check.py. Each server uses temporary data and ports."""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from panel.manager import Manager
from panel.config import SETTINGS, clean_entry, clean_settings, suggest
from panel.web import access
from panel.window import ensure_server

DUMMIES = ROOT / "tests" / "dummies"
PY = sys._base_executable
WINDOWS = os.name == "nt"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TMP = Path(tempfile.mkdtemp(prefix="bashpanel-test-"))
reserved = []


def port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    reserved.append(s)
    return s.getsockname()[1]


PORTS = [port() for _ in range(24)]
for s in reserved:
    s.close()


def wait(what, test, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := test():
            return value
        time.sleep(0.15)
    raise AssertionError(f"Timed out: {what}")


def listening(p):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", p)) == 0


class Panel:
    def __init__(self, name):
        self.data, self.port = TMP / name, PORTS.pop()
        self.data.mkdir()
        (self.data / "config.json").write_text(json.dumps(
            {"settings": {"port": self.port, "bind": "127.0.0.1", "stop_timeout": 8, "start_timeout": 15}, "entries": []}))
        self.up()

    def up(self):
        self.proc = subprocess.Popen([sys.executable, "-m", "panel"], cwd=ROOT, creationflags=FLAGS,
                                     env={**os.environ, "BASHPANEL_DATA": str(self.data)},
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait("Server ready", lambda: listening(self.port))
        self.csrf = ""
        self.csrf = self.call("GET", "session")[1]["csrf"]

    def kill(self):
        if not WINDOWS:
            self.proc.kill()
            self.proc.wait(timeout=5)
            return
        tree = [*psutil.Process(self.proc.pid).children(), psutil.Process(self.proc.pid)]
        for p in tree:
            if "-m panel" in " ".join(p.cmdline()):
                p.kill()
        psutil.wait_procs(tree[-1:], 5)
        wait("Server stopped", lambda: not listening(self.port))

    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=40)
        h = {"X-CSRF-Token": self.csrf, "Content-Type": "application/json"}
        h.update(headers or {})
        c.request(method, "/api/" + path, json.dumps(body or {}) if method != "GET" else None,
                  {k: v for k, v in h.items() if v is not None})
        r = c.getresponse()
        self.cookie = r.getheader("Set-Cookie", "").split(";")[0]
        data = json.loads(r.read())
        c.close()
        return r.status, data

    def ok(self, method, path, body=None):
        status, data = self.call(method, path, body)
        assert status == 200, f"{method} {path}: {status} {data}"
        return data

    def add(self, name, script, args=(), **more):
        return self.ok("POST", "edit/entries", {"name": name, "kind": "service", "path": str(DUMMIES / script),
                                                "args": [str(a) for a in args], "env": {"DUMMY_PY": PY}, **more})["id"]

    def service(self, name, **more):
        """Create a service with a dedicated port and PID file."""
        p, pidfile = PORTS.pop(), TMP / f"{name}-{time.time_ns()}.pids"
        return self.add(name, "service.py", [p, pidfile], ports=[p], **more), p, pidfile

    def state(self, entry_id):
        return next(e for e in self.ok("GET", "status")["entries"] if e["id"] == entry_id)

    def until(self, entry_id, state):
        try:
            return wait(f"{entry_id} reaches {state}", lambda: (s := self.state(entry_id))["state"] == state and s)
        except AssertionError as exc:
            raise AssertionError(f"{exc}, got {self.state(entry_id)}") from None

    def log(self, entry_id, run):
        return self.ok("GET", f"entries/{entry_id}/log?run={run}")["text"]


def pids(file, count=3):
    return wait("Child processes", lambda: file.exists() and len(x := file.read_text().split()) >= count and [int(i) for i in x])


def gone(ids):
    return [i for i in ids if psutil.pid_exists(i)] == []


def start_stop(p):
    """Process tree, live logs and redaction"""
    i, prt, f = p.service("a", redact=[r"Secret (\S+)"])
    p.ok("POST", f"entries/{i}/start")
    s = p.until(i, "running")
    assert listening(prt) and not s["external"] and s["since"]
    text = wait("Log", lambda: "stderr" in (t := p.log(i, s["run"])) and t)
    assert "ready for café" in text and "ABC123" not in text and "Secret •••" in text, text
    assert "\tE\tSample stderr" in text and "\tO\tready" in text
    raw = b"".join(x.read_bytes() for x in (p.data / "runs" / i).rglob("*") if x.is_file() and x.suffix != ".tmp")
    assert b"ABC123" not in raw, "Secret written to disk"
    assert p.call("POST", f"entries/{i}/start")[0] == 409
    ids = pids(f)
    p.ok("POST", f"entries/{i}/stop")
    assert gone(ids) and not listening(prt)
    assert p.state(i)["state"] == "stopped"


def task_children(p):
    """Keep a task cancellable after its launcher exits"""
    pidfile = TMP / "task-child.pids"
    i = p.add("Background task", "service.py", ["launch", pidfile], kind="task")
    p.ok("POST", f"entries/{i}/start")
    ids = pids(pidfile, 1)
    wait("Launcher exit", lambda: p.ok("GET", f"entries/{i}/runs")[0]["exit_code"] == 0)
    time.sleep(1.1)  # Let any status cached before the launcher exited expire.
    state = p.state(i)
    assert state["state"] == "running" and state["ended"] is None and state["exit_code"] is None, state
    assert p.call("POST", f"entries/{i}/start")[0] == 409
    p.ok("POST", f"entries/{i}/stop")
    assert gone(ids) and p.state(i)["state"] == "aborted"


def detached(p):
    """Detached service and stop script"""
    prt, f = PORTS.pop(), TMP / "detached.pids"
    script = "starter.ps1" if WINDOWS else "starter.sh"
    i = p.add("Background", script, ["start", prt, f], ports=[prt],
              stop_path=str(DUMMIES / script), stop_args=["stop", str(prt), str(f)], stop_timeout=3)
    p.ok("POST", f"entries/{i}/start")
    s = p.until(i, "running")
    wait("Launcher exited", lambda: p.state(i)["exit_code"] == 0)
    assert p.state(i)["state"] == "running" and not s["external"], (s, p.state(i))
    ids = pids(f)
    p.ok("POST", f"entries/{i}/stop")
    assert gone(ids) and p.state(i)["state"] == "stopped"
    stop_run = next(r for r in p.ok("GET", f"entries/{i}/runs") if r["stop"])
    assert "Stop script ran" in p.log(i, stop_run["id"])


def restart(p):
    """Restart replaces the process tree"""
    i, _, f = p.service("restart")
    p.ok("POST", f"entries/{i}/start")
    a = p.until(i, "running")
    old = pids(f)
    p.ok("POST", f"entries/{i}/restart")
    b = p.until(i, "running")
    assert gone(old) and b["pid"] != a["pid"] and b["since"] > a["since"]
    p.ok("POST", f"entries/{i}/stop")


def crash(p):
    """Detect and acknowledge crashes"""
    i, _, f = p.service("crash")
    p.ok("POST", f"entries/{i}/start")
    p.until(i, "running")
    for pid in pids(f):
        psutil.Process(pid).kill()
    s = p.until(i, "crashed")
    assert s["exit_code"] not in (0, None)
    p.ok("POST", f"entries/{i}/stop")
    assert p.state(i)["state"] == "stopped"


def panel_crash(_):
    """Recover runs after server failure"""
    p = Panel("restart")
    try:
        i, prt, f = p.service("survivor")
        t = p.add("Slow", "service.py", ["child", 0, TMP / "slow.pids"], kind="task")
        p.ok("POST", f"entries/{i}/start")
        p.ok("POST", f"entries/{t}/start")
        before, ids = p.until(i, "running"), pids(f)
        slow = pids(TMP / "slow.pids", 1)
        p.kill()
        time.sleep(0.5)
        assert listening(prt) and all(map(psutil.pid_exists, ids)), "Service stopped with server"
        psutil.Process(slow[0]).terminate()
        wait("Task exits while offline", lambda: gone(slow))
        p.up()
        after = p.state(i)
        assert after["state"] == "running" and after["pid"] == before["pid"] and not after["external"]
        assert abs(p.until(t, "failed")["exit_code"]) == 15
        p.ok("POST", f"entries/{i}/stop")
        assert gone(ids)
    finally:
        p.kill()


def group(p):
    """Exclusive groups and concurrent requests"""
    a, port_a, fa = p.service("gpu-a", group="GPU")
    b, _, fb = p.service("gpu-b", group="GPU")
    c = p.add("GPU task", "task.py", [0], kind="task", group="GPU")
    p.ok("POST", f"entries/{a}/start")
    p.until(a, "running")
    old = pids(fa)
    for other in (b, c):
        status, data = p.call("POST", f"entries/{other}/start")
        assert status == 409 and data["conflicts"] == ["gpu-a"], data
    assert not fb.exists() and listening(port_a)
    ended = max(psutil.Process(x).create_time() for x in old)
    p.ok("POST", f"entries/{b}/start", {"switch": True})
    assert gone(old) and not listening(port_a), "Second process started too early"
    p.until(b, "running")
    assert p.state(a)["state"] == "stopped" and psutil.Process(pids(fb)[0]).create_time() > ended
    p.ok("POST", f"entries/{b}/stop")
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(r[0] for r in pool.map(lambda x: p.call("POST", f"entries/{x}/start"), (a, b)))
    assert codes == [200, 409], codes
    for x in (a, b):
        p.ok("POST", f"entries/{x}/stop")


def shared_port(p):
    """Switch services sharing a port"""
    a, port_a, fa = p.service("model-a", group="Models", match="model-a")
    b = p.add("model-b", "service.py", [port_a, TMP / "model-b.pids"],
              ports=[port_a], group="Models", match="model-b")
    p.ok("POST", f"entries/{a}/start")
    p.until(a, "running")
    assert p.state(b)["state"] == "stopped"
    status, data = p.call("POST", f"entries/{b}/start")
    assert status == 409 and data["conflicts"] == ["model-a"], data
    p.ok("POST", f"entries/{b}/start", {"switch": True})
    p.until(b, "running")
    assert gone(pids(fa)) and p.state(a)["state"] == "stopped"
    p.ok("POST", f"entries/{b}/stop")


def by_hand(p):
    """Detect external processes and close their parent window"""
    prt, f = PORTS.pop(), TMP / "hand.pids"
    i = p.add("Window", "window.bat" if WINDOWS else "service.py", [prt, f], ports=[prt], group="Hand")
    other = p.service("hand-b", group="Hand")[0]
    env = {**os.environ, "DUMMY_PY": PY}
    cmd = f'cmd.exe /d /s /c ""{DUMMIES / "window.bat"}" {prt} {f}"' if WINDOWS else [
        PY, str(DUMMIES / "service.py"), str(prt), str(f)]
    window = subprocess.Popen(cmd, env=env, cwd=TMP, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, creationflags=FLAGS)
    s = p.until(i, "running")
    assert s["external"], s
    assert p.call("POST", f"entries/{other}/start")[1]["conflicts"] == ["Window"]
    ids = pids(f)
    p.ok("POST", f"entries/{i}/stop")
    assert window.wait(3) is not None
    wait("external process exit", lambda: gone(ids))


def foreign(p):
    """Leave unrelated listeners alone"""
    i, prt, _ = p.service("foreign")
    other = subprocess.Popen([PY, "-c", f"import socket,time;s=socket.socket();s.bind(('127.0.0.1',{prt}));s.listen();time.sleep(60)"],
                             cwd=TMP, creationflags=FLAGS)
    try:
        assert "python" in p.until(i, "foreign")["holder"]
        assert p.call("POST", f"entries/{i}/start")[0] == 409
        p.call("POST", f"entries/{i}/stop")
        assert other.poll() is None
    finally:
        other.kill()


def arguments(_):
    """Match whole arguments"""
    class Snap:
        procs = {1: (0, "python.exe", 0)}
        def detail(self, pid):
            return "", r"python.exe c:\x5\job.py 15 on", ""
    runs = lambda *args: Manager.runs_script(None, Snap(), 1, {"path": r"c:\x5\job.py", "args": list(args)})
    assert runs("15", "ON" if WINDOWS else "on") and not runs("5") and not runs("o")


def tasks(p):
    """Tasks, log retention, choices and dependencies"""
    good, bad = (p.add(f"Exit {n}", "task.py", [n], kind="task") for n in (0, 7))
    p.ok("POST", f"entries/{good}/start")
    p.ok("POST", f"entries/{bad}/start")
    assert p.until(good, "ok")["exit_code"] == 0 and p.until(bad, "failed")["exit_code"] == 7
    p.ok("PUT", "edit/settings", {"log_mb": 1, "keep_runs": 3})
    big = p.add("Large output", "task.py", [0, 20000], kind="task")
    for _ in range(5):
        p.ok("POST", f"entries/{big}/start")
        p.until(big, "ok")
    folders = list((p.data / "runs" / big).iterdir())
    assert len(folders) == 3, folders
    size = sum(x.stat().st_size for x in max(folders).glob("out.*.log"))
    assert 200_000 < size < 1_200_000, size
    assert "Arguments" in p.log(big, max(folders).name)
    pick = p.add("Choice", "task.py", [0], kind="task", choice_glob=str(DUMMIES / "*.ps1"))
    assert p.state(pick)["choices"] == ["button.ps1", "starter.ps1"]
    for value in (None, "..\\check.py", "x.ps1"):
        assert p.call("POST", f"entries/{pick}/start", {"choice": value})[0] == 409
    p.ok("POST", f"entries/{pick}/start", {"choice": "starter.ps1"})
    assert "starter.ps1" in p.log(pick, p.until(pick, "ok")["run"])
    need = p.add("Dependent", "task.py", [0], kind="task", requires=p.service("required")[0])
    assert p.call("POST", f"entries/{need}/start")[0] == 409


def security(p):
    """Network, CSRF, origin and path checks"""
    i = p.service("guard")[0]
    assert p.call("GET", "status")[0] == 200
    assert not (p.data / "auth.json").exists()
    assert p.call("POST", f"entries/{i}/start", headers={"X-CSRF-Token": None})[0] == 403
    assert p.call("POST", f"entries/{i}/start", headers={"X-CSRF-Token": "wrong"})[0] == 403
    assert p.call("POST", f"entries/{i}/start", headers={"Origin": "http://boese.example"})[0] == 403
    assert p.call("POST", f"entries/{i}/start", headers={"Content-Type": "text/plain"})[0] == 415
    assert p.call("GET", "status", headers={"Host": "boese.example"})[0] == 403
    path = str(DUMMIES / "task.py").replace("\\", "%5C").replace(":", "%3A")
    assert p.call("POST", f"entries/{path}/start", {"path": str(DUMMIES / "task.py")})[0] in (404, 409)
    p.call("POST", f"entries/{i}/start", {"path": r"C:\Windows\System32\calc.exe", "args": ["x"]})
    assert "calc" not in json.dumps(p.ok("GET", "status"))
    p.ok("POST", f"entries/{i}/stop")
    assert p.call("GET", f"entries/{i}/log?run=..%5C..")[0] == 409
    s = {**SETTINGS}
    assert access("127.0.0.1", "localhost:1", s) == "local" and access("::1", "[::1]:1", s) == "local"
    assert access("192.168.0.5", "192.168.0.178:1", s) == "lan" and access("::ffff:192.168.0.5", "192.168.0.178", s) == "lan"
    assert access("192.168.0.5", "localhost", s) != "local", "LAN client passed as local"
    assert access("127.0.0.1", "boese.example", s) is None and access("8.8.8.8", "192.168.0.178", s) is None
    for bad in ({"path": r"C:\Windows\System32\calc.exe"}, {"path": "relativ.ps1"}, {"path": r"\\server\x\a.ps1"},
                {"path": str(DUMMIES / "window.bat"), "args": ["a&calc"]}, {"path": str(DUMMIES / "task.py"), "ports": ["80"]}):
        try:
            clean_entry({"name": "x", "kind": "task", **bad})
        except ValueError:
            continue
        raise AssertionError(f"accepted: {bad}")
    try:
        clean_settings({"networks": ["0.0.0.0/0"]}, s)
        raise AssertionError("Public network accepted")
    except ValueError:
        pass


def password(_):
    """Optional password, login, revocation and removal"""
    p = Panel("auth")
    try:
        secret = "local-testing-only"
        assert p.call("PUT", "edit/settings", {"remote_edit": True})[0] == 400
        p.ok("POST", "password", {"new": secret})
        assert p.call("GET", "status")[0] == 401
        assert p.call("POST", "login", {"password": "wrong"})[0] == 401
        p.ok("POST", "login", {"password": secret})
        headers = {"Cookie": p.cookie}
        p.csrf = p.call("GET", "session", headers=headers)[1]["csrf"]
        assert p.call("GET", "status", headers=headers)[0] == 200
        p.ok("POST", "login", {"password": secret})
        second = {"Cookie": p.cookie}
        assert p.call("POST", "logout", headers=second)[0] == 403
        assert p.call("POST", "logout", headers=headers)[0] == 200
        assert p.call("GET", "status", headers=headers)[0] == 401
        p.csrf = p.call("GET", "session", headers=second)[1]["csrf"]
        assert p.call("POST", "password", {"old": secret, "new": ""}, second)[0] == 200
        assert p.call("GET", "status")[0] == 200
    finally:
        p.kill()


def editing(_):
    """Edit entries, scan folders, rebind and reload settings"""
    p = Panel("editing")
    try:
        # Other scenarios run task.py concurrently and count as external starts.
        a = p.add("Size 1", "task.py", [0, "edit-a"], kind="task")
        b = p.add("Size 1", "task.py", [1, "edit-b"], kind="task")
        assert (a, b) == ("size-1", "size-1-2")
        entry = next(e for e in p.ok("GET", "edit/config")["entries"] if e["id"] == a)
        entry.pop("id")
        p.ok("PUT", f"edit/entries/{a}", {**entry, "name": "New", "args": ["5"]})
        p.ok("POST", f"entries/{a}/start")
        assert p.until(a, "failed")["exit_code"] == 5
        p.ok("POST", f"edit/entries/{b}/move", {"delta": -1})
        assert [e["id"] for e in p.ok("GET", "status")["entries"]] == [b, a]
        i, _, _ = p.service("running")
        p.ok("POST", f"entries/{i}/start")
        assert p.call("DELETE", f"edit/entries/{i}")[0] == 409, "Running service removed"
        p.ok("POST", f"entries/{i}/stop")
        p.ok("DELETE", f"edit/entries/{b}")
        assert (DUMMIES / "task.py").exists()
        files = p.ok("GET", "edit/browse?path=" + str(DUMMIES).replace("\\", "%5C"))["files"]
        assert len(files) == (7 if WINDOWS else 6), files
        folder = p.data / "search"
        folder.mkdir()
        script = folder / "start-new.ps1"
        script.write_text("param([ValidateSet('start','stop')]$Action)\n$Port = 8123\n")
        p.ok("PUT", "edit/settings", {"scan_dirs": [str(folder), str(folder / "missing")]})
        found = p.ok("GET", "edit/discover")
        assert found["missing"] == [str(folder / "missing")]
        paths = {f["path"] for f in found["files"]}
        assert str(script) in paths and str(DUMMIES / "task.py") not in paths
        assert suggest(str(script))["port"] == 8123
        script.unlink()
        assert str(script) not in {f["path"] for f in p.ok("GET", "edit/discover")["files"]}
        new = PORTS.pop()
        p.ok("PUT", "edit/settings", {"port": new})
        p.port = new
        assert [e["name"] for e in p.ok("GET", "status")["entries"]] == ["New", "running"]
        p.kill()
        p.up()
        assert p.state(a)["name"] == "New"
    finally:
        p.kill()




def switch(p):
    """Switch detection and failure states"""
    script = str(DUMMIES / "button.ps1")
    s = suggest(script)
    assert (s["kind"], s["args"], s["stop_args"], s["stop_path"]) == ("switch", ["on"], ["off"], ""), s
    if WINDOWS:
        assert "pause" in suggest(str(DUMMIES / "window.bat"))["warning"]
    else:
        script = str(DUMMIES / "button.sh")
    i = p.ok("POST", "edit/entries", {"name": "Switch", "kind": "switch", "path": script,
                                      "args": ["on"], "stop_args": ["off"]})["id"]
    assert p.state(i)["run"] is None
    p.ok("POST", f"entries/{i}/start")
    p.until(i, "on")
    p.ok("POST", f"entries/{i}/stop")
    assert "Mode off" in p.log(i, p.until(i, "stopped")["run"])
    p.ok("PUT", f"edit/entries/{i}", {"name": "Switch", "kind": "switch", "path": script,
                                      "args": ["broken"], "stop_args": ["off"]})
    p.ok("POST", f"entries/{i}/start")
    p.until(i, "failed")
    assert ensure_server({"bind": "0.0.0.0", "port": p.port}) == f"http://127.0.0.1:{p.port}/"
    assert p.call("POST", "edit/entries", {"name": "x", "kind": "switch", "path": script})[0] == 400
    assert p.call("POST", "edit/entries", {"name": "x", "kind": "task", "path": script, "requires": i})[0] == 400


SCENARIOS = [start_stop, task_children, detached, restart, crash, panel_crash, group, shared_port,
             by_hand, foreign, tasks, security, editing, switch, arguments, password]


def main():
    begin, failed, main_panel = time.monotonic(), [], None
    only = [a for a in sys.argv[1:] if not a.startswith("-")]

    def run(test):
        started = time.monotonic()
        try:
            test(main_panel)
            return test, None, time.monotonic() - started
        except Exception:
            return test, traceback.format_exc(), time.monotonic() - started
    try:
        main_panel = Panel("main")
        with ThreadPoolExecutor(6) as pool:
            for test, error, seconds in pool.map(run, [s for s in SCENARIOS if not only or s.__name__ in only]):
                print(f"{'FAILED' if error else 'ok    '} {test.__doc__} ({seconds:.1f} s)", flush=True)
                if error:
                    failed.append(f"{test.__name__}: {test.__doc__}\n{error}")
    except Exception:
        failed.append(traceback.format_exc())
    finally:
        for proc in psutil.process_iter():
            try:
                line = " ".join(proc.cmdline())
                if proc.pid != os.getpid() and (str(TMP) in line or
                                                "-m panel" in line and str(TMP) in proc.environ().get("BASHPANEL_DATA", "")):
                    proc.kill()
            except (psutil.Error, OSError):
                pass
        time.sleep(0.3)
        shutil.rmtree(TMP, ignore_errors=True)
    if failed:
        print("\nTests failed\n\n" + "\n".join(failed), file=sys.stderr)
        return 2
    print(f"All passed in {time.monotonic() - begin:.0f} s")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main())
