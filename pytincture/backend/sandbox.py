"""Experimental Linux sandbox for BFF code: a fork server, Landlock and seccomp.

Spike for evaluating whether microapp BFF code can be confined without a
separate container. Not a supported API.

The fork server is exec'd with a minimal environment and never receives
Pytincture configuration, so the children it forks hold no secrets in memory.
Each child confines itself before the BFF module is imported:

* Landlock: read-only access to the Python and release code paths, read-write
  access to one scratch directory, no TCP, and no signals or abstract Unix
  sockets outside its own domain.
* seccomp: no exec, ptrace, cross-process memory access, namespaces, mounts,
  keyrings, BPF or io_uring, and no non-Unix sockets.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import fcntl
import functools
import json
import os
import pickle
import resource
import secrets
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import re
import threading
import time
from dataclasses import dataclass
from multiprocessing.connection import Connection
from pathlib import Path


_STREAM_DEADLINE_GRACE_SECONDS = 5.0


class SandboxUnavailable(RuntimeError):
    """The kernel or libraries cannot provide the requested confinement."""


@dataclass(frozen=True)
class SandboxPolicy:
    """Operator-granted access for one release, for system microapps.

    Grants come from the deployment when it installs a release, never from the
    microapp's own wheel. Everything not granted stays blocked.
    """

    read_paths: tuple = ()
    write_paths: tuple = ()
    environment: tuple = ()  # Variable names copied from the worker's environment.
    tcp_connect_ports: tuple = ()
    # Modules the fork server imports once, already confined, so every call
    # starts with them loaded (for example a database driver).
    preload: tuple = ()

    def __post_init__(self):
        def paths(values):
            result = []
            for value in values:
                if not isinstance(value, str) or not os.path.isabs(value):
                    raise ValueError(f"sandbox paths must be absolute: {value!r}")
                normalized = os.path.normpath(value)
                if normalized == "/" or ".." in Path(value).parts:
                    raise ValueError(f"sandbox path is too broad or not normalized: {value!r}")
                result.append(normalized)
            return tuple(sorted(set(result)))

        names = tuple(sorted(set(self.environment)))
        if not all(isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                   for name in names):
            raise ValueError("sandbox environment grants must be variable names")
        ports = tuple(sorted(set(self.tcp_connect_ports)))
        if not all(type(port) is int and 1 <= port <= 65535 for port in ports):
            raise ValueError("sandbox TCP ports must be integers from 1 to 65535")
        object.__setattr__(self, "read_paths", paths(self.read_paths))
        object.__setattr__(self, "write_paths", paths(self.write_paths))
        object.__setattr__(self, "environment", names)
        object.__setattr__(self, "tcp_connect_ports", ports)
        modules = tuple(dict.fromkeys(self.preload))
        if not all(isinstance(name, str) and re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", name)
                   for name in modules):
            raise ValueError("sandbox preload entries must be module names")
        object.__setattr__(self, "preload", modules)

    @classmethod
    def from_value(cls, value) -> "SandboxPolicy":
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            value = json.loads(value)
        if not isinstance(value, dict):
            raise ValueError("a sandbox policy must be an object")
        try:
            return cls(**value)
        except TypeError as exc:
            raise ValueError(f"unknown sandbox policy setting: {exc}") from None

    def to_dict(self) -> dict:
        return {"read_paths": list(self.read_paths), "write_paths": list(self.write_paths),
                "environment": list(self.environment),
                "tcp_connect_ports": list(self.tcp_connect_ports),
                "preload": list(self.preload)}


# --------------------------------------------------------------------------
# Landlock (syscall numbers are shared by every architecture that has it)

_LANDLOCK_CREATE_RULESET = 444
_LANDLOCK_ADD_RULE = 445
_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

_FS = {name: 1 << index for index, name in enumerate((
    "EXECUTE", "WRITE_FILE", "READ_FILE", "READ_DIR", "REMOVE_DIR", "REMOVE_FILE",
    "MAKE_CHAR", "MAKE_DIR", "MAKE_REG", "MAKE_SOCK", "MAKE_FIFO", "MAKE_BLOCK",
    "MAKE_SYM", "REFER", "TRUNCATE", "IOCTL_DEV",
))}
_FILE_ONLY = (_FS["EXECUTE"] | _FS["WRITE_FILE"] | _FS["READ_FILE"]
              | _FS["TRUNCATE"] | _FS["IOCTL_DEV"])
READ = _FS["READ_FILE"] | _FS["READ_DIR"]
WRITE = (READ | _FS["WRITE_FILE"] | _FS["REMOVE_DIR"] | _FS["REMOVE_FILE"]
         | _FS["MAKE_DIR"] | _FS["MAKE_REG"] | _FS["REFER"] | _FS["TRUNCATE"])
DEVICE = _FS["READ_FILE"] | _FS["WRITE_FILE"]


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64),
                ("handled_access_net", ctypes.c_uint64),
                ("scoped", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


class _NetPortAttr(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("port", ctypes.c_uint64)]


_LANDLOCK_RULE_NET_PORT = 2
_NET_CONNECT_TCP = 1 << 1


def _libc():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc


def _check(result, what):
    if result < 0:
        number = ctypes.get_errno()
        raise SandboxUnavailable(f"{what} failed: {os.strerror(number)}")
    return result


def landlock_abi() -> int:
    """Return the kernel's Landlock ABI version, or 0 when unavailable."""
    result = _libc().syscall(ctypes.c_long(_LANDLOCK_CREATE_RULESET), None,
                             ctypes.c_size_t(0),
                             ctypes.c_uint32(_LANDLOCK_CREATE_RULESET_VERSION))
    return max(int(result), 0)


def _handled_fs(abi: int) -> int:
    handled = (1 << 13) - 1
    if abi >= 2:
        handled |= _FS["REFER"]
    if abi >= 3:
        handled |= _FS["TRUNCATE"]
    if abi >= 5:
        handled |= _FS["IOCTL_DEV"]
    return handled


def apply_landlock(rules, *, tcp_connect_ports=()) -> int:
    """Allow only ``rules`` ((path, rights) pairs) and the given TCP ports.

    All other TCP, and signals or abstract sockets outside the sandbox, are denied.
    """
    libc = _libc()
    abi = landlock_abi()
    if abi < 1:
        raise SandboxUnavailable("Landlock is not available in this kernel")
    if tcp_connect_ports and abi < 4:
        # Without network rules, a port grant would open every TCP port.
        raise SandboxUnavailable("TCP port grants need Landlock ABI 4 (Linux 6.7)")
    handled = _handled_fs(abi)
    attr = _RulesetAttr(handled, 0b11 if abi >= 4 else 0, 0b11 if abi >= 6 else 0)
    size = 24 if abi >= 6 else 16 if abi >= 4 else 8
    ruleset = _check(libc.syscall(ctypes.c_long(_LANDLOCK_CREATE_RULESET),
                                  ctypes.byref(attr), ctypes.c_size_t(size),
                                  ctypes.c_uint32(0)), "landlock_create_ruleset")
    try:
        for path, rights in rules:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                allowed = rights & handled
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    allowed &= _FILE_ONLY
                rule = _PathBeneathAttr(allowed, fd)
                _check(libc.syscall(ctypes.c_long(_LANDLOCK_ADD_RULE), ctypes.c_int(ruleset),
                                    ctypes.c_int(_LANDLOCK_RULE_PATH_BENEATH),
                                    ctypes.byref(rule), ctypes.c_uint32(0)),
                       f"landlock_add_rule({path})")
            finally:
                os.close(fd)
        for port in tcp_connect_ports:
            rule = _NetPortAttr(_NET_CONNECT_TCP, port)
            _check(libc.syscall(ctypes.c_long(_LANDLOCK_ADD_RULE), ctypes.c_int(ruleset),
                                ctypes.c_int(_LANDLOCK_RULE_NET_PORT),
                                ctypes.byref(rule), ctypes.c_uint32(0)),
                   f"landlock_add_rule(tcp port {port})")
        _check(libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "PR_SET_NO_NEW_PRIVS")
        _check(libc.syscall(ctypes.c_long(_LANDLOCK_RESTRICT_SELF), ctypes.c_int(ruleset),
                            ctypes.c_uint32(0)), "landlock_restrict_self")
    finally:
        os.close(ruleset)
    return abi


# --------------------------------------------------------------------------
# seccomp, through libseccomp so syscall numbers resolve per architecture

_SCMP_ACT_ALLOW = 0x7FFF0000
_SCMP_CMP_NE = 1
_SCMP_CMP_GE = 5
_SCMP_CMP_EQ = 4
_SCMP_CMP_MASKED_EQ = 7
_NON_STREAM_TYPES = (2, 3, 4, 5, 10)  # DGRAM, RAW, RDM, SEQPACKET, PACKET

DENIED_SYSCALLS = (
    # Starting other programs; Landlock also withholds EXECUTE everywhere.
    "execve", "execveat",
    # Reading or controlling other processes.
    "ptrace", "process_vm_readv", "process_vm_writev", "pidfd_getfd", "kcmp",
    "process_madvise",
    # Namespaces, mounts and root changes.
    "unshare", "setns", "mount", "umount2", "pivot_root", "chroot", "move_mount",
    "open_tree", "fsopen", "fsconfig", "fsmount", "fspick", "mount_setattr",
    # Kernel attack surface ordinary BFF code does not need.
    "bpf", "perf_event_open", "userfaultfd", "io_uring_setup", "io_uring_enter",
    "io_uring_register", "keyctl", "add_key", "request_key", "open_by_handle_at",
    "name_to_handle_at", "personality", "fanotify_init",
    # Host administration.
    "kexec_load", "kexec_file_load", "init_module", "finit_module", "delete_module",
    "reboot", "swapon", "swapoff", "acct", "quotactl", "syslog", "sethostname",
    "setdomainname", "settimeofday", "clock_settime", "clock_adjtime", "adjtimex",
    "iopl", "ioperm",
)
_PR_SET_PDEATHSIG = 1
_CLONE_THREAD = 0x00010000
_CLONE_NAMESPACES = (0x00000080, 0x00020000, 0x02000000, 0x04000000, 0x08000000,
                     0x10000000, 0x20000000, 0x40000000)


class _ArgCmp(ctypes.Structure):
    _fields_ = [("arg", ctypes.c_uint), ("op", ctypes.c_int),
                ("datum_a", ctypes.c_uint64), ("datum_b", ctypes.c_uint64)]


def _errno_action(number: int) -> int:
    return 0x00050000 | (number & 0xFFFF)


@functools.lru_cache(maxsize=1)
def _seccomp_library():
    """Load libseccomp once, before Landlock removes access to /usr/lib."""
    name = ctypes.util.find_library("seccomp") or "libseccomp.so.2"
    try:
        lib = ctypes.CDLL(name, use_errno=True)
    except OSError as exc:
        raise SandboxUnavailable("libseccomp is not installed") from exc
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add_array.restype = ctypes.c_int
    lib.seccomp_rule_add_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int,
                                           ctypes.c_uint, ctypes.c_void_p]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    return lib


def apply_seccomp(*, allow_tcp: bool = False) -> int:
    """Load the deny-list filter; returns the number of rules added.

    ``allow_tcp`` permits IPv4 and IPv6 stream sockets for granted TCP ports;
    Landlock still decides which ports they may connect to.
    """
    lib = _seccomp_library()
    context = lib.seccomp_init(_SCMP_ACT_ALLOW)
    if not context:
        raise SandboxUnavailable("seccomp_init failed")
    added = 0

    def rule(action, syscall_name, *comparisons):
        nonlocal added
        number = lib.seccomp_syscall_resolve_name(syscall_name.encode())
        if number < 0:  # Not present on this architecture.
            return
        array = (_ArgCmp * len(comparisons))(*comparisons) if comparisons else None
        result = lib.seccomp_rule_add_array(context, action, number, len(comparisons), array)
        if result < 0:
            raise SandboxUnavailable(f"seccomp rule for {syscall_name} failed: {os.strerror(-result)}")
        added += 1

    try:
        for syscall_name in DENIED_SYSCALLS:
            rule(_errno_action(errno.EPERM), syscall_name)
        # glibc falls back to clone() when clone3() is unavailable, and clone()
        # flags can be inspected (clone3 passes them in memory).
        rule(_errno_action(errno.ENOSYS), "clone3")
        # Children are killed when the fork server exits; app code can't undo that.
        rule(_errno_action(errno.EPERM), "prctl", _ArgCmp(0, _SCMP_CMP_EQ, _PR_SET_PDEATHSIG, 0))
        for flag in _CLONE_NAMESPACES:
            rule(_errno_action(errno.EPERM), "clone", _ArgCmp(0, _SCMP_CMP_MASKED_EQ, flag, flag))
        # Threads only: a clone without CLONE_THREAD is a new process (fork,
        # vfork, posix_spawn). Refusing them stops fork bombs, and stops
        # processes outliving their call (only the direct child dies with the
        # fork server). EPERM rather than EAGAIN, so callers don't retry.
        rule(_errno_action(errno.EPERM), "clone", _ArgCmp(0, _SCMP_CMP_MASKED_EQ, _CLONE_THREAD, 0))
        for syscall_name in ("fork", "vfork"):  # Absent on some architectures.
            rule(_errno_action(errno.EPERM), syscall_name)
        if not allow_tcp:
            # Unix socket pairs keep asyncio working; every network family is refused.
            rule(_errno_action(errno.EACCES), "socket", _ArgCmp(0, _SCMP_CMP_NE, socket.AF_UNIX, 0))
        else:
            allowed = {socket.AF_UNIX, socket.AF_INET, socket.AF_INET6}
            for family in range(64):
                if family not in allowed:
                    rule(_errno_action(errno.EACCES), "socket", _ArgCmp(0, _SCMP_CMP_EQ, family, 0))
            rule(_errno_action(errno.EACCES), "socket", _ArgCmp(0, _SCMP_CMP_GE, 64, 0))
            for family in (socket.AF_INET, socket.AF_INET6):
                for kind in _NON_STREAM_TYPES:  # TCP only: no UDP, raw or packet sockets.
                    rule(_errno_action(errno.EACCES), "socket",
                         _ArgCmp(0, _SCMP_CMP_EQ, family, 0),
                         _ArgCmp(1, _SCMP_CMP_MASKED_EQ, 0xF, kind))
        result = lib.seccomp_load(context)
        if result < 0:
            raise SandboxUnavailable(f"seccomp_load failed: {os.strerror(-result)}")
    finally:
        lib.seccomp_release(context)
    return added


# --------------------------------------------------------------------------
# Fork server (runs in its own exec'd process)

_MINIMAL_ENVIRONMENT = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
_DEVICES = ("/dev/null", "/dev/zero", "/dev/urandom", "/dev/random")
# Shared libraries and the loader cache, so native extensions still import.
_SYSTEM_READ = ("/usr/lib", "/usr/lib64", "/lib", "/lib64", "/usr/local/lib",
                "/etc/ld.so.cache", "/etc/localtime", "/usr/share/zoneinfo")
# Name resolution files, readable only when a release is granted TCP ports.
_NETWORK_READ = ("/etc/hosts", "/etc/resolv.conf", "/etc/nsswitch.conf", "/etc/gai.conf",
                 "/etc/ssl", "/etc/pki", "/usr/share/ca-certificates")
_REQUEST_LIMIT = 256 * 1024 * 1024
# The fork server kills a child this long after its call's own deadline, even
# if the worker that asked for it has hung or died.
_DEADLINE_GRACE_SECONDS = 2.0
# An idle fork server exits; the worker starts a new one on the next call.
IDLE_SECONDS = 60.0


def _rules(config: dict, policy: SandboxPolicy, writable: str) -> list:
    """The Landlock rules of a fork server (writable: the scratch root) or a
    child (writable: only its own call folder)."""
    rules = [(path, READ) for path in (*_SYSTEM_READ, *config["read_paths"])]
    rules.append((writable, WRITE))
    rules.extend((path, DEVICE) for path in _DEVICES)
    rules.extend((path, READ) for path in policy.read_paths)
    rules.extend((path, WRITE) for path in policy.write_paths)
    if policy.tcp_connect_ports:
        rules.extend((path, READ) for path in _NETWORK_READ)
    return rules


# Per-call scratch folders: <scratch>/calls/<server>/<call>/. Each fork server
# holds an exclusive lock on its own <server>/.lock while it runs, so a new
# server deletes only folders whose server is gone, even when several servers
# (or several Pytincture workers) share one scratch root.
_CALLS = "calls"
_LOCK = ".lock"
# A server folder with no lock file yet may be one being created right now.
_UNLOCKED_GRACE_SECONDS = 60.0
# Per-call scratch limits (BFF_SANDBOX_SCRATCH_MAX_BYTES / _MAX_FILES).
SCRATCH_MAX_BYTES = 128 * 1024 * 1024
SCRATCH_MAX_FILES = 10_000
# How often the fork server measures each running call's folder.
_SCRATCH_SCAN_SECONDS = 0.2


def _scratch_use(folder: Path, max_bytes: int, max_files: int) -> tuple[int, int]:
    """Disk bytes and entries under ``folder``, stopping once either is over its limit.

    Counts allocated blocks, so sparse files count what they really use. Never
    follows symlinks. A folder the child made unreadable is opened up first.
    """
    used = entries = 0
    pending = [str(folder)]
    while pending:
        current = pending.pop()
        try:
            listing = os.scandir(current)
        except PermissionError:
            try:
                os.chmod(current, 0o700)
                listing = os.scandir(current)
            except OSError:
                continue
        except OSError:
            continue
        with listing:
            for entry in listing:
                entries += 1
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                used += info.st_blocks * 512
                if stat.S_ISDIR(info.st_mode):
                    pending.append(entry.path)
                if used > max_bytes or entries > max_files:
                    return used, entries
    return used, entries


def _remove_tree(path) -> None:
    """Delete a folder a child wrote, even entries it made unwritable. Never follows symlinks."""
    retried = set()

    def retry(function, target, _exc):
        if target in retried:
            return
        retried.add(target)
        for each in (os.path.dirname(target), target):
            try:
                if not os.path.islink(each):
                    os.chmod(each, 0o700)
            except OSError:
                pass
        try:
            if os.path.isdir(target) and not os.path.islink(target):
                shutil.rmtree(target, onexc=retry)
            else:
                os.unlink(target)
        except OSError:
            pass

    shutil.rmtree(path, onexc=retry)


def _claim_server_folder(scratch: Path) -> tuple[Path, int]:
    """Create and lock this server's folder, and delete folders of dead servers."""
    calls = scratch / _CALLS
    calls.mkdir(parents=True, exist_ok=True)
    mine = calls / f"{os.getpid()}-{secrets.token_hex(4)}"
    mine.mkdir()
    lock = os.open(mine / _LOCK, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for entry in calls.iterdir():
        if entry == mine or entry.is_symlink() or not entry.is_dir():
            continue
        try:
            other = os.open(entry / _LOCK, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
        except FileNotFoundError:
            try:
                if time.time() - entry.stat().st_mtime > _UNLOCKED_GRACE_SECONDS:
                    _remove_tree(entry)
            except OSError:
                pass
            continue
        except OSError:
            continue
        try:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(other)
            continue  # Its server is alive.
        try:
            _remove_tree(entry)
        finally:
            os.close(other)
    return mine, lock


def _child(fd: int, config: dict, server_pid: int, call_folder: str) -> None:
    # Die with the fork server (which exits when its worker does).
    _libc().prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    if os.getppid() != server_pid:
        os._exit(1)
    connection = Connection(fd)
    connection.send_bytes(struct.pack("!Q", os.getpid()))
    # The request comes from the trusted Pytincture worker; no app code has run yet.
    invocation, options = pickle.loads(connection.recv_bytes(_REQUEST_LIMIT))
    null = os.open("/dev/null", os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(null, 1)
    os.close(null)
    keep = sorted({0, 1, 2, fd})
    for low, high in zip(keep, keep[1:] + [os.sysconf("SC_OPEN_MAX")]):
        os.closerange(low + 1, high)
    scratch = Path(call_folder)
    os.chdir(scratch)
    # One file can't exceed the call's whole allowance. CPython ignores
    # SIGXFSZ, so an oversized write raises OSError (EFBIG) in app code.
    limit = int(config.get("scratch_max_bytes", SCRATCH_MAX_BYTES))
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    policy = SandboxPolicy.from_value(config["policy"])
    # The fork server is already confined; this adds the child's own layer,
    # which may write only to this call's folder.
    apply_landlock(_rules(config, policy, call_folder), tcp_connect_ports=policy.tcp_connect_ports)
    apply_seccomp(allow_tcp=bool(policy.tcp_connect_ports))
    os.environ.clear()
    from pytincture.backend.platform_context import SANDBOX_GRANTS_ENV

    os.environ.update({**_MINIMAL_ENVIRONMENT, **config["environment"], "HOME": str(scratch),
                       "TMPDIR": str(scratch / "tmp"),
                       SANDBOX_GRANTS_ENV: json.dumps(policy.to_dict())})
    import tempfile
    tempfile.tempdir = None
    from pytincture.backend.execution import _isolated_worker
    _isolated_worker(connection, invocation, **options)


def serve(control_fd: int) -> None:
    """Fork one confined child per request received on ``control_fd``.

    Kills each child shortly after its deadline, and exits when the worker
    closes the control socket or after ``idle_seconds`` with nothing running.
    """
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)  # The kernel reaps children.
    control = socket.socket(fileno=control_fd)
    config = json.loads(control.recv(1 << 20))
    idle_seconds = float(config.get("idle_seconds", IDLE_SECONDS))
    policy = SandboxPolicy.from_value(config["policy"])
    # Framework code children need, and libseccomp, which Landlock would hide.
    import pytincture.backend.execution  # noqa: F401
    import pytincture.backend.platform_context  # noqa: F401
    import pytincture.dataclass  # noqa: F401
    import asyncio  # noqa: F401
    import tempfile  # noqa: F401
    _seccomp_library()
    _libc()
    # Confine the fork server itself before it imports anything the platform
    # asked for, so a preloaded library's import-time code is confined too.
    Path(config["scratch"]).mkdir(parents=True, exist_ok=True)
    server_folder, _lock = _claim_server_folder(Path(config["scratch"]))
    apply_landlock(_rules(config, policy, config["scratch"]),
                   tcp_connect_ports=policy.tcp_connect_ports)
    import importlib
    # Release code becomes importable only now that this process is confined,
    # so a release module named like a host module can't run unconfined.
    sys.path[:0] = config.get("import_paths", [])
    importlib.invalidate_caches()
    for module in policy.preload:
        importlib.import_module(module)
    server_pid = os.getpid()
    children: dict[int, float] = {}  # pidfd -> kill deadline (monotonic)
    folders: dict[int, Path] = {}  # pidfd -> that call's scratch folder
    # The lock descriptor stays open (and the folder ours) until this process exits.
    try:
        _serve_loop(control, config, server_pid, server_folder, children, folders, idle_seconds)
    finally:
        _remove_tree(server_folder)


def _over_scratch_limit(folder: Path, max_bytes: int, max_files: int):
    used, entries = _scratch_use(folder, max_bytes, max_files)
    if used > max_bytes:
        return "BFF_SANDBOX_SCRATCH_MAX_BYTES", max_bytes, used
    if entries > max_files:
        return "BFF_SANDBOX_SCRATCH_MAX_FILES", max_files, entries
    return None


def _serve_loop(control, config, server_pid, server_folder, children, folders, idle_seconds):
    calls = 0
    last_active = time.monotonic()
    max_bytes = int(config.get("scratch_max_bytes", SCRATCH_MAX_BYTES))
    max_files = int(config.get("scratch_max_files", SCRATCH_MAX_FILES))
    next_scan = time.monotonic()
    while True:
        now = time.monotonic()
        if now >= next_scan:
            next_scan = now + _SCRATCH_SCAN_SECONDS
            for pidfd, folder in list(folders.items()):
                if children.get(pidfd) == float("inf"):
                    continue  # Already killed; waiting for it to exit.
                over = _over_scratch_limit(folder, max_bytes, max_files)
                if over is None:
                    continue
                try:
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                children[pidfd] = float("inf")
                setting, limit, observed = over
                print(json.dumps({"event": "sandbox.scratch.limit_exceeded", "setting": setting,
                                  "limit": limit, "observed": observed,
                                  "folder": folder.name}), file=sys.stderr, flush=True)
        for pidfd, deadline in list(children.items()):
            if now >= deadline:
                try:
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                children[pidfd] = float("inf")  # Wait for its exit notification.
        pending = [deadline for deadline in children.values() if deadline != float("inf")]
        if pending:
            # Wake for the next deadline, or the next scratch measurement.
            timeout = max(0.0, min(min(pending), next_scan) - now)
        elif children:
            timeout = None
        else:
            timeout = idle_seconds - (now - last_active)
            if timeout <= 0:
                return  # Idle. In-flight requests see EOF and the worker retries.
        ready, _, _ = select.select([control, *children], [], [], timeout)
        for pidfd in ready:
            if pidfd is not control and pidfd in children:
                os.close(pidfd)
                del children[pidfd]
                _remove_tree(folders.pop(pidfd))
                last_active = time.monotonic()
        if control not in ready:
            continue
        try:
            message, fds, _flags, _address = socket.recv_fds(control, 4096, 1)
        except InterruptedError:
            continue
        if not fds:
            return  # The worker closed the control socket; children die with us.
        deadline = time.monotonic() + float(json.loads(message)["deadline"]) + _DEADLINE_GRACE_SECONDS
        calls += 1
        folder = server_folder / str(calls)
        (folder / "tmp").mkdir(parents=True)
        pid = os.fork()
        if pid == 0:
            status = 0
            try:
                control.close()
                _child(fds[0], config, server_pid, str(folder))
            except BaseException:  # noqa: BLE001 - never return into the server loop
                # Setup failures are framework errors; app errors are caught
                # inside _isolated_worker and never reach this point.
                import traceback
                traceback.print_exc()
                status = 1
            finally:
                os._exit(status)
        os.close(fds[0])
        try:
            pidfd = os.pidfd_open(pid)
        except ProcessLookupError:
            _remove_tree(folder)  # Already finished.
        else:
            children[pidfd] = deadline
            folders[pidfd] = folder
        last_active = time.monotonic()


# --------------------------------------------------------------------------
# Worker side


class SandboxChild:
    """Process handle matching what the isolated executor's cleanup expects."""

    def __init__(self, pid: int):
        self.pid = pid
        try:
            self._pidfd = os.pidfd_open(pid)
        except ProcessLookupError:
            self._pidfd = None

    def is_alive(self) -> bool:
        if self._pidfd is None:
            return False
        return not select.select([self._pidfd], [], [], 0)[0]

    def join(self, timeout=None) -> None:
        if self._pidfd is not None:
            select.select([self._pidfd], [], [], timeout)

    def _signal(self, number):
        if self._pidfd is not None:
            try:
                signal.pidfd_send_signal(self._pidfd, number)
            except ProcessLookupError:
                pass

    def terminate(self) -> None:
        self._signal(signal.SIGTERM)

    def kill(self) -> None:
        self._signal(signal.SIGKILL)

    def close(self) -> None:
        if self._pidfd is not None:
            os.close(self._pidfd)
            self._pidfd = None


class SandboxForkServer:
    """Start and talk to one fork server owned by this worker process."""

    def __init__(self, scratch: str, *, policy=None, read_paths=None, start_timeout: float = 30.0,
                 idle_seconds: float = IDLE_SECONDS, modules_root=None, import_paths=(),
                 scratch_max_bytes: int = SCRATCH_MAX_BYTES, scratch_max_files: int = SCRATCH_MAX_FILES):
        self.import_paths = import_path_list(import_paths)
        for name, value in (("scratch_max_bytes", scratch_max_bytes),
                            ("scratch_max_files", scratch_max_files)):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        self.scratch_max_bytes = scratch_max_bytes
        self.scratch_max_files = scratch_max_files
        self.idle_seconds = idle_seconds
        self.scratch = str(Path(scratch).resolve())
        self.policy = SandboxPolicy.from_value(policy)
        # Only granted variables are copied, from this worker's own environment.
        self.environment = {name: os.environ[name] for name in self.policy.environment
                            if name in os.environ}
        self.read_paths = list(read_paths) if read_paths is not None else _code_paths(self.import_paths)
        self.read_paths.extend(path for path in self.import_paths if path not in self.read_paths)
        if modules_root and os.path.realpath(modules_root) not in self.read_paths:
            self.read_paths.append(os.path.realpath(modules_root))
        self.start_timeout = start_timeout
        self._lock = threading.Lock()
        self._process = None
        self._control = None

    def _ensure(self):
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return self._control
            if self._control is not None:
                self._control.close()
            ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            # The fork server starts with the host's import path only; it adds
            # import_paths itself once it is confined.
            host_path = [entry for entry in sys.path
                         if not entry or os.path.realpath(entry) not in self.import_paths]
            bootstrap = (f"import sys; sys.path[:0] = {host_path!r}; "
                         f"from pytincture.backend.sandbox import serve; serve({theirs.fileno()})")
            try:
                self._process = subprocess.Popen(
                    [sys.executable, "-I", "-c", bootstrap], env=dict(_MINIMAL_ENVIRONMENT),
                    cwd="/", stdin=subprocess.DEVNULL, pass_fds=(theirs.fileno(),),
                    close_fds=True)
            finally:
                theirs.close()
            ours.sendall(json.dumps({"scratch": self.scratch, "read_paths": self.read_paths,
                                     "import_paths": self.import_paths,
                                     "scratch_max_bytes": self.scratch_max_bytes,
                                     "scratch_max_files": self.scratch_max_files,
                                     "policy": self.policy.to_dict(),
                                     "idle_seconds": self.idle_seconds,
                                     "environment": self.environment}).encode())
            self._control = ours
            return ours

    def launch(self, invocation, options):
        deadline = invocation.wall_time_seconds
        stream_limits = getattr(invocation, "stream_limits", None)
        if stream_limits is not None:
            # The host enforces the stream's limits; this only bounds a child
            # whose host died. Setup time, the stream's maximum, then grace.
            deadline += float(stream_limits.get("max_seconds", 0)) + _STREAM_DEADLINE_GRACE_SECONDS
        request = json.dumps({"deadline": deadline}).encode()
        for attempt in (1, 2):
            control = self._ensure()
            ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            connection = Connection(ours.detach())
            try:
                try:
                    socket.send_fds(control, [request], [theirs.fileno()])
                finally:
                    theirs.close()
                if not connection.poll(self.start_timeout):
                    raise SandboxUnavailable("sandbox fork server did not start a child")
                (pid,) = struct.unpack("!Q", connection.recv_bytes(8))
            except (OSError, EOFError):
                # The fork server exited (idle or crashed) before taking the call.
                connection.close()
                with self._lock:
                    if self._process is not None:
                        self._process.wait()
                if attempt == 2:
                    raise
                continue
            except BaseException:
                connection.close()
                raise
            try:
                child = SandboxChild(pid)
                connection.send_bytes(pickle.dumps((invocation, options)))
            except BaseException:
                connection.close()
                raise
            return connection, child

    def close(self):
        with self._lock:
            if self._control is not None:
                self._control.close()
                self._control = None
            if self._process is not None:
                try:
                    self._process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                self._process = None


def _code_paths(exclude=()) -> list[str]:
    """Directories holding Python and installed code, never the working tree."""
    paths = []
    for entry in sys.path:
        if entry and os.path.isdir(entry):
            resolved = os.path.realpath(entry)
            if resolved not in paths and resolved not in exclude:
                paths.append(resolved)
    return paths


def import_path_list(value) -> list[str]:
    """Release code folders: absolute paths, as a list or a JSON list."""
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ValueError("sandbox import paths must be a JSON list of absolute paths") from None
    if not isinstance(value, (list, tuple)) or not all(
            isinstance(path, str) and os.path.isabs(path) for path in value):
        raise ValueError("sandbox import paths must be a JSON list of absolute paths")
    resolved = []
    for path in value:
        real = os.path.realpath(path)
        if real not in resolved:
            resolved.append(real)
    return resolved
