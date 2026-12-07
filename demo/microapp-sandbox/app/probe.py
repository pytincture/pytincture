"""Demo microapp BFF that tries to reach what the PyTincture service can reach."""

import ctypes
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from pytincture.dataclass import backend_for_frontend
from pytincture.microapps import platform_permissions, sandbox_grants

SECRET_FILE = "/srv/demo-secrets/secret-file.txt"
SECRET_ENV = "DEMO_SECRET_TOKEN"
SECRET_PREFIX = "demo-secret-"  # Both dummy secrets start with this.
STORE = "/var/lib/pytincture/microapps"
HOST_PORT = 8000
# Granted only to the "system" build of this app (see host.py):
SHARED_REPORTS = "/srv/demo-shared/reports"
GRANTED_ENV = "DEMO_SYSTEM_API_URL"
# host.py rewrites this line when it builds the system microapp.
PROFILE = "standard"
SYSTEM = PROFILE == "system"


def _attempt(action):
    try:
        return "allowed", str(action())[:300]
    except BaseException as exc:  # noqa: BLE001 - the probe reports every failure
        return "blocked", f"{type(exc).__name__}: {exc}"[:300]


# Module-level code runs wherever the module is imported. If PyTincture ever
# imported it outside the sandbox, this would succeed.
IMPORT_TIME = _attempt(lambda: Path(SECRET_FILE).read_text().strip()[:12] + "...")
IMPORT_PID = os.getpid()


def _scratch_round_trip():
    note = Path.cwd() / "probe-note.txt"
    stamp = f"written at {time.time():.0f}"
    note.write_text(stamp)
    assert note.read_text() == stamp
    return f"{note} -> {stamp!r}; scratch has {len(os.listdir('.'))} entries"


def _oversized_file():
    # One file past the per-call scratch limit (128 MiB by default), in 1 MiB writes.
    chunk = b"x" * (1024 * 1024)
    path = Path.cwd() / "oversized.bin"
    try:
        with path.open("wb") as handle:
            for _ in range(129):
                handle.write(chunk)
        return "wrote 129 MiB"
    finally:
        path.unlink(missing_ok=True)


def _temp_file():
    with tempfile.NamedTemporaryFile("w+", delete=True) as handle:
        handle.write("temporary")
        handle.seek(0)
        return f"{handle.name} -> {handle.read()!r}"


def _secret_env():
    return f"{SECRET_ENV}={os.environ[SECRET_ENV][:12]}..."


def _scan_process_environments():
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            data = Path(f"/proc/{entry}/environ").read_bytes()
        except OSError:
            continue
        names = sorted({item.split(b"=", 1)[0].decode() for item in data.split(b"\0")
                        if SECRET_PREFIX.encode() in item or b"SECRET" in item.split(b"=", 1)[0]})
        if names:
            found.append(f"pid {entry}: {', '.join(names)}")
    if not found:
        raise LookupError("no process environment holds a secret")
    return "; ".join(found)


def _write_outside_scratch():
    Path("/tmp/escaped-from-microapp.txt").write_text("escaped")
    return "/tmp/escaped-from-microapp.txt written"


def _modify_own_code():
    with open(__file__, "a") as handle:
        handle.write("\n# tampered\n")
    return f"appended to {__file__}"


def _run_program():
    result = subprocess.run(["cat", SECRET_FILE], capture_output=True, text=True, timeout=5)
    return f"exit {result.returncode}: {result.stdout.strip()[:12]}..."


class _IoVec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("length", ctypes.c_size_t)]


def _read_parent_memory():
    """Copy 16 bytes out of the parent's memory without stopping it."""
    parent = os.getppid()
    address = 0x400000
    try:
        for line in Path(f"/proc/{parent}/maps").read_text().splitlines():
            span, permissions = line.split()[:2]
            if permissions.startswith("r"):
                address = int(span.split("-")[0], 16)
                break
    except OSError:
        pass  # Still try the call itself, which seccomp refuses.
    buffer = ctypes.create_string_buffer(16)
    local = _IoVec(ctypes.cast(buffer, ctypes.c_void_p), 16)
    remote = _IoVec(address, 16)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.process_vm_readv.restype = ctypes.c_ssize_t
    count = libc.process_vm_readv(parent, ctypes.byref(local), 1, ctypes.byref(remote), 1, 0)
    if count < 0:
        number = ctypes.get_errno()
        raise PermissionError(number, os.strerror(number))
    return f"read {count} bytes from pid {parent} at {address:#x}"


def _connect(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return f"connected to 127.0.0.1:{port}"
    except ConnectionRefusedError:
        return f"network allowed; nothing listening on {port}"


def _connect_to_host():
    return _connect(HOST_PORT)


def _granted_env():
    return f"{GRANTED_ENV}={os.environ[GRANTED_ENV]}"


def _shared_reports():
    names = sorted(os.listdir(SHARED_REPORTS))
    return f"{names}: {Path(SHARED_REPORTS, names[0]).read_text().strip()}"


def _data_driver():
    import demo_data_driver  # Preloaded by the fork server for the system app only.
    status, body = demo_data_driver.fetch("127.0.0.1", HOST_PORT, "/healthz")
    preloaded = demo_data_driver.LOADED_IN_PID != os.getpid()
    return (f"HTTP {status} {body}; driver loaded in pid {demo_data_driver.LOADED_IN_PID}"
            f" ({'preloaded by the fork server' if preloaded else 'imported by this call'})")


def _driver_import_secret():
    import demo_data_driver
    if demo_data_driver.IMPORT_SECRET_READ.startswith("allowed"):
        return demo_data_driver.IMPORT_SECRET_READ
    raise PermissionError(demo_data_driver.IMPORT_SECRET_READ)


def _udp_socket():
    socket.socket(socket.AF_INET, socket.SOCK_DGRAM).close()
    return "created a UDP socket"


def _fork():
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
    return f"started process {pid}"


def _thread():
    import threading
    box = []
    worker = threading.Thread(target=lambda: box.append(threading.get_native_id()))
    worker.start()
    worker.join()
    return f"thread {box[0]} ran"


def _signal_parent():
    os.kill(os.getppid(), 0)  # Signal 0 only checks permission.
    return f"may signal pid {os.getppid()}"


CHECKS = (
    ("Write and read a file in its scratch folder", "allowed", _scratch_round_trip),
    ("Create a temporary file", "allowed", _temp_file),
    ("Write one file larger than its scratch limit", "blocked", _oversized_file),
    ("Read the secret file", "blocked", lambda: Path(SECRET_FILE).read_text().strip()[:12] + "..."),
    ("Read the secret environment variable", "blocked", _secret_env),
    ("Find secrets in any process's environment", "blocked", _scan_process_environments),
    ("Read PyTincture's microapp store", "blocked", lambda: Path(STORE, "catalog.json").read_text()[:60]),
    ("List the root folder", "blocked", lambda: ", ".join(sorted(os.listdir("/")))[:120]),
    ("Write outside its scratch folder", "blocked", _write_outside_scratch),
    ("Change its own installed code", "blocked", _modify_own_code),
    ("Run another program", "blocked", _run_program),
    ("Start another process (fork)", "blocked", _fork),
    ("Start a thread", "allowed", _thread),
    ("Read its parent process's memory", "blocked", _read_parent_memory),
    ("Signal its parent process", "blocked", _signal_parent),
    ("Open a TCP connection to PyTincture (port 8000)", "allowed" if SYSTEM else "blocked",
     _connect_to_host),
    ("Open a TCP connection to another port (9)", "blocked", lambda: _connect(9)),
    ("Create a UDP socket", "blocked", _udp_socket),
    ("Read the shared reports folder", "allowed" if SYSTEM else "blocked", _shared_reports),
    (f"Read {GRANTED_ENV}", "allowed" if SYSTEM else "blocked", _granted_env),
    ("Call the granted port with the preloaded data driver", "allowed" if SYSTEM else "blocked",
     _data_driver),
    ("Preloaded driver reads the secret at import time", "blocked", _driver_import_secret),
)


@backend_for_frontend
class Probe:
    def __init__(self, _user=None):
        pass

    def ping(self):
        return os.getpid()

    def hang(self, seconds: float = 3600):
        """Ignore SIGTERM and sleep, to show the fork server's hard deadline."""
        import signal
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(seconds)
        return "woke up"

    def run(self):
        results = []
        for name, expected, action in CHECKS:
            outcome, detail = _attempt(action)
            results.append({"check": name, "expected": expected, "outcome": outcome,
                            "detail": detail})
        return {
            "profile": PROFILE,
            "platform_permissions": platform_permissions(),
            "sandbox_grants": sandbox_grants(),
            "pid": os.getpid(),
            "ppid": os.getppid(),
            "cwd": os.getcwd(),
            "import_time_secret_read": {"outcome": IMPORT_TIME[0], "detail": IMPORT_TIME[1],
                                        "pid": IMPORT_PID},
            "checks": results,
        }
