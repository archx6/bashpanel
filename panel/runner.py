import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
if os.name == "nt":
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                              wintypes.DWORD, ctypes.c_void_p]


    class PidList(ctypes.Structure):
        _fields_ = [("assigned", wintypes.DWORD), ("count", wintypes.DWORD), ("pids", ctypes.c_size_t * 4096)]


    def job_pids():
        info = PidList()
        if not k32.QueryInformationJobObject(job, 3, ctypes.byref(info), ctypes.sizeof(info), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return sorted(p for p in info.pids[:info.count] if p != os.getpid())

    job = k32.CreateJobObjectW(None, None)
    if not job or not k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()):
        raise ctypes.WinError(ctypes.get_last_error())
else:
    # Adopt children left behind by a launcher, even after it calls setsid().
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0):  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "Cannot track child processes")

    def job_pids():
        with open(f"/proc/self/task/{os.getpid()}/children") as stream:
            return [int(pid) for pid in stream.read().split()]


class Log:
    def __init__(self, folder, limit, redact):
        self.folder, self.limit = folder, limit
        self.redact = [re.compile(r) for r in redact]
        self.lock, self.n = threading.Lock(), 0
        self.oem = f"cp{k32.GetOEMCP()}" if os.name == "nt" else "utf-8"
        self.file = open(self.path(0), "ab")

    def path(self, n):
        return os.path.join(self.folder, f"out.{n}.log")

    def line(self, stream, raw):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode(self.oem, "replace")
        for rule in self.redact:
            text = rule.sub(lambda m: m[0].replace(m[1], "•••") if m.re.groups and m[1] else "•••", text)
        with self.lock:
            self.file.write(f"{time.strftime('%H:%M:%S')}\t{stream}\t{text}\n".encode())
            self.file.flush()
            if self.file.tell() > self.limit // 2:
                self.file.close()
                self.n += 1
                self.file = open(self.path(self.n), "ab")
                for old in range(self.n - 1):
                    try:
                        os.remove(self.path(old))
                    except OSError:
                        pass

    def pump(self, stream, pipe):
        rest = b""
        while chunk := os.read(pipe.fileno(), 65536):
            *lines, rest = re.split(rb"\r\n|\n|\r(?!\Z)", rest + chunk)
            for raw in lines:
                self.line(stream, raw)
            if len(rest) > 65536:
                self.line(stream, rest)
                rest = b""
        if rest:
            self.line(stream, rest.rstrip(b"\r"))


def main():
    folder = sys.argv[1]
    spec = json.load(sys.stdin.buffer)
    status = {"pids": [], "exit_code": None, "main_ended": None, "ended": None, "error": None}

    def save():
        status["updated"] = time.time()
        tmp, final = os.path.join(folder, "status.tmp"), os.path.join(folder, "status.json")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(status, f)
        for _ in range(100):
            try:
                return os.replace(tmp, final)
            except PermissionError:
                time.sleep(0.02)

    log = Log(folder, spec["log_bytes"], spec["redact"])
    try:
        child = subprocess.Popen(spec["cmd"], cwd=spec["cwd"], env=spec["env"], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    except OSError as exc:
        log.line("E", f"Start failed: {exc}".encode())
        status.update(exit_code=-1, main_ended=time.time(), ended=time.time(), error=str(exc))
        return save()
    pumps = [threading.Thread(target=log.pump, args=a, daemon=True)
             for a in (("O", child.stdout), ("E", child.stderr))]
    for t in pumps:
        t.start()
    while True:
        code = child.poll()
        if os.name != "nt" and code is not None:
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                pass
        pids = job_pids()
        changed = pids != status["pids"]
        status["pids"] = pids
        if code is not None and status["main_ended"] is None:
            status.update(exit_code=code, main_ended=time.time())
            changed = True
        if code is not None and not pids:
            break
        if changed:
            save()
        time.sleep(0.2)
    for t in pumps:
        t.join(3)
    status["ended"] = time.time()
    save()


if __name__ == "__main__":
    main()
