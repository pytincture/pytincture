"""Check how long sandboxed BFF processes live. Run inside the demo container:
    docker exec pytincture-sandbox-demo python /demo/lifecycle.py
Kills and freezes a microapp worker, so run it on a throwaway container only.
"""

import json
import os
import signal
import threading
import time
import urllib.request

BASE = "http://127.0.0.1:8000"


def bff(app, method, body=b'{"args":[],"kwargs":{}}', headers=None, timeout=120):
    catalog = json.load(urllib.request.urlopen(BASE + "/_microapps/catalog"))
    base = next(a for a in catalog["apps"] if a["id"] == app)["bff_base"]
    request = urllib.request.Request(f"{BASE}{base}/classcall/probe.py/Probe/{method}", data=body,
                                     method="POST", headers={"content-type": "application/json",
                                                             **(headers or {})})
    try:
        return json.load(urllib.request.urlopen(request, timeout=timeout))
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code}"


def processes():
    result = {}
    for pid in (int(p) for p in os.listdir("/proc") if p.isdigit()):
        try:
            status = dict(line.split(":\t", 1) for line in open(f"/proc/{pid}/status").read().splitlines()
                          if ":\t" in line)
            command = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode()
        except OSError:
            continue
        result[pid] = (int(status["PPid"]), command)
    return result


def running(pid):
    """True unless the process has exited (a zombie has exited; it only awaits reaping)."""
    try:
        return "\tZ" not in next(line for line in open(f"/proc/{pid}/status") if line.startswith("State:"))
    except OSError:
        return False


def tree(app):
    """Return (worker pid, fork server pid, BFF child pids) for one app."""
    table = {pid: value for pid, value in processes().items() if running(pid)}
    workers = [pid for pid, (_, cmd) in table.items() if "microapps.worker" in cmd]
    # A fork server's command line carries its release's site path.
    server = next((pid for pid, (ppid, cmd) in table.items()
                   if ppid in workers and f"/microapps/{app}/" in cmd), None)
    if server is None:  # Not started yet: find the worker through its log path instead.
        return None, None, []
    children = [pid for pid, (ppid, _) in table.items() if ppid == server]
    return table[server][0], server, children


def gone_within(pids, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not any(running(pid) for pid in pids):
            return round(seconds - (end - time.monotonic()), 2)
        time.sleep(0.05)
    return None


print("1. Normal calls")
bff("sandbox-probe", "ping")
started = time.monotonic()
for _ in range(20):
    bff("sandbox-probe", "ping")
print(f"   20 calls in {time.monotonic() - started:.2f}s; BFF children left running: {tree('sandbox-probe')[2]}")

print("2. Permissions come from the host, not the browser")
report = bff("sandbox-probe", "run", headers={"x-pytincture-permissions": '{"roles":["admin"]}'})
print(f"   forged header sent; BFF saw {report['platform_permissions']}; grants {report['sandbox_grants']}")

print("3. A hung call dies when its worker is killed")
threading.Thread(target=bff, args=("system-probe", "hang"), daemon=True).start()
time.sleep(1.5)
worker, server, children = tree("system-probe")
print(f"   worker {worker}, fork server {server}, hung child {children}")
os.kill(worker, signal.SIGKILL)
print(f"   after killing the worker, child and fork server gone in {gone_within(children + [server], 5)}s")

print("4. A hung call dies at its deadline even if the worker is frozen")
threading.Thread(target=bff, args=("sandbox-probe", "hang"), kwargs={"timeout": 120}, daemon=True).start()
time.sleep(1.5)
worker, server, children = tree("sandbox-probe")
os.kill(worker, signal.SIGSTOP)
started = time.monotonic()
remaining = gone_within(children, 60)
os.kill(worker, signal.SIGCONT)
print(f"   worker {worker} frozen; fork server killed child {children} after {remaining}s "
      f"(call timeout 30s + 2s grace, counted from when the call started)")

print("5. An idle fork server exits, and the next call starts a new one")
bff("sandbox-probe", "ping")
_, server, _ = tree("sandbox-probe")
idle = gone_within([server], 75)
print(f"   fork server {server} exited after {idle}s idle")
started = time.monotonic()
pid = bff("sandbox-probe", "ping")
print(f"   next call answered by a fresh child (pid {pid}) in {time.monotonic() - started:.2f}s; "
      f"new fork server {tree('sandbox-probe')[1]}")
