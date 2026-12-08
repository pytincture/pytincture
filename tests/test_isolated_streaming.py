"""Streaming @bff_stream results out of isolated and sandboxed BFF children."""

import asyncio
import hashlib
import json
import os
import time
from multiprocessing.connection import Connection

import pytest

from pytincture.backend.execution import (
    IsolatedBFFInvocation,
    IsolatedBFFStream,
    IsolatedExecutionFailed,
    IsolatedExecutionTimeout,
    ProcessIsolatedBFFExecutor,
    _STREAM_FRAME_MAX_BYTES,
)
from pytincture.backend.streaming import serialize_stream_item
from pytincture.dataclass import get_bff_manifest

SOURCE = '''
import asyncio
from pytincture.dataclass import backend_for_frontend, bff_stream
from starlette.responses import StreamingResponse

@backend_for_frontend
class Worker:
    def __init__(self, _user): pass

    @bff_stream()
    def sync_items(self):
        yield {"n": 1}
        yield "two"

    @bff_stream()
    async def async_items(self):
        yield {"n": 1}
        await asyncio.sleep(0)
        yield ["two"]

    @bff_stream(raw=True)
    def raw_items(self):
        yield "text"
        yield b"bytes"
        yield ""

    @bff_stream(raw=True)
    def big_raw(self, size: int):
        yield b"x" * size

    @bff_stream()
    def fails_after_one(self):
        yield 1
        raise RuntimeError("secret detail")

    @bff_stream()
    def many(self):
        for n in range(10):
            yield n

    @bff_stream()
    def response(self):
        return StreamingResponse(iter([b"x"]))

    @bff_stream()
    def single(self):
        return {"only": True}

    @bff_stream()
    def endless(self):
        import os
        open("pid", "w").write(str(os.getpid()))
        while True:
            yield "x" * 4096

    @bff_stream()
    def sleeper(self):
        import os, time
        open("pid", "w").write(str(os.getpid()))
        yield "first"
        time.sleep(60)
        yield "never"

    @bff_stream()
    def slow_start(self):
        import time
        time.sleep(60)  # setup work before the iterator exists
        return iter(["never"])

    @bff_stream()
    def slow_start_pid(self):
        import os, time
        open("pid", "w").write(str(os.getpid()))
        time.sleep(60)  # never starts
        return iter(["never"])

    @bff_stream()
    def dies(self):
        import os
        yield 1
        os._exit(3)
'''


@pytest.fixture
def module(tmp_path):
    path = tmp_path / "streams.py"
    path.write_text(SOURCE, encoding="utf-8")
    return path


def invocation(path, member, *, args=(), raw=False, max_bytes=1 << 20, max_items=100,
               max_depth=8, wall_time=10.0):
    operation = get_bff_manifest(str(path))[("Worker", member)]
    return IsolatedBFFInvocation(
        module_path=str(path),
        modules_root=str(path.parent),
        class_name="Worker",
        member_name=member,
        source_digest=hashlib.sha256(path.read_bytes()).hexdigest(),
        operation=operation,
        user={"email": "user@example.test"},
        args=tuple(args),
        kwargs={},
        subject="session-one",
        wall_time_seconds=wall_time,
        stream_limits={"max_bytes": max_bytes, "max_items": max_items, "max_depth": max_depth},
        raw=raw,
    )


def executor():
    return ProcessIsolatedBFFExecutor(
        max_concurrency=2,
        max_per_user=2,
        cpu_seconds=10,
        memory_bytes=64 * 1024 * 1024 * 1024,
        result_max_bytes=1 << 20,
        result_max_depth=8,
        result_max_items=100,
    )


def child_frames(call):
    """Run one child to completion and return its (status, payload) frames."""
    pool = executor()
    receiving, process = pool._start_child(call, {
        "cpu_seconds": pool.cpu_seconds, "memory_bytes": pool.memory_bytes,
        "result_max_bytes": pool.result_max_bytes, "result_max_depth": pool.result_max_depth,
        "result_max_items": pool.result_max_items,
    })
    frames = []
    try:
        while receiving.poll(10):
            try:
                message = receiving.recv_bytes()
            except EOFError:
                break
            assert message[:4] == b"PTB1"
            frames.append((message[4:5].decode(), message[5:]))
    finally:
        receiving.close()
        process.join(5)
    return frames


@pytest.mark.parametrize("member", ["sync_items", "async_items"])
def test_child_sends_started_items_and_end(module, member):
    frames = child_frames(invocation(module, member))
    second = "two" if member == "sync_items" else ["two"]
    assert frames == [
        ("S", b""),
        ("I", serialize_stream_item({"n": 1}).encode()),
        ("I", serialize_stream_item(second).encode()),
        ("E", b""),
    ]


def test_raw_text_bytes_and_empty_items_keep_their_bytes(module):
    frames = child_frames(invocation(module, "raw_items", raw=True))
    assert frames == [("S", b""), ("I", b"text"), ("I", b"bytes"), ("I", b""), ("E", b"")]


def test_an_item_larger_than_one_frame_is_split(module):
    size = _STREAM_FRAME_MAX_BYTES * 2 + 5
    frames = child_frames(invocation(module, "big_raw", args=(size,), raw=True, max_bytes=size))
    assert [status for status, _ in frames] == ["S", "J", "J", "I", "E"]
    assert b"".join(payload for _, payload in frames) == b"x" * size


def test_a_failure_after_an_item_crosses_only_as_a_tag(module):
    frames = child_frames(invocation(module, "fails_after_one"))
    assert frames == [("S", b""), ("I", b"1\n"), ("F", b"")]


def test_item_limit_stops_the_child_early(module):
    frames = child_frames(invocation(module, "many", max_items=2))
    assert [status for status, _ in frames] == ["S", "I", "I", "L"]
    assert json.loads(frames[-1][1]) == {
        "setting": "BFF_STREAM_MAX_ITEMS", "limit": 2, "observed": 3, "stage": "streaming"}


def test_byte_limit_stops_the_child_early(module):
    frames = child_frames(invocation(module, "many", max_bytes=5))
    statuses = [status for status, _ in frames]
    assert statuses[0] == "S" and statuses[-1] == "L"
    assert sum(len(payload) for status, payload in frames if status == "I") <= 5
    assert json.loads(frames[-1][1])["setting"] == "BFF_STREAM_MAX_BYTES"


def test_a_streaming_response_object_fails_before_starting(module):
    assert child_frames(invocation(module, "response")) == [("F", b"")]


def test_a_plain_value_streams_as_one_item(module):
    frames = child_frames(invocation(module, "single"))
    assert frames == [("S", b""), ("I", serialize_stream_item({"only": True}).encode()), ("E", b"")]


def run(coroutine):
    return asyncio.run(coroutine)


async def collect(pool, call):
    stream = await pool.open_stream(call)
    try:
        return [record async for record in stream], stream.limit_violation
    finally:
        await stream.aclose()


def gone_within(pid, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_host_stream_yields_records_then_ends(module):
    pool = executor()
    records, violation = run(collect(pool, invocation(module, "async_items")))
    assert records == [serialize_stream_item({"n": 1}).encode(), serialize_stream_item(["two"]).encode()]
    assert violation is None
    assert pool.active_users == {}


def test_host_reassembles_split_items(module):
    size = _STREAM_FRAME_MAX_BYTES + 10
    records, _ = run(collect(executor(), invocation(module, "big_raw", args=(size,), raw=True, max_bytes=size)))
    assert records == [b"x" * size]


def test_a_child_limit_ends_the_stream_normally_and_is_reported(module):
    records, violation = run(collect(executor(), invocation(module, "many", max_items=2)))
    assert records == [b"0\n", b"1\n"]
    assert violation.setting == "BFF_STREAM_MAX_ITEMS" and violation.limit == 2


@pytest.mark.parametrize("member", ["fails_after_one", "dies"])
def test_a_crash_mid_stream_raises(module, member):
    pool = executor()

    async def exercise():
        stream = await pool.open_stream(invocation(module, member))
        try:
            assert await stream.__anext__() == b"1\n"
            with pytest.raises(IsolatedExecutionFailed):
                await stream.__anext__()
        finally:
            await stream.aclose()

    run(exercise())
    assert pool.active_users == {}


@pytest.mark.parametrize("member", ["endless", "sleeper"])
def test_aclose_stops_a_blocked_child_and_frees_the_slot(module, member, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # the BFFs write their pid to the working folder
    pool = executor()

    async def exercise():
        stream = await pool.open_stream(invocation(module, member))
        await stream.__anext__()
        await asyncio.sleep(0.2)  # endless fills the pipe and blocks in send
        pid = int((tmp_path / "pid").read_text())
        await stream.aclose()
        await stream.aclose()  # a second close changes nothing
        return pid

    pid = run(exercise())
    assert gone_within(pid, 2)
    assert pool.active_users == {}
    assert pool._capacity._value == 2


def test_a_child_that_never_starts_times_out_with_the_call_timeout(module):
    pool = executor()
    started = time.monotonic()
    with pytest.raises(IsolatedExecutionTimeout):
        run(pool.open_stream(invocation(module, "slow_start", wall_time=0.5)))
    assert time.monotonic() - started < 5
    assert pool.active_users == {}


def slow_launches(pool, delay, launched):
    """Make each launch take ``delay`` seconds before the child starts."""
    start_child = pool._start_child

    def slow(call, options):
        time.sleep(delay)
        receiving, process = start_child(call, options)
        launched.append(process.pid)
        return receiving, process

    pool._start_child = slow


def running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def released_only_after_children_stop(pool, launched):
    """Record, at each release, whether any launched child was still running."""
    release = pool._release
    seen = []

    def checked(subject):
        seen.append(any(running(pid) for pid in launched))
        release(subject)

    pool._release = checked
    return seen


def wait_for_slots(pool, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and (pool.active_users or pool._capacity._value != 2):
        time.sleep(0.05)
    return pool.active_users == {} and pool._capacity._value == 2


def test_launch_time_counts_against_the_call_timeout(module):
    pool = executor()
    launched = []
    slow_launches(pool, 1.5, launched)
    seen = released_only_after_children_stop(pool, launched)
    started = time.monotonic()
    with pytest.raises(IsolatedExecutionTimeout):
        run(pool.open_stream(invocation(module, "sync_items", wall_time=0.5)))
    assert time.monotonic() - started < 1.2  # not the launch plus a fresh 0.5 s
    assert wait_for_slots(pool)
    assert len(launched) == 1 and not running(launched[0])
    assert seen == [False]


def test_cancelling_during_launch_stops_the_child_before_freeing_the_slot(module):
    pool = executor()
    launched = []
    slow_launches(pool, 0.5, launched)
    seen = released_only_after_children_stop(pool, launched)

    async def exercise():
        opening = asyncio.ensure_future(pool.open_stream(invocation(module, "sync_items")))
        await asyncio.sleep(0.1)
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
        assert pool.active_users == {"session-one": 1}  # held until the child is stopped

    run(exercise())
    assert wait_for_slots(pool)
    assert len(launched) == 1 and not running(launched[0])
    assert seen == [False]


class _Disconnecting:
    """A request whose browser leaves after ``delay`` seconds."""

    def __init__(self, delay, scope=None):
        self.scope = scope or {}
        self._delay = delay

    async def receive(self):
        await asyncio.sleep(self._delay)
        return {"type": "http.disconnect"}


def test_a_disconnect_during_startup_cancels_the_stream(module, tmp_path, monkeypatch):
    from fastapi import HTTPException
    from pytincture.backend.app import _open_stream_unless_disconnected

    monkeypatch.chdir(tmp_path)  # the BFF writes its pid to the working folder
    pool = executor()
    call = invocation(module, "slow_start_pid", wall_time=30)

    async def exercise():
        with pytest.raises(HTTPException) as caught:
            await _open_stream_unless_disconnected(_Disconnecting(1.5), lambda: pool.open_stream(call))
        assert caught.value.status_code == 400

    started = time.monotonic()
    run(exercise())
    assert time.monotonic() - started < 5  # not the 30 s call timeout
    assert gone_within(int((tmp_path / "pid").read_text()), 2)
    assert wait_for_slots(pool)


def test_mcp_calls_are_not_watched_for_a_disconnect(module):
    from pytincture.backend.app import _open_stream_unless_disconnected

    pool = executor()
    request = _Disconnecting(0, scope={"pytincture.mcp_user": {"email": "user@example.test"}})

    async def exercise():
        stream = await _open_stream_unless_disconnected(
            request, lambda: pool.open_stream(invocation(module, "sync_items")))
        try:
            return [record async for record in stream]
        finally:
            await stream.aclose()

    assert len(run(exercise())) == 2
    assert pool.active_users == {}


class _Alive:
    pid = None

    def is_alive(self):
        return True


def fake_stream(frames, *, raw=False, max_bytes=1 << 20):
    """A stream fed by hand-written frames, as a misbehaving child could send."""
    read_fd, write_fd = os.pipe()
    writer = Connection(write_fd, readable=False)
    for frame in frames:
        writer.send_bytes(b"PTB1" + frame)
    writer.close()
    call = IsolatedBFFInvocation(
        module_path="m.py", modules_root=".", class_name="C", member_name="m", source_digest="",
        operation={}, user=None, args=(), kwargs={}, subject="s", wall_time_seconds=1,
        stream_limits={"max_bytes": max_bytes, "max_items": 10, "max_depth": 8}, raw=raw)
    pool = executor()
    pool._acquire("s")
    return pool, IsolatedBFFStream(pool, call, Connection(read_fd, writable=False), _Alive())


@pytest.mark.parametrize("frames", [
    [b"Ione\ntwo\n"],              # two records in one item
    [b"Ino newline"],                # not a JSON line
    [b"I\xff\xfe\n"],             # not UTF-8
    [b"Jhalf", b"E"],                # item cut short
    [b"Ox"],                         # an ordinary result inside a stream
    [b"I" + b"x" * 20 + b"\n"],     # bigger than the stream's byte limit
], ids=["two-lines", "no-newline", "not-utf8", "cut-short", "wrong-status", "too-big"])
def test_bad_frames_count_as_a_crash(frames):
    pool, stream = fake_stream(frames, max_bytes=16)

    async def exercise():
        try:
            with pytest.raises(IsolatedExecutionFailed):
                await stream.__anext__()
        finally:
            await stream.aclose()

    run(exercise())
    assert pool.active_users == {}


def test_end_of_file_without_end_frame_is_a_crash():
    pool, stream = fake_stream([b"I1\n"])

    async def exercise():
        try:
            assert await stream.__anext__() == b"1\n"
            with pytest.raises(IsolatedExecutionFailed):
                await stream.__anext__()
        finally:
            await stream.aclose()

    run(exercise())
