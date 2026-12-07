"""Streaming @bff_stream results out of isolated and sandboxed BFF children."""

import hashlib
import json

import pytest

from pytincture.backend.execution import (
    IsolatedBFFInvocation,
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
