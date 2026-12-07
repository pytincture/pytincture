"""The experimental BFF sandbox, on the real kernel (docs/plan-sandbox-limits.md)."""

import asyncio
import hashlib
import json
import os
import time
from pathlib import Path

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
from pathlib import Path
from pytincture.dataclass import backend_for_frontend, bff_stream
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

    def where(self):
        Path("note.txt").write_text("mine")
        return {"cwd": os.getcwd(), "home": os.environ["HOME"], "tmpdir": os.environ["TMPDIR"],
                "listing": sorted(os.listdir("."))}

    def peek(self, other):
        def attempt(action):
            try:
                action()
                return "allowed"
            except PermissionError:
                return "blocked"
        root = Path.cwd().parents[2]
        return {"read": attempt(lambda: os.listdir(other)),
                "write": attempt(lambda: Path(other, "intruder.txt").write_text("x")),
                "root": attempt(lambda: (root / "intruder.txt").write_text("x"))}

    @bff_stream()
    def hold(self):
        Path("held.txt").write_text("held")
        yield os.getcwd()
        go = Path(_granted(), "go")
        deadline = time.monotonic() + 30
        while not go.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        yield "done"

    def messy(self):
        Path("locked").mkdir()
        Path("locked", "file").write_text("x")
        os.chmod("locked", 0)
        os.chmod(".", 0o500)
        return os.getcwd()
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


def invocation(path, member, *args, wall_time=10.0, stream=False):
    operation = get_bff_manifest(str(path))[("Probe", member)]
    return IsolatedBFFInvocation(
        module_path=str(path), modules_root=str(path.parent), class_name="Probe",
        member_name=member, source_digest=hashlib.sha256(path.read_bytes()).hexdigest(),
        operation=operation, user={"email": "user@example.test"}, args=tuple(args), kwargs={},
        subject="session-one", wall_time_seconds=wall_time,
        stream_limits={"max_bytes": 1 << 20, "max_items": 100, "max_depth": 8, "max_seconds": 30}
        if stream else None,
    )


def call(executor, path, member, *args, wall_time=10.0):
    return json.loads(executor.execute(invocation(path, member, *args, wall_time=wall_time)))


def gone_within(path, seconds=1.0):
    deadline = time.monotonic() + seconds
    while Path(path).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return not Path(path).exists()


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


def test_each_call_has_its_own_folder_deleted_afterwards(sandbox, module, tmp_path):
    first = call(sandbox, module, "where")
    second = call(sandbox, module, "where")
    scratch = tmp_path / "scratch"
    assert first["cwd"] != second["cwd"]
    for seen in (first, second):
        assert Path(seen["cwd"]).is_relative_to(scratch / "calls")
        assert seen["home"] == seen["cwd"]
        assert seen["tmpdir"] == os.path.join(seen["cwd"], "tmp")
        assert seen["listing"] == ["note.txt", "tmp"]  # Nothing from the other call.
        assert gone_within(seen["cwd"])


def test_a_stream_keeps_its_folder_and_other_calls_cannot_reach_it(sandbox, module, granted, tmp_path):
    async def exercise():
        stream = await sandbox.open_stream(invocation(module, "hold", stream=True))
        try:
            folder = json.loads(await stream.__anext__())
            assert Path(folder, "held.txt").read_text() == "held"
            peeked = await asyncio.to_thread(call, sandbox, module, "peek", folder)
            assert Path(folder).exists()  # Still streaming.
            (granted / "go").touch()
            assert json.loads(await stream.__anext__()) == "done"
            return folder, peeked
        finally:
            await stream.aclose()

    folder, peeked = asyncio.run(exercise())
    assert peeked == {"read": "blocked", "write": "blocked", "root": "blocked"}
    assert not Path(folder, "intruder.txt").exists()
    assert not (tmp_path / "scratch" / "intruder.txt").exists()
    assert gone_within(folder)


def test_a_folder_the_child_made_unwritable_is_still_deleted(sandbox, module):
    assert gone_within(call(sandbox, module, "messy"))


def test_folders_of_dead_servers_go_and_live_ones_stay(sandbox, module, tmp_path):
    # A second code folder gets its own fork server on the same scratch root.
    other_modules = tmp_path / "other"
    other_modules.mkdir()
    other = other_modules / "probe.py"
    other.write_text(module.read_text())
    alive = Path(call(sandbox, other, "where")["cwd"]).parent  # Its server stays up (idle).

    calls = tmp_path / "scratch" / "calls"
    dead = calls / "999999-deadbeef"
    (dead / "1").mkdir(parents=True)
    (dead / ".lock").touch()
    (dead / "1" / "left.txt").write_text("left")

    call(sandbox, module, "where")  # Starts the first code folder's server.
    assert not dead.exists()
    assert alive.exists() and (alive / ".lock").exists()
