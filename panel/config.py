import copy
import ipaddress
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("BASHPANEL_DATA") or ROOT / "data").resolve()
EXTENSIONS = (".py", ".sh", ".ps1") + ((".cmd", ".bat") if os.name == "nt" else ())

SETTINGS = {
    "port": 8901,
    "bind": "127.0.0.1",
    "networks": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fe80::/10", "fc00::/7"],
    "hosts": [],
    "scan_dirs": [],
    "remote_edit": False,
    "session_hours": 24,
    "keep_runs": 10,
    "log_mb": 5,
    "start_timeout": 120,
    "stop_timeout": 20,
    "interpreter_ps1": "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File" if os.name == "nt" else "pwsh -NoProfile -File",
    "interpreter_py": getattr(sys, "_base_executable", sys.executable),
    "interpreter_sh": r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else "bash",
}
LIMITS = {"port": (1, 65535), "keep_runs": (1, 500), "session_hours": (1, 8760),
          "log_mb": (1, 1000), "start_timeout": (1, 3600), "stop_timeout": (1, 600)}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(50):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.02)


def read_json(path, default=None):
    for _ in range(50):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except PermissionError:
            time.sleep(0.02)
    raise PermissionError(path)


def command_prefix(text):
    if os.name != "nt" and not os.path.isfile(text):
        import shlex
        return shlex.split(text)
    return [text] if os.path.isfile(text) else text.split()


def _text(raw, key, limit=1000):
    value = raw.get(key) or ""
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise ValueError(f"{key}: invalid text")
    return value.strip()


def _lines(raw, key):
    value = raw.get(key) or []
    if not isinstance(value, list) or len(value) > 100 or \
            any(not isinstance(v, str) or len(v) > 2000 or re.search(r"[\0\r\n]", v) for v in value):
        raise ValueError(f"{key}: invalid list")
    return [v for v in value if v != ""]


def _script(text, label):
    if not text:
        return ""
    text = text.strip('"')
    if not os.path.isabs(text) or text.startswith("\\\\"):
        raise ValueError(f"{label}: expected an absolute local path")
    text = os.path.normpath(text)
    if not text.lower().endswith(EXTENSIONS):
        raise ValueError(f"{label}: supported extensions {', '.join(EXTENSIONS)}")
    if not os.path.isfile(text):
        raise ValueError(f"{label}: File not found: {text}")
    return text


def check_batch(path, args):
    if path.lower().endswith((".cmd", ".bat")):
        if "%" in path or any(re.search(r'["%&|<>^!\r\n]', a) for a in args):
            raise ValueError('Batch paths cannot contain %. Avoid these characters in arguments " % & | < > ^ !')


def _regex(text, label):
    try:
        re.compile(text)
    except re.error as exc:
        raise ValueError(f"{label}: invalid pattern ({exc})") from None
    return text


def clean_entry(raw):
    if not isinstance(raw, dict):
        raise ValueError("Invalid entry")
    e = {"name": _text(raw, "name", 80), "kind": raw.get("kind")}
    if not e["name"]:
        raise ValueError("Name required")
    if e["kind"] not in ("service", "task", "switch"):
        raise ValueError("Choose a service, switch or task")
    e["path"] = _script(_text(raw, "path"), "Script")
    if not e["path"]:
        raise ValueError("Script required")
    e["args"] = _lines(raw, "args")
    e["stop_path"] = _script(_text(raw, "stop_path"), "Stop script")
    e["stop_args"] = _lines(raw, "stop_args")
    check_batch(e["path"], e["args"])
    check_batch(e["stop_path"] or e["path"], e["stop_args"])
    if e["kind"] == "switch" and not (e["stop_args"] or e["stop_path"]):
        raise ValueError("Switches need off arguments or a separate off script")
    e["cwd"] = _text(raw, "cwd")
    if e["cwd"] and not (os.path.isabs(e["cwd"]) and os.path.isdir(e["cwd"])):
        raise ValueError("Working directory not found")
    e["interpreter"] = _text(raw, "interpreter")
    env = raw.get("env") or {}
    if not isinstance(env, dict) or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_()]*", k) or
                                       not isinstance(v, str) or "\0" in v for k, v in env.items()):
        raise ValueError("Use NAME=value for environment variables")
    e["env"] = env
    ports = raw.get("ports") or []
    if not isinstance(ports, list) or any(type(p) is not int or not 1 <= p <= 65535 for p in ports):
        raise ValueError("Ports: expected integers from 1 to 65535")
    e["ports"] = ports
    e["match"] = _regex(_text(raw, "match"), "Process pattern")
    e["group"] = "" if e["kind"] == "switch" else _text(raw, "group", 60)
    e["requires"] = _text(raw, "requires", 80)
    e["log_file"] = _text(raw, "log_file")
    if e["log_file"] and not os.path.isabs(e["log_file"]):
        raise ValueError("Use an absolute log file path")
    e["choice_glob"] = _text(raw, "choice_glob")
    if e["choice_glob"] and not os.path.isabs(e["choice_glob"]):
        raise ValueError("Use an absolute file pattern such as C:\\scripts\\*.txt")
    e["redact"] = [_regex(r, "Redaction") for r in _lines(raw, "redact")]
    for key in ("start_timeout", "stop_timeout"):
        value = raw.get(key)
        if value is not None and (type(value) is not int or not 1 <= value <= 3600):
            raise ValueError(f"{key}: expected 1 to 3600 seconds")
        e[key] = value
    return e


PAIRS = {("off", "on"): ("switch", "on", "off"), ("aus", "an"): ("switch", "an", "aus"),
         ("start", "stop"): ("service", "start", "stop")}


def suggest(path):
    path = _script(path, "Script")
    if not path:
        raise ValueError("Script required")
    stem, ext = os.path.splitext(os.path.basename(path))
    name = re.sub(r"[-_]+", " ", stem).strip()
    out = {"name": (name[:1].upper() + name[1:])[:80], "warning": ""}
    try:
        with open(path, "rb") as f:
            text = f.read(65536).decode("utf-8", "replace")
    except OSError:
        return out
    if ext.lower() in (".bat", ".cmd") and re.search(r"(?im)^\s*@?pause\b", text):
        out["warning"] = "This file uses pause, which can hide the exit code. Link the underlying script if possible."
    first = ext.lower() == ".ps1" and re.search(
        r"(?i)\bparam\s*\(\s*(?:\[Parameter\([^\]]*\)\]\s*)?\[ValidateSet\(([^)]*)\)\]", text)
    if first or ext.lower() == ".sh":
        if first:
            values = {v.lower() for v in re.findall(r"""['"]([^'"]*)['"]""", first[1])}
        else:
            values = set(re.findall(r"(?m)^\s*(start|stop|on|off)\s*\)", text))
        for pair, (kind, on, off) in PAIRS.items():
            if set(pair) <= values:
                out.update(kind=kind, args=[on], stop_args=[off], stop_path=path if kind == "service" else "")
                port = re.search(r"""(?im)^\s*\$?port\s*=\s*['"]?(\d{1,5})['"]?\s*(?:#.*)?$""", text)
                if kind == "service" and port and 0 < int(port[1]) <= 65535:
                    out["port"] = int(port[1])
                break
    return out


def clean_settings(raw, current):
    s = dict(current)
    for key, value in raw.items():
        if key not in SETTINGS:
            raise ValueError(f"Unknown setting: {key}")
        if type(value) is not type(SETTINGS[key]):
            raise ValueError(f"{key}: wrong type")
        if key in LIMITS and not LIMITS[key][0] <= value <= LIMITS[key][1]:
            raise ValueError(f"{key}: expected {LIMITS[key][0]} to {LIMITS[key][1]}")
        s[key] = value
    ip = ipaddress.ip_address(s["bind"])
    if not (ip.is_private or ip.is_unspecified) or ip.is_multicast:
        raise ValueError("Choose a local or private bind address.")
    for folder in s["scan_dirs"]:
        if not isinstance(folder, str) or not os.path.isabs(folder) or folder.startswith("\\\\"):
            raise ValueError("Use absolute local paths for scan folders")
    if not all(isinstance(n, str) for n in s["networks"] + s["hosts"]):
        raise ValueError("Networks and hostnames must be strings")
    for net in s["networks"]:
        if not ipaddress.ip_network(net).is_private:
            raise ValueError(f"{net} is not a private network")
    for key in ("interpreter_ps1", "interpreter_py", "interpreter_sh"):
        if not s[key].strip():
            raise ValueError(f"Missing {key}")
    return s


class Config:
    def __init__(self, data=DATA):
        self.data = data
        self.path = data / "config.json"
        self.lock = threading.RLock()
        stored = read_json(self.path, {})
        self.settings = {**SETTINGS, **stored.get("settings", {})}
        self._entries = stored.get("entries", [])

    @property
    def entries(self):
        with self.lock:
            return copy.deepcopy(self._entries)

    def get(self, entry_id):
        return next((e for e in self.entries if e["id"] == entry_id), None)

    def _save(self, settings, entries):
        if self.path.exists():
            write_json(self.path.with_suffix(".bak.json"), read_json(self.path))
        write_json(self.path, {"settings": settings, "entries": entries})
        self.settings, self._entries = settings, entries

    def save_settings(self, settings):
        with self.lock:
            self._save(settings, self._entries)

    def put(self, raw, entry_id=None):
        with self.lock:
            entry = clean_entry(raw)
            entries = self.entries
            ids = {e["id"] for e in entries}
            services = {e["id"] for e in entries if e["kind"] == "service"}
            if entry["kind"] != "service" and any(e["requires"] == entry_id for e in entries):
                raise ValueError("Other entries depend on this service")
            if entry["requires"] and (entry["requires"] not in services or entry["requires"] == entry_id):
                raise ValueError("Required service not found")
            if entry_id:
                index = next(i for i, e in enumerate(entries) if e["id"] == entry_id)
                entries[index] = {"id": entry_id, **entry}
            else:
                name = entry["name"].lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
                base = re.sub(r"[^a-z0-9]+", "-", name).strip("-")[:40] or "skript"
                entry_id, n = base, 2
                while entry_id in ids or (self.data / "runs" / entry_id).exists():
                    entry_id, n = f"{base}-{n}", n + 1
                entries.append({"id": entry_id, **entry})
            self._save(self.settings, entries)
            return entry_id

    def delete(self, entry_id):
        with self.lock:
            entries = [e for e in self.entries if e["id"] != entry_id]
            users = [e["name"] for e in entries if e["requires"] == entry_id]
            if users:
                raise ValueError("Required by: " + ", ".join(users))
            self._save(self.settings, entries)

    def move(self, entry_id, delta):
        with self.lock:
            entries = self.entries
            i = next(i for i, e in enumerate(entries) if e["id"] == entry_id)
            j = i + delta
            while 0 <= j < len(entries) and entries[j]["kind"] != entries[i]["kind"]:
                j += delta
            if 0 <= j < len(entries):
                entries[i], entries[j] = entries[j], entries[i]
                self._save(self.settings, entries)
