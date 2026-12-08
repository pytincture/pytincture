"""Optional killable process boundary for deployment-trusted BFF modules."""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import json
import math
import multiprocessing
import os
import struct
import sys
import threading
import time
from dataclasses import asdict, dataclass
from multiprocessing.connection import Connection
from collections.abc import Iterable
from typing import Any

from pytincture.backend.results import BFFResultLimitExceeded, encode_bff_result
from pytincture.backend.limit_diagnostics import LimitViolation
from pytincture.backend.source_loading import load_source_module
from pytincture.dataclass import verify_bff_runtime_export


class IsolatedExecutionRejected(RuntimeError):
    """Raised when bounded process or per-identity capacity is exhausted."""

    def __init__(self, message: str, *, reason: str = "worker"):
        super().__init__(message)
        self.reason = reason


class IsolatedExecutionTimeout(RuntimeError):
    """Raised after a child is terminated at its wall-time boundary."""


class IsolatedExecutionFailed(RuntimeError):
    """Raised when isolated application code fails without leaking details."""


class IsolatedCPULimitExceeded(IsolatedExecutionFailed):
    """Raised when a child was stopped by its CPU-time limit (SIGXCPU)."""

    def __init__(self, cpu_seconds: int):
        super().__init__("isolated BFF call exceeded its CPU-time limit")
        self.cpu_seconds = cpu_seconds


def _cpu_limit_seconds(cpu_seconds: float) -> int:
    return max(1, math.ceil(cpu_seconds))


def _raise_if_out_of_cpu(process: Any, cpu_seconds: float) -> None:
    """A child that hit RLIMIT_CPU exits by SIGXCPU, often mid-reply."""
    import signal

    try:
        process.join(timeout=0.5)
        # A sandboxed child belongs to its fork server, so its exit status
        # can't be read here; it reports as an ordinary failure.
        exitcode = getattr(process, "exitcode", None)
    except (AssertionError, OSError, ValueError):
        return
    if exitcode == -signal.SIGXCPU:
        raise IsolatedCPULimitExceeded(_cpu_limit_seconds(cpu_seconds))


_IPC_MAGIC = b"PTB1"
_IPC_STATUS_OK = b"O"
_IPC_STATUS_RESULT_LIMIT = b"L"
_IPC_STATUS_FAILED = b"F"
# Streams: S once the method returned an iterator, then J* I per item (J frames
# carry the start of an item too large for one frame), then E on normal end.
_IPC_STATUS_STARTED = b"S"
_IPC_STATUS_ITEM_PART = b"J"
_IPC_STATUS_ITEM = b"I"
_IPC_STATUS_END = b"E"
_STREAM_FRAME_MAX_BYTES = 1024 * 1024
_IPC_HEADER_BYTES = len(_IPC_MAGIC) + 1
_IPC_LIMIT_DIAGNOSTIC_BYTES = 512


def _isolated_message(status: bytes, payload: bytes = b"") -> bytes:
    if status not in {
        _IPC_STATUS_OK,
        _IPC_STATUS_RESULT_LIMIT,
        _IPC_STATUS_FAILED,
        _IPC_STATUS_STARTED,
        _IPC_STATUS_ITEM_PART,
        _IPC_STATUS_ITEM,
        _IPC_STATUS_END,
    }:
        raise ValueError("invalid isolated BFF message status")
    if status in {_IPC_STATUS_FAILED, _IPC_STATUS_STARTED, _IPC_STATUS_END} and payload:
        raise ValueError("isolated BFF control messages cannot include a payload")
    if status in {_IPC_STATUS_ITEM_PART, _IPC_STATUS_ITEM} and (
        len(payload) > _STREAM_FRAME_MAX_BYTES
        or (status == _IPC_STATUS_ITEM_PART and not payload)
    ):
        raise ValueError("isolated BFF stream frame size is invalid")
    if status == _IPC_STATUS_RESULT_LIMIT and len(payload) > _IPC_LIMIT_DIAGNOSTIC_BYTES:
        raise ValueError("isolated BFF limit diagnostic is too large")
    return _IPC_MAGIC + status + payload


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON value is not permitted: {value}")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _decode_isolated_message(
    message: bytes,
    *,
    result_max_bytes: int,
    result_max_depth: int,
    result_max_items: int,
) -> tuple[bytes, bytes]:
    if len(message) < _IPC_HEADER_BYTES or not message.startswith(_IPC_MAGIC):
        raise IsolatedExecutionFailed("invalid isolated BFF response")
    status = message[len(_IPC_MAGIC) : _IPC_HEADER_BYTES]
    payload = message[_IPC_HEADER_BYTES:]
    if status == _IPC_STATUS_OK:
        if not payload or len(payload) > result_max_bytes:
            raise IsolatedExecutionFailed("invalid isolated BFF response")
        try:
            decoded = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
            canonical = encode_bff_result(
                decoded,
                max_bytes=result_max_bytes,
                max_depth=result_max_depth,
                max_items=result_max_items,
            )
        except (BFFResultLimitExceeded, UnicodeDecodeError, ValueError) as exc:
            raise IsolatedExecutionFailed("invalid isolated BFF response") from exc
        if canonical != payload:
            raise IsolatedExecutionFailed("invalid isolated BFF response")
        return status, payload
    if status == _IPC_STATUS_RESULT_LIMIT and payload:
        try:
            if len(payload) > _IPC_LIMIT_DIAGNOSTIC_BYTES:
                raise ValueError("limit metadata too large")
            data = json.loads(payload, object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant)
            violation = LimitViolation(**data)
            expected_limits = {
                "BFF_RESULT_MAX_BYTES": result_max_bytes,
                "BFF_RESULT_MAX_DEPTH": result_max_depth,
                "BFF_RESULT_MAX_ITEMS": result_max_items,
            }
            if (
                violation.setting not in expected_limits
                or violation.limit != expected_limits[violation.setting]
            ):
                raise ValueError("invalid limit metadata")
        except (TypeError, ValueError, UnicodeDecodeError) as exc:
            raise IsolatedExecutionFailed("invalid isolated BFF response") from exc
        return status, payload
    if status in {_IPC_STATUS_RESULT_LIMIT, _IPC_STATUS_FAILED} and not payload:
        return status, payload
    raise IsolatedExecutionFailed("invalid isolated BFF response")


@dataclass(frozen=True, slots=True)
class IsolatedBFFInvocation:
    module_path: str
    modules_root: str
    class_name: str
    member_name: str
    source_digest: str
    operation: dict[str, Any]
    user: Any
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    subject: str
    wall_time_seconds: float
    # None uses the executor's configured limit.
    result_max_bytes: int | None = None
    result_max_depth: int | None = None
    result_max_items: int | None = None
    # Experimental: per-call permissions supplied by the microapp host.
    platform_permissions: Any = None
    # Streaming operations: max_bytes, max_items and max_depth for the child's
    # own early checks. The host counts again; the child is not trusted.
    stream_limits: dict[str, int] | None = None
    raw: bool = False
    cpu_seconds: float | None = None


def _apply_process_limits(cpu_seconds: float, memory_bytes: int) -> None:
    try:
        import resource
    except ImportError:  # pragma: no cover - Windows has no resource module
        return
    cpu_limit = _cpu_limit_seconds(cpu_seconds)
    _cpu_soft, cpu_hard = resource.getrlimit(resource.RLIMIT_CPU)
    if cpu_hard != resource.RLIM_INFINITY:
        cpu_limit = min(cpu_limit, cpu_hard)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_hard))
    address_space = getattr(resource, "RLIMIT_AS", None)
    if address_space is not None and sys.platform != "darwin":
        _memory_soft, memory_hard = resource.getrlimit(address_space)
        if memory_hard != resource.RLIM_INFINITY:
            memory_bytes = min(memory_bytes, memory_hard)
        resource.setrlimit(address_space, (memory_bytes, memory_hard))


async def _resolve_result(value: Any) -> Any:
    if inspect.isawaitable(value):
        value = await value
    if inspect.isgenerator(value) or inspect.isasyncgen(value) or hasattr(
        value, "__aiter__"
    ):
        raise TypeError("streaming BFF operations are not supported in isolated mode")
    return value


def _stream_violation(exc: BFFResultLimitExceeded, max_bytes: int, max_items: int,
                      sent_bytes: int) -> LimitViolation | None:
    """Report a child-side stream limit under the setting the trusted path uses."""
    violation = exc.violation
    if violation is None:
        return None
    if violation.setting.endswith("_MAX_ITEMS"):
        return LimitViolation("BFF_STREAM_MAX_ITEMS", max_items, violation.observed, "streaming")
    if violation.setting.endswith("_MAX_DEPTH"):
        return violation
    return LimitViolation("BFF_STREAM_MAX_BYTES", max_bytes, sent_bytes + violation.observed, "streaming")


def _send_stream(connection: Connection, value: Any, *, raw: bool, max_bytes: int,
                 max_items: int, max_depth: int) -> None:
    """Send a @bff_stream result as frames; limit errors propagate to the caller."""
    from pytincture.backend.streaming import serialize_stream_item
    from starlette.responses import StreamingResponse

    if inspect.isawaitable(value):
        value = asyncio.run(_awaited(value))
    if isinstance(value, StreamingResponse):
        raise TypeError("StreamingResponse objects cannot cross the process boundary")
    # Normalize exactly as as_streaming_response does for trusted streams.
    is_async = inspect.isasyncgen(value) or hasattr(value, "__aiter__")
    if not is_async:
        if isinstance(value, (str, bytes, bytearray, dict)):
            value = [value]
        elif not inspect.isgenerator(value) and not isinstance(value, Iterable):
            value = [value]
    connection.send_bytes(_isolated_message(_IPC_STATUS_STARTED))
    state = {"bytes": 0, "items": 0}

    def send_item(item: Any) -> None:
        state["items"] += 1
        if state["items"] > max_items:
            raise BFFResultLimitExceeded.limit("BFF_STREAM_MAX_ITEMS", max_items, state["items"], "streaming")
        remaining = max_bytes - state["bytes"]
        try:
            record = serialize_stream_item(item, raw, max_bytes=max(1, remaining),
                                           max_depth=max_depth, max_items=max_items)
        except BFFResultLimitExceeded as exc:
            violation = _stream_violation(exc, max_bytes, max_items, state["bytes"])
            raise BFFResultLimitExceeded(violation) if violation is not None else exc
        data = record.encode("utf-8") if isinstance(record, str) else bytes(record)
        state["bytes"] += len(data)
        if state["bytes"] > max_bytes:
            raise BFFResultLimitExceeded.limit("BFF_STREAM_MAX_BYTES", max_bytes, state["bytes"], "streaming")
        # An empty raw record is still one item, sent as one empty I frame.
        for start in range(0, max(len(data), 1), _STREAM_FRAME_MAX_BYTES):
            part = data[start:start + _STREAM_FRAME_MAX_BYTES]
            last = start + _STREAM_FRAME_MAX_BYTES >= len(data)
            connection.send_bytes(_isolated_message(
                _IPC_STATUS_ITEM if last else _IPC_STATUS_ITEM_PART, part))

    if is_async:
        async def drain() -> None:
            iterator = value.__aiter__()
            try:
                async for item in iterator:
                    send_item(item)
            finally:
                close = getattr(iterator, "aclose", None)
                if callable(close):
                    await close()

        asyncio.run(drain())
    else:
        iterator = iter(value)
        try:
            for item in iterator:
                send_item(item)
        finally:
            close = getattr(iterator, "close", None)
            if callable(close):
                close()
    connection.send_bytes(_isolated_message(_IPC_STATUS_END))


async def _awaited(value: Any) -> Any:
    return await value


def _isolated_worker(
    connection: Connection,
    invocation: IsolatedBFFInvocation,
    *,
    cpu_seconds: float,
    memory_bytes: int,
    result_max_bytes: int,
    result_max_depth: int,
    result_max_items: int,
) -> None:
    try:
        _apply_process_limits(cpu_seconds, memory_bytes)
        from pytincture.backend.platform_context import _set_platform_permissions

        _set_platform_permissions(invocation.platform_permissions)
        module = load_source_module(
            invocation.module_path,
            invocation.class_name,
            invocation.modules_root,
            expected_digest=invocation.source_digest or None,
        )
        cls = vars(module).get(invocation.class_name)
        verify_bff_runtime_export(
            cls,
            class_name=invocation.class_name,
            member_name=invocation.member_name,
            operation=invocation.operation,
            source_path=invocation.module_path,
        )
        instance = cls(_user=invocation.user)
        member = getattr(instance, invocation.member_name)
        value = (
            member(*invocation.args, **invocation.kwargs)
            if callable(member)
            else member
        )
        if invocation.stream_limits is not None:
            limits = invocation.stream_limits
            _send_stream(connection, value, raw=invocation.raw, max_bytes=limits["max_bytes"],
                         max_items=limits["max_items"], max_depth=limits["max_depth"])
            return
        value = asyncio.run(_resolve_result(value))
        payload = encode_bff_result(
            value,
            max_bytes=result_max_bytes,
            max_depth=result_max_depth,
            max_items=result_max_items,
        )
        connection.send_bytes(_isolated_message(_IPC_STATUS_OK, payload))
    except BFFResultLimitExceeded as exc:
        # Carry only validated numeric metadata, never child exception text or data.
        diagnostic = (
            json.dumps(asdict(exc.violation), separators=(",", ":")).encode("utf-8")
            if exc.violation is not None else b""
        )
        connection.send_bytes(_isolated_message(_IPC_STATUS_RESULT_LIMIT, diagnostic))
    except BaseException:  # noqa: BLE001 - child failures cross only as a safe tag
        try:
            connection.send_bytes(_isolated_message(_IPC_STATUS_FAILED))
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        connection.close()


def _close_isolated_connection(connection: Connection | None) -> None:
    if connection is None:
        return
    try:
        connection.close()
    except (OSError, ValueError):
        pass


def _terminate_and_reap_process(process: multiprocessing.Process | None) -> None:
    """Best-effort cleanup for fully or partially started child processes."""
    if process is None:
        return
    try:
        pid = process.pid
    except (AssertionError, OSError, ValueError):
        pid = None
    if pid is not None:
        try:
            alive = process.is_alive()
        except (AssertionError, OSError, ValueError):
            alive = True
        if alive:
            try:
                process.terminate()
            except (AttributeError, OSError, ValueError):
                pass
        try:
            process.join(timeout=0.5)
        except (AssertionError, OSError, ValueError):
            pass
        try:
            alive = process.is_alive()
        except (AssertionError, OSError, ValueError):
            alive = False
        if alive:
            try:
                process.kill()
            except (AttributeError, OSError, ValueError):
                pass
            try:
                process.join(timeout=0.5)
            except (AssertionError, OSError, ValueError):
                pass
    try:
        process.close()
    except (AttributeError, OSError, ValueError):
        pass


class _FrameReader:
    """Read multiprocessing Connection frames on the event loop, without a thread."""

    def __init__(self, connection: Connection, process: Any):
        self._fd = connection.fileno()
        self._process = process
        self._buffer = bytearray()
        os.set_blocking(self._fd, False)

    async def _readable(self, timeout: float | None) -> None:
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            ready = loop.create_future()
            loop.add_reader(self._fd, lambda: ready.done() or ready.set_result(None))
            try:
                # Wake up now and then: a dead child whose descriptor stays
                # open elsewhere must still end the stream.
                wait = 0.5 if deadline is None else min(0.5, deadline - loop.time())
                if wait <= 0:
                    raise IsolatedExecutionTimeout("isolated BFF call timed out")
                await asyncio.wait_for(ready, wait)
                return
            except asyncio.TimeoutError:
                try:
                    alive = self._process.is_alive()
                except (AssertionError, OSError, ValueError):
                    alive = False
                if not alive:
                    raise IsolatedExecutionFailed("isolated BFF process exited") from None
            finally:
                loop.remove_reader(self._fd)

    async def _exactly(self, size: int, timeout: float | None) -> bytes:
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while len(self._buffer) < size:
            try:
                chunk = os.read(self._fd, max(65536, size - len(self._buffer)))
            except BlockingIOError:
                await self._readable(None if deadline is None else deadline - loop.time())
                continue
            except OSError as exc:
                raise IsolatedExecutionFailed("invalid isolated BFF response") from exc
            if not chunk:
                raise IsolatedExecutionFailed("isolated BFF process exited")
            self._buffer += chunk
        data = bytes(self._buffer[:size])
        del self._buffer[:size]
        return data

    async def frame(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        (size,) = struct.unpack("!i", await self._exactly(4, timeout))
        if size < _IPC_HEADER_BYTES or size > _IPC_HEADER_BYTES + _STREAM_FRAME_MAX_BYTES:
            raise IsolatedExecutionFailed("invalid isolated BFF response")
        message = await self._exactly(size, None if deadline is None else deadline - loop.time())
        if not message.startswith(_IPC_MAGIC):
            raise IsolatedExecutionFailed("invalid isolated BFF response")
        return message[len(_IPC_MAGIC):_IPC_HEADER_BYTES], message[_IPC_HEADER_BYTES:]


# Launches for @bff_stream calls, and the cleanup of launches that were given
# up on. A pool of its own: work queued here waits only for launches queued
# before it.
_LAUNCH_THREADS = concurrent.futures.ThreadPoolExecutor(thread_name_prefix="pytincture-bff-launch")


class IsolatedBFFStream:
    """One child's @bff_stream output as an async iterator of whole records.

    Records are forwarded as the child serialized them; the host only checks
    their framing (see docs/plan-sandbox-streaming.md, D-2 and D-4). ``aclose``
    stops the child and releases its admission slot exactly once.
    """

    def __init__(self, executor: "ProcessIsolatedBFFExecutor", invocation: IsolatedBFFInvocation,
                 receiving: Connection, process: Any):
        self._executor = executor
        self._invocation = invocation
        self._receiving = receiving
        self._process = process
        self._reader = _FrameReader(receiving, process)
        self._closed = False
        self._ended = False
        # True once the child crashed or sent something invalid; a normal end,
        # a limit or a close leaves it False.
        self.failed = False
        limits = invocation.stream_limits or {}
        self._max_bytes = int(limits.get("max_bytes", 0))
        self.limit_violation: LimitViolation | None = None

    async def _wait_started(self, timeout: float) -> None:
        status, payload = await self._reader.frame(timeout)
        if status != _IPC_STATUS_STARTED:
            raise IsolatedExecutionFailed("isolated BFF stream did not start")

    def __aiter__(self) -> "IsolatedBFFStream":
        return self

    async def __anext__(self) -> bytes:
        if self._closed or self._ended:
            raise StopAsyncIteration
        try:
            return await self._next_record()
        except IsolatedExecutionFailed:
            self.failed = True
            raise

    async def _next_record(self) -> bytes:
        record = bytearray()
        while True:
            status, payload = await self._reader.frame()
            if status == _IPC_STATUS_ITEM_PART and payload:
                record += payload
                if len(record) > self._max_bytes:
                    raise IsolatedExecutionFailed("isolated BFF stream item is too large")
                continue
            if status == _IPC_STATUS_ITEM:
                record += payload
                if len(record) > self._max_bytes:
                    raise IsolatedExecutionFailed("isolated BFF stream item is too large")
                if not self._invocation.raw:
                    self._check_line(record)
                return bytes(record)
            if record:
                raise IsolatedExecutionFailed("isolated BFF stream item was cut short")
            if status == _IPC_STATUS_END and not payload:
                self._ended = True
                raise StopAsyncIteration
            if status == _IPC_STATUS_RESULT_LIMIT:
                self.limit_violation = self._parse_violation(payload)
                self._ended = True
                raise StopAsyncIteration
            raise IsolatedExecutionFailed("isolated BFF stream failed")

    @staticmethod
    def _check_line(record: bytearray) -> None:
        if not record.endswith(b"\n") or record.count(b"\n") != 1:
            raise IsolatedExecutionFailed("invalid isolated BFF stream record")
        try:
            record.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise IsolatedExecutionFailed("invalid isolated BFF stream record") from exc

    def _parse_violation(self, payload: bytes) -> LimitViolation | None:
        if not payload or len(payload) > _IPC_LIMIT_DIAGNOSTIC_BYTES:
            return None
        try:
            data = json.loads(payload, object_pairs_hook=_unique_json_object,
                              parse_constant=_reject_json_constant)
            violation = LimitViolation(**data)
        except (TypeError, ValueError, UnicodeDecodeError):
            return None
        limits = self._invocation.stream_limits or {}
        expected = {"BFF_STREAM_MAX_BYTES": limits.get("max_bytes"),
                    "BFF_STREAM_MAX_ITEMS": limits.get("max_items"),
                    "BFF_RESULT_MAX_DEPTH": limits.get("max_depth")}
        if violation.setting not in expected or violation.limit != expected[violation.setting]:
            return None
        return violation

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        subject = self._invocation.subject
        try:
            _close_isolated_connection(self._receiving)
            # Signal now, without awaiting: on a disconnect the caller's task
            # is already cancelled, and anyio cancels every later await too.
            try:
                if self._process.is_alive():
                    self._process.terminate()
            except (AssertionError, AttributeError, OSError, ValueError):
                pass
            # Reaping (and SIGKILL if SIGTERM is ignored) finishes in a thread
            # that cancellation cannot stop; the slot is freed when it does.
            # run_in_executor submits at once, so the reap happens even if
            # the loop is shutting down and never runs another task.
            reaping = asyncio.get_running_loop().run_in_executor(
                None, _terminate_and_reap_process, self._process)
        except BaseException:
            self._executor._release(subject)
            raise
        reaping.add_done_callback(lambda _task: self._executor._release(subject))
        await asyncio.shield(reaping)


class ProcessIsolatedBFFExecutor:
    """Spawn one resource-limited child per call and terminate it on timeout."""

    def __init__(
        self,
        *,
        max_concurrency: int,
        max_per_user: int,
        cpu_seconds: float,
        memory_bytes: int,
        result_max_bytes: int,
        result_max_depth: int,
        result_max_items: int,
        start_method: str = "spawn",
    ):
        if min(
            max_concurrency,
            max_per_user,
            cpu_seconds,
            memory_bytes,
            result_max_bytes,
            result_max_depth,
            result_max_items,
        ) <= 0:
            raise ValueError("isolated BFF limits must be greater than zero")
        self.max_concurrency = max_concurrency
        self.max_per_user = max_per_user
        self.cpu_seconds = cpu_seconds
        self.memory_bytes = memory_bytes
        self.result_max_bytes = result_max_bytes
        self.result_max_depth = result_max_depth
        self.result_max_items = result_max_items
        self._context = multiprocessing.get_context(start_method)
        self._capacity = threading.BoundedSemaphore(max_concurrency)
        self._user_counts: dict[str, int] = {}
        self._user_lock = threading.Lock()

    def _acquire(self, subject: str) -> None:
        if not self._capacity.acquire(blocking=False):
            raise IsolatedExecutionRejected("isolated BFF process capacity is full")
        with self._user_lock:
            current = self._user_counts.get(subject, 0)
            if current >= self.max_per_user:
                self._capacity.release()
                raise IsolatedExecutionRejected("isolated BFF per-identity capacity is full", reason="per-user")
            self._user_counts[subject] = current + 1

    def _release(self, subject: str) -> None:
        with self._user_lock:
            remaining = self._user_counts.get(subject, 1) - 1
            if remaining > 0:
                self._user_counts[subject] = remaining
            else:
                self._user_counts.pop(subject, None)
        self._capacity.release()

    def _start_child(self, invocation: IsolatedBFFInvocation, options: dict[str, Any]):
        """Start one child; return its result connection and process handle."""
        receiving, sending = self._context.Pipe(duplex=False)
        process = None
        try:
            process = self._context.Process(
                target=_isolated_worker,
                args=(sending, invocation),
                kwargs=options,
                daemon=True,
            )
            process.start()
        except BaseException:
            _close_isolated_connection(receiving)
            _terminate_and_reap_process(process)
            raise
        finally:
            sending.close()
        return receiving, process

    def _child_options(self, invocation: IsolatedBFFInvocation) -> dict[str, Any]:
        return {
            "cpu_seconds": self.cpu_seconds if invocation.cpu_seconds is None else invocation.cpu_seconds,
            "memory_bytes": self.memory_bytes,
            **{
                name: getattr(self, name)
                if getattr(invocation, name) is None
                else getattr(invocation, name)
                for name in ("result_max_bytes", "result_max_depth", "result_max_items")
            },
        }

    async def open_stream(self, invocation: IsolatedBFFInvocation) -> IsolatedBFFStream:
        """Start a child for a @bff_stream call and wait, within the call timeout, for it to start."""
        if invocation.stream_limits is None:
            raise ValueError("open_stream needs stream_limits")
        # One deadline covers launching the child and waiting for it to start.
        deadline = time.monotonic() + invocation.wall_time_seconds
        self._acquire(invocation.subject)
        try:
            launching = _LAUNCH_THREADS.submit(
                self._start_child, invocation, self._child_options(invocation))
        except BaseException:
            self._release(invocation.subject)
            raise
        try:
            receiving, process = await asyncio.wait_for(
                asyncio.wrap_future(launching), max(0.0, deadline - time.monotonic()))
        except BaseException as exc:
            # Timed out or cancelled while launching: the launch thread may
            # still start a child, so stop it before the slot is freed.
            self._abandon_launch(launching, invocation.subject)
            if isinstance(exc, asyncio.TimeoutError):
                raise IsolatedExecutionTimeout("isolated BFF call timed out") from None
            raise
        stream = IsolatedBFFStream(self, invocation, receiving, process)
        try:
            await stream._wait_started(max(0.0, deadline - time.monotonic()))
        except BaseException:
            await stream.aclose()
            raise
        return stream

    def _abandon_launch(self, launching: concurrent.futures.Future, subject: str) -> None:
        """Once a launch nobody waits for ends, stop its child, then free its slot."""

        def finish() -> None:
            try:
                try:
                    receiving, process = launching.result()
                except BaseException:  # noqa: BLE001 - cancelled or failed: no child to stop
                    return
                _close_isolated_connection(receiving)
                _terminate_and_reap_process(process)
            finally:
                self._release(subject)

        # Queued behind the launch it waits for, so it never holds the only
        # thread that launch needs. Submitting doesn't await, so this runs
        # even when the caller's task is already cancelled.
        _LAUNCH_THREADS.submit(finish)

    def execute(self, invocation: IsolatedBFFInvocation) -> bytes:
        result_limits = {
            name: getattr(self, name)
            if getattr(invocation, name) is None
            else getattr(invocation, name)
            for name in ("result_max_bytes", "result_max_depth", "result_max_items")
        }
        cpu_seconds = self.cpu_seconds if invocation.cpu_seconds is None else invocation.cpu_seconds
        self._acquire(invocation.subject)
        receiving: Connection | None = None
        process: multiprocessing.Process | None = None
        try:
            deadline = time.monotonic() + invocation.wall_time_seconds
            receiving, process = self._start_child(invocation, {
                "cpu_seconds": cpu_seconds,
                "memory_bytes": self.memory_bytes,
                **result_limits,
            })
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise IsolatedExecutionTimeout("isolated BFF call timed out")
                if receiving.poll(min(0.05, remaining)):
                    try:
                        message = receiving.recv_bytes(
                            max(result_limits["result_max_bytes"], _IPC_LIMIT_DIAGNOSTIC_BYTES) + _IPC_HEADER_BYTES
                        )
                    except (EOFError, OSError) as exc:
                        _raise_if_out_of_cpu(process, cpu_seconds)
                        raise IsolatedExecutionFailed(
                            "invalid isolated BFF response"
                        ) from exc
                    status, payload = _decode_isolated_message(
                        message,
                        **result_limits,
                    )
                    process.join(timeout=0.1)
                    if status == _IPC_STATUS_OK:
                        return payload
                    if status == _IPC_STATUS_RESULT_LIMIT:
                        if payload:
                            raise BFFResultLimitExceeded(LimitViolation(**json.loads(payload)))
                        raise BFFResultLimitExceeded("BFF result limit exceeded")
                    raise IsolatedExecutionFailed("isolated BFF call failed")
                if not process.is_alive():
                    _raise_if_out_of_cpu(process, cpu_seconds)
                    raise IsolatedExecutionFailed("isolated BFF process exited")
        finally:
            try:
                _close_isolated_connection(receiving)
                _terminate_and_reap_process(process)
            finally:
                self._release(invocation.subject)

    @property
    def active_users(self) -> dict[str, int]:
        with self._user_lock:
            return dict(self._user_counts)


class SandboxedBFFExecutor(ProcessIsolatedBFFExecutor):
    """Experimental: fork confined children from a secret-free fork server."""

    def __init__(self, *, scratch_path: str, policy=None, scratch_max_bytes: int | None = None,
                 scratch_max_files: int | None = None, import_paths=None, **options):
        from pytincture.backend.sandbox import SCRATCH_MAX_BYTES, SCRATCH_MAX_FILES, import_path_list

        super().__init__(**options)
        self._scratch_path = scratch_path
        self._policy = policy
        # Release code folders, importable only inside the confined fork server.
        self._import_paths = import_path_list(import_paths)
        self._scratch_limits = {
            "scratch_max_bytes": SCRATCH_MAX_BYTES if scratch_max_bytes is None else scratch_max_bytes,
            "scratch_max_files": SCRATCH_MAX_FILES if scratch_max_files is None else scratch_max_files,
        }
        for name, value in self._scratch_limits.items():
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        # A fork server is confined to one code folder, so keep one per folder.
        self._servers: dict[str, Any] = {}
        self._servers_lock = threading.Lock()

    def _start_child(self, invocation: IsolatedBFFInvocation, options: dict[str, Any]):
        from pytincture.backend.sandbox import SandboxForkServer

        with self._servers_lock:
            server = self._servers.get(invocation.modules_root)
            if server is None:
                server = SandboxForkServer(self._scratch_path, policy=self._policy,
                                           modules_root=invocation.modules_root,
                                           import_paths=self._import_paths,
                                           **self._scratch_limits)
                self._servers[invocation.modules_root] = server
        return server.launch(invocation, options)
