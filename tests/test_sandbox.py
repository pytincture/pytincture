"""The experimental BFF sandbox, on the real kernel (docs/plan-sandbox-limits.md)."""

import hashlib
import json
import os
import time

import pytest

from pytincture.backend.execution import IsolatedBFFInvocation, SandboxedBFFExecutor
from pytincture.dataclass import get_bff_manifest


def _sandbox_available():
    try:
        from pytincture.backend.sandbox import _seccomp_library, landlock_abi
        _seccomp_library()
        return landlock_abi() > 0
    except Exception:  # noqa: BLE001 - any failure means no sandbox here
        return False


pytestmark = pytest.mark.skipif(not _sandbox_available(),
                                reason="the sandbox needs Linux with Landlock and libseccomp")

SOURCE = '''
import asyncio, os, time
from concurrent.futures import ThreadPoolExecutor
import threading
from pytincture.dataclass import backend_for_frontend
from pytincture.microapps import sandbox_grants

def _granted():
    return sandbox_grants()["write_paths"][0]

@backend_for_frontend
class Probe:
    def __init__(self, _user): pass

    def fork(self):
        try:
            pid = os.fork()
        except PermissionError:
            return "refused"
        if pid == 0:
            time.sleep(30)
            os._exit(0)
        with open(os.path.join(_granted(), "pids"), "a") as pids:
            pids.write(f"{pid}\\n")
        return "forked"

    def threads(self):
        box = []
        thread = threading.Thread(target=lambda: box.append("thread"))
        thread.start()
        thread.join()
        with ThreadPoolExecutor(2) as pool:
            box.append(pool.submit(lambda: "pool").result())
        async def main():
            return await asyncio.to_thread(lambda: "to_thread")
        box.append(asyncio.run(main()))
        return box

    def libraries(self):
        import ctypes.util
        import multiprocessing
        found = ctypes.util.find_library("c")
        try:
            multiprocessing.Process(target=print).start()
            started = "started"
        except PermissionError:
            started = "refused"
        return [found is None or isinstance(found, str), started]
'''


@pytest.fixture
def module(tmp_path):
    folder = tmp_path / "modules"
    folder.mkdir()
    path = folder / "probe.py"
    path.write_text(SOURCE, encoding="utf-8")
    return path


@pytest.fixture
def granted(tmp_path):
    folder = tmp_path / "granted"
    folder.mkdir()
    return folder


@pytest.fixture
def sandbox(tmp_path, granted):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    executor = SandboxedBFFExecutor(
        scratch_path=str(scratch), policy={"write_paths": [str(granted)]},
        max_concurrency=4, max_per_user=4, cpu_seconds=10,
        memory_bytes=1024 * 1024 * 1024,
        result_max_bytes=1 << 20, result_max_depth=8, result_max_items=100,
    )
    yield executor
    for server in executor._servers.values():
        server.close()


def call(executor, path, member, *args, wall_time=10.0):
    operation = get_bff_manifest(str(path))[("Probe", member)]
    invocation = IsolatedBFFInvocation(
        module_path=str(path), modules_root=str(path.parent), class_name="Probe",
        member_name=member, source_digest=hashlib.sha256(path.read_bytes()).hexdigest(),
        operation=operation, user={"email": "user@example.test"}, args=tuple(args), kwargs={},
        subject="session-one", wall_time_seconds=wall_time,
    )
    return json.loads(executor.execute(invocation))


def running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_sandboxed_call_cannot_fork(sandbox, module):
    assert call(sandbox, module, "fork") == "refused"


def test_no_process_from_a_call_outlives_it(sandbox, module, granted):
    call(sandbox, module, "fork")
    pids_file = granted / "pids"
    pids = [int(line) for line in pids_file.read_text().split()] if pids_file.exists() else []
    deadline = time.monotonic() + 1
    while any(running(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    leftover = [pid for pid in pids if running(pid)]
    for pid in leftover:
        os.kill(pid, 9)
    assert leftover == []


def test_threads_still_work(sandbox, module):
    assert call(sandbox, module, "threads") == ["thread", "pool", "to_thread"]


def test_libraries_that_try_to_fork_fail_politely(sandbox, module):
    assert call(sandbox, module, "libraries") == [True, "refused"]
