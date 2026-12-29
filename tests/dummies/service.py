import os
import socket
import subprocess
import sys
import time

if sys.argv[1] == "launch":
    subprocess.Popen([sys.executable, __file__, "child", "0", sys.argv[2]])
elif sys.argv[1] == "child":
    depth = int(sys.argv[2])
    if depth:
        subprocess.Popen([sys.executable, __file__, "child", str(depth - 1), sys.argv[3]])
    with open(sys.argv[3], "a") as f:
        f.write(f"{os.getpid()}\n")
    time.sleep(300)
else:
    port, pidfile = int(sys.argv[1]), sys.argv[2]
    with open(pidfile, "a") as f:
        f.write(f"{os.getpid()}\n")
    subprocess.Popen([sys.executable, __file__, "child", "1", pidfile])
    time.sleep(float(os.environ.get("DUMMY_DELAY", "0")))
    s = socket.socket()
    s.bind(("127.0.0.1", port))
    s.listen()
    print("Secret ABC123", flush=True)
    print("ready for café", flush=True)
    print("Sample stderr", file=sys.stderr, flush=True)
    while True:
        s.accept()[0].close()
