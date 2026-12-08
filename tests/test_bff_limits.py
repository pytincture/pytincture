import asyncio
import sys
import textwrap
import time
import types

import pytest
from fastapi.testclient import TestClient

from pytincture import PytinctureConfig, create_app
from pytincture.backend import bff
from pytincture.backend.bff import BFFRegistry, LIMIT_EXCEEDS_CEILING
from pytincture.backend.bff_manifest import build_bff_manifest
from pytincture.backend.limit_overrides import (
    CEILING_REQUIRED,
    LIMITS,
    LimitPolicy,
    canonical_limit_ceilings,
    parse_limit_ceilings,
    parse_limits,
)
from pytincture.browser_build import _bff_stub
from pytincture.dataclass import bff_limits, generate_stub_classes, get_bff_manifest
from pytincture.microapps.browser_wheel import _BRIDGE

MIB = 1024 * 1024
HIGH = {
    "request_max_depth": 64, "request_max_items": 1000, "result_max_bytes": "1MiB",
    "result_max_depth": 64, "call_timeout_seconds": 60, "stream_max_items": 1000,
}
HEADER = "from pytincture.dataclass import backend_for_frontend, bff_limits, bff_stream\n"


def write(root, body, name="demo.py"):
    path = root / name
    path.write_text(HEADER + textwrap.dedent(body))
    return path


def manifest(root, body):
    return get_bff_manifest(str(write(root, body)))


def client(root, **config):
    app = create_app(PytinctureConfig(modules_path=str(root), **config))
    return TestClient(app, base_url="https://127.0.0.1", client=("127.0.0.1", 50000))


def call(http, method, *args, cls="Demo"):
    return http.post(
        f"/demo/classcall/demo.py/{cls}/{method}", json={"args": list(args), "kwargs": {}}
    )


# Declarations ---------------------------------------------------------------


def test_method_overrides_class_and_inherits_the_rest(tmp_path):
    found = manifest(tmp_path, """
        @backend_for_frontend
        @bff_limits(result_max_bytes="2MiB", result_max_items=5)
        class Demo:
            VERSION = 1
            @bff_limits(result_max_bytes="1KiB")
            def narrow(self): pass
            def inherits(self): pass

        @backend_for_frontend
        class Plain:
            def call(self): pass
    """)
    assert found[("Demo", "narrow")]["limits"] == {
        "result_max_bytes": 1024, "result_max_items": 5,
    }
    expected = {"result_max_bytes": 2 * MIB, "result_max_items": 5}
    assert found[("Demo", "inherits")]["limits"] == expected
    assert found[("Demo", "VERSION")]["limits"] == expected
    assert found[("Plain", "call")]["limits"] == {}


@pytest.mark.parametrize("value,expected", [
    (7, 7), ("7B", 7), ("2KiB", 2048), ("200MiB", 200 * MIB), ("1GiB", 1024 * MIB),
])
def test_sizes(value, expected):
    assert parse_limits({"result_max_bytes": value}) == {"result_max_bytes": expected}


@pytest.mark.parametrize("limits", [
    {"result_max_bytes": "200MB"}, {"result_max_bytes": "1.5MiB"},
    {"result_max_bytes": "-1MiB"}, {"result_max_bytes": "0MiB"},
    {"result_max_bytes": 0}, {"result_max_bytes": True}, {"result_max_bytes": 1.0},
    {"result_max_items": "5"}, {"call_timeout_seconds": "5"},
    {"call_timeout_seconds": float("inf")}, {"call_timeout_seconds": float("nan")},
    {"call_timeout_seconds": 0}, {"call_timeout_seconds": True},
    {"request_ingress_max_queue": 1}, {"max_concurrency": 1},
])
def test_invalid_limits_are_rejected_by_parser_and_decorator(limits):
    with pytest.raises(ValueError):
        parse_limits(limits)
    with pytest.raises(ValueError):
        bff_limits(**limits)


@pytest.mark.parametrize("decorator", [
    "@bff_limits", "@bff_limits()", "@bff_limits(5)",
    "@bff_limits(result_max_bytes=200 * 1024)", "@bff_limits(result_max_bytes=SIZE)",
    "@bff_limits(**{'result_max_bytes': 5})", "@bff_limits(max_concurrency=5)",
    "@bff_limits(result_max_items=5)\n    @bff_limits(result_max_bytes=5)",
])
def test_invalid_declarations_reject_the_file(tmp_path, decorator):
    (tmp_path / "demo.py").write_text(
        HEADER + "SIZE = 5\n@backend_for_frontend\nclass Demo:\n"
        f"    {decorator}\n    def call(self): pass\n"
    )
    registry = BFFRegistry(str(tmp_path))
    assert registry.operations == {}
    assert registry.failures == {"demo.py": "invalid_bff_manifest"}


def test_lookalike_decorators_do_not_declare_limits(tmp_path):
    (tmp_path / "demo.py").write_text(
        "from pytincture.dataclass import backend_for_frontend\n"
        "def bff_limits(**limits): return lambda target: target\n"
        "@backend_for_frontend\nclass Demo:\n"
        "    @bff_limits(result_max_bytes=1)\n    def call(self): pass\n"
    )
    assert get_bff_manifest(str(tmp_path / "demo.py"))[("Demo", "call")]["limits"] == {}


def test_decorator_leaves_the_target_unchanged():
    def target():
        return 1
    assert bff_limits(result_max_items=5)(target) is target
    assert vars(target) == {}


# Ceilings -------------------------------------------------------------------


def test_only_configured_ceilings_are_returned():
    assert parse_limit_ceilings(None) == parse_limit_ceilings("") == {}
    assert parse_limit_ceilings('{"result_max_bytes": "500MiB"}') == {
        "result_max_bytes": 500 * MIB,
    }
    config = PytinctureConfig(bff_limit_ceilings={"result_max_bytes": "500MiB"})
    again = PytinctureConfig.from_env(config.to_environ())
    assert again.bff_limit_ceilings == config.bff_limit_ceilings
    assert canonical_limit_ceilings("") == canonical_limit_ceilings(None) == ""


@pytest.mark.parametrize("value", [
    "[]", "not json", "5", '{"unknown": 1}', '{"result_max_bytes": 0}',
    '{"result_max_depth": 129}', '{"call_timeout_seconds": NaN}',
])
def test_invalid_ceilings_fail_configuration(value):
    with pytest.raises(ValueError):
        PytinctureConfig(bff_limit_ceilings=value)


def test_without_a_ceiling_a_declaration_may_raise_the_global_value():
    values = {limit.setting: 200 for limit in LIMITS.values()}
    policy = LimitPolicy(values.__getitem__, {"result_max_bytes": 400})
    assert policy.violations({"limits": {"result_max_items": 202}}) == []
    assert policy.resolve({"limits": {"result_max_items": 202}}).result_max_items == 202
    for name in LIMITS.keys() - {"result_max_bytes"} - CEILING_REQUIRED:
        if name.endswith("_max_depth"):
            continue
        assert policy.violations({"limits": {name: 10**9}}) == [], name
    # Only the configured ceiling caps its own limit.
    assert len(policy.violations({"limits": {"result_max_bytes": 401}})) == 1


def test_depth_stays_capped_without_a_ceiling():
    values = {limit.setting: 32 for limit in LIMITS.values()}
    policy = LimitPolicy(values.__getitem__, {})
    for name in ("request_max_depth", "result_max_depth"):
        assert policy.violations({"limits": {name: 128}}) == []
        assert len(policy.violations({"limits": {name: 129}})) == 1


def test_policy_bounds():
    values = {limit.setting: 10 for limit in LIMITS.values()}
    ceilings = {name: 40 for name in LIMITS}
    policy = LimitPolicy(values.__getitem__, ceilings)
    assert policy.resolve({}).result_max_items == 10
    assert policy.resolve({"limits": {"result_max_items": 40}}).result_max_items == 40
    assert policy.resolve({"limits": {"result_max_items": 1}}).result_max_items == 1
    # The backstop holds even if validation was bypassed.
    assert policy.resolve({"limits": {"result_max_items": 41}}).result_max_items == 40
    assert policy.violations({"limits": {"result_max_items": 40}}) == []
    assert len(policy.violations({"limits": {"result_max_items": 41}})) == 1
    # A ceiling below the global value has no effect.
    values["BFF_RESULT_MAX_ITEMS"] = 100
    assert policy.violations({"limits": {"result_max_items": 100}}) == []
    lower = LimitPolicy(values.__getitem__, ceilings, lower_only=True)
    assert lower.violations({"limits": {"call_timeout_seconds": 10}}) == []
    assert len(lower.violations({"limits": {"call_timeout_seconds": 11}})) == 1
    # Lower-only also holds for limits without a ceiling.
    bare = LimitPolicy(values.__getitem__, {}, lower_only=True)
    assert len(bare.violations({"limits": {"result_max_items": 101}})) == 1


OVER = """
    @backend_for_frontend
    class Demo:
        def __init__(self, _user): pass
        @bff_limits(result_max_bytes="201MiB", call_timeout_seconds=121)
        def big(self): return 1
        def ok(self): return 1
"""
# Ceilings just below OVER's declarations.
LOW = {"result_max_bytes": "200MiB", "call_timeout_seconds": 120}


def test_startup_lists_every_violation(tmp_path):
    write(tmp_path, OVER)
    with pytest.raises(RuntimeError) as caught:
        with client(tmp_path, bff_limit_ceilings=LOW):
            pass
    message = str(caught.value)
    assert "demo.py:Demo.big: result_max_bytes=210763776 exceeds 209715200" in message
    assert "demo.py:Demo.big: call_timeout_seconds=121.0 exceeds 120" in message


def test_declarations_raise_global_values_without_ceilings(tmp_path):
    write(tmp_path, OVER)
    with client(tmp_path) as http:
        assert call(http, "big").json() == 1


def test_operator_ceiling_allows_the_same_declaration(tmp_path):
    write(tmp_path, OVER)
    ceilings = {"result_max_bytes": "1GiB", "call_timeout_seconds": 300}
    with client(tmp_path, bff_limit_ceilings=ceilings) as http:
        assert call(http, "big").json() == 1


def test_a_ceiling_caps_only_its_own_limit(tmp_path):
    write(tmp_path, OVER)
    with pytest.raises(RuntimeError) as caught:
        with client(tmp_path, bff_limit_ceilings={"call_timeout_seconds": 60}):
            pass
    assert "call_timeout_seconds" in str(caught.value)
    assert "result_max_bytes" not in str(caught.value)


@pytest.mark.parametrize("prebuilt", [False, True])
def test_startup_reads_each_source_once(tmp_path, monkeypatch, prebuilt):
    root = tmp_path / "app"
    root.mkdir()
    write(root, OVER)
    config = {"bff_limit_ceilings": {"result_max_bytes": "1GiB", "call_timeout_seconds": 300}}
    if prebuilt:
        config["bff_prebuilt_manifest"] = str(build_bff_manifest(root, tmp_path / "bff.json"))
    reads = []
    original = bff.read_contained_file

    def tracked(base, name, **kwargs):
        reads.append(name)
        return original(base, name, **kwargs)

    application = client(root, **config)  # Creating the app scans once already.
    monkeypatch.setattr(bff, "read_contained_file", tracked)
    with application:
        pass
    assert reads == ["demo.py"]


def test_reload_rejects_only_the_offending_file_until_fixed(tmp_path):
    (tmp_path / "demo.py").write_text("from one import One\nfrom two import Two\n")
    body = """
        @backend_for_frontend
        class {name}:
            def __init__(self, _user): pass
            @bff_limits(result_max_items={items})
            def call(self): return 1
    """
    write(tmp_path, body.format(name="One", items=5), "one.py")
    write(tmp_path, body.format(name="Two", items=5), "two.py")

    def status(http, name):
        return http.post(
            f"/demo/classcall/{name.lower()}.py/{name}/call", json={"args": [], "kwargs": {}}
        ).status_code

    with client(tmp_path, bff_limit_ceilings={"result_max_items": 2_000_000}) as http:
        assert (status(http, "One"), status(http, "Two")) == (200, 200)
        write(tmp_path, body.format(name="One", items=2_000_001), "one.py")
        assert (status(http, "One"), status(http, "Two")) == (404, 200)
        backend = http.app.state.pytincture_backend
        assert backend.BFF_REGISTRY_FAILURES == {"one.py": LIMIT_EXCEEDS_CEILING}
        write(tmp_path, body.format(name="One", items=6), "one.py")
        # Rejected source returns only after an explicit complete rescan.
        backend.reload_bff_registry(str(tmp_path))
        assert (status(http, "One"), status(http, "Two")) == (200, 200)


def test_prebuilt_manifest_round_trips_limits_and_still_checks_ceilings(tmp_path):
    root = tmp_path / "app"
    root.mkdir()
    write(root, OVER)
    target = build_bff_manifest(root, tmp_path / "bff.json")
    registry = BFFRegistry(str(root), prebuilt_manifest=str(target))
    key = ("demo.py", "Demo", "big")
    assert registry.operations[key]["limits"] == {
        "result_max_bytes": 201 * MIB, "call_timeout_seconds": 121.0,
    }
    with pytest.raises(RuntimeError, match="exceed the deployment ceilings"):
        with client(root, bff_prebuilt_manifest=str(target), bff_limit_ceilings=LOW):
            pass


# Enforcement ----------------------------------------------------------------


def test_result_limits_are_raised_and_lowered_per_method(tmp_path):
    write(tmp_path, """
        from fastapi import Response

        def nested(depth):
            value = 1
            for _ in range(depth):
                value = [value]
            return value

        @backend_for_frontend
        class Demo:
            def __init__(self, _user): pass
            def default(self): return "x" * 200
            @bff_limits(result_max_bytes=400)
            def raised(self): return "x" * 200
            @bff_limits(result_max_bytes=400)
            def raised_response(self): return Response(content=b"x" * 200)
            @bff_limits(result_max_bytes=400)
            async def raised_pages(self):
                yield "x" * 100
                yield "x" * 100
            @bff_limits(result_max_bytes=400)
            def still_bounded(self): return "x" * 500
            @bff_limits(result_max_bytes=10)
            def lowered(self): return "x" * 50
            @bff_limits(result_max_items=2)
            def items(self): return [1, 2, 3]
            @bff_limits(result_max_depth=40)
            def deep(self): return nested(36)
            def shallow(self): return nested(36)
    """)
    with client(tmp_path, bff_result_max_bytes=100, bff_limit_ceilings=HIGH) as http:
        assert call(http, "default").status_code == 413
        for name in ("raised", "raised_response", "raised_pages", "deep"):
            assert call(http, name).status_code == 200, name
        assert call(http, "shallow").headers["x-pytincture-limit"] == "BFF_RESULT_MAX_DEPTH"
        bounded = call(http, "still_bounded")
        assert bounded.status_code == 413
        # The global setting name is kept; the value is the one that applied.
        assert bounded.headers["x-pytincture-limit"] == "BFF_RESULT_MAX_BYTES"
        assert bounded.headers["x-pytincture-limit-value"] == "400"
        assert call(http, "lowered").headers["x-pytincture-limit-value"] == "10"
        assert call(http, "items").headers["x-pytincture-limit"] == "BFF_RESULT_MAX_ITEMS"


def test_class_limits_are_enforced_and_method_limits_win(tmp_path):
    write(tmp_path, """
        @backend_for_frontend
        @bff_limits(result_max_bytes=400)
        class Demo:
            def __init__(self, _user): pass
            def inherits(self): return "x" * 200
            @bff_limits(result_max_bytes=50)
            def narrower(self): return "x" * 200
    """)
    with client(tmp_path, bff_result_max_bytes=100, bff_limit_ceilings=HIGH) as http:
        assert call(http, "inherits").status_code == 200
        assert call(http, "narrower").headers["x-pytincture-limit-value"] == "50"


def test_request_shape_limits(tmp_path):
    write(tmp_path, """
        @backend_for_frontend
        class Demo:
            def __init__(self, _user): pass
            def default(self, value): return 1
            @bff_limits(request_max_items=50, request_max_depth=40)
            def raised(self, value): return 1
            @bff_limits(request_max_items=4)
            def lowered(self, value): return 1
    """)
    with client(tmp_path, bff_request_max_items=10, bff_request_max_depth=8, bff_limit_ceilings=HIGH) as http:
        wide, deep = list(range(20)), 1
        for _ in range(20):
            deep = [deep]
        assert call(http, "default", wide).status_code == 400
        assert call(http, "default", deep).status_code == 400
        assert call(http, "raised", wide).status_code == 200
        assert call(http, "raised", deep).status_code == 200
        assert call(http, "lowered", [1, 2, 3, 4]).status_code == 400


def test_request_bytes_stay_global(tmp_path):
    write(tmp_path, """
        @backend_for_frontend
        @bff_limits(request_max_items=50, result_max_bytes="1MiB")
        class Demo:
            def __init__(self, _user): pass
            def call(self, value): return 1
    """)
    with client(tmp_path, bff_request_max_bytes=100) as http:
        assert call(http, "call", "x").status_code == 200
        assert call(http, "call", "x" * 200).headers["x-pytincture-limit"] == "BFF_REQUEST_MAX_BYTES"


@pytest.mark.parametrize("mode", ["event-loop", "worker-thread"])
def test_call_timeouts(tmp_path, mode):
    write(tmp_path, """
        import asyncio
        import time

        @backend_for_frontend
        class Demo:
            def __init__(self, _user): pass
            async def default(self): await asyncio.sleep(0.8); return 1
            @bff_limits(call_timeout_seconds=10)
            async def raised(self): await asyncio.sleep(0.8); return 1
            @bff_limits(call_timeout_seconds=10)
            def raised_sync(self): time.sleep(0.8); return 1
            @bff_limits(call_timeout_seconds=0.2)
            async def lowered(self): await asyncio.sleep(0.4); return 1
    """)
    with client(
        tmp_path, bff_limit_ceilings=HIGH, bff_call_timeout_seconds=0.5, bff_async_execution_mode=mode
    ) as http:
        assert call(http, "default").status_code == 504
        assert call(http, "raised").status_code == 200
        assert call(http, "raised_sync").status_code == 200
        lowered = call(http, "lowered")
        assert lowered.status_code == 504
        assert lowered.headers["x-pytincture-limit-value"] == "0.2"


def test_stream_limits(tmp_path):
    write(tmp_path, """
        import asyncio

        @backend_for_frontend
        class Demo:
            def __init__(self, _user): pass
            @bff_stream()
            async def default(self):
                for index in range(6): yield index
            @bff_limits(stream_max_items=6)
            @bff_stream()
            async def raised(self):
                for index in range(6): yield index
            @bff_limits(stream_max_items=2)
            @bff_stream()
            async def lowered(self):
                for index in range(6): yield index
            @bff_limits(stream_max_bytes=6, stream_max_items=6)
            @bff_stream()
            async def few_bytes(self):
                for index in range(6): yield index
            @bff_limits(stream_idle_timeout_seconds=0.1, stream_max_items=6)
            @bff_stream()
            async def idle(self):
                yield 0
                await asyncio.sleep(1)
                yield 1
            @bff_limits(stream_max_seconds=0.2, stream_max_items=100)
            @bff_stream()
            async def short(self):
                for index in range(100):
                    yield index
                    await asyncio.sleep(0.05)
    """)
    def lines(http, name):
        return call(http, name).text.split()

    with client(tmp_path, bff_stream_max_items=4, bff_limit_ceilings=HIGH) as http:
        assert len(lines(http, "default")) == 4
        assert len(lines(http, "raised")) == 6
        assert len(lines(http, "lowered")) == 2
        assert 0 < len(lines(http, "few_bytes")) < 6
        assert lines(http, "idle") == ["0"]
        assert 0 < len(lines(http, "short")) < 100


def test_isolated_mode_applies_declared_result_limits(tmp_path):
    write(tmp_path, """
        import time

        @backend_for_frontend
        class Demo:
            def __init__(self, _user): pass
            def default(self): return "x" * 2000
            @bff_limits(result_max_bytes=4000)
            def raised(self): return "x" * 2000
            @bff_limits(result_max_bytes=50)
            def lowered(self): return "x" * 100
            @bff_limits(call_timeout_seconds=0.3)
            def slow(self): time.sleep(30)
    """)
    with client(
        tmp_path, bff_limit_ceilings=HIGH, bff_execution_mode="isolated-process", bff_result_max_bytes=1000,
    ) as http:
        assert call(http, "default").headers["x-pytincture-limit-value"] == "1000"
        raised = call(http, "raised")
        assert raised.status_code == 200, raised.text
        lowered = call(http, "lowered")
        assert (lowered.status_code, lowered.headers["x-pytincture-limit-value"]) == (413, "50")
        assert call(http, "slow").status_code == 504


UPLOADS = """
    @backend_for_frontend
    class Demo:
        def __init__(self, _user): pass
        def plain(self, data: str): return len(data)
        @bff_limits(request_max_bytes="1KiB")
        def small(self, data: str): return len(data)
        @bff_limits(request_max_bytes="12MiB")
        def big(self, data: str): return len(data)
"""


def test_a_lowered_upload_limit_applies(tmp_path):
    write(tmp_path, UPLOADS.replace('@bff_limits(request_max_bytes="12MiB")', ""))
    with client(tmp_path) as http:
        assert call(http, "plain", "x" * 2048).json() == 2048
        response = call(http, "small", "x" * 2048)
        assert response.status_code == 413
        assert response.headers["x-pytincture-limit"] == "BFF_REQUEST_MAX_BYTES"
        assert response.headers["x-pytincture-limit-value"] == "1024"


def test_raising_the_upload_limit_needs_a_ceiling(tmp_path):
    write(tmp_path, UPLOADS)
    with pytest.raises(RuntimeError) as caught:
        with client(tmp_path):
            pass
    assert "request_max_bytes=12582912 exceeds 8388608 (BFF_REQUEST_MAX_BYTES)" in str(caught.value)


def test_an_upload_ceiling_cannot_exceed_the_request_body_limit():
    with pytest.raises(ValueError, match="request_max_bytes cannot exceed max_request_body_bytes"):
        PytinctureConfig(bff_limit_ceilings={"request_max_bytes": "32MiB"})
    PytinctureConfig(bff_limit_ceilings={"request_max_bytes": "16MiB"})


def test_a_declaration_above_the_request_body_limit_fails_startup(tmp_path):
    write(tmp_path, UPLOADS.replace("12MiB", "20MiB"))
    with pytest.raises(RuntimeError) as caught:
        with client(tmp_path, bff_limit_ceilings={"request_max_bytes": "16MiB"}):
            pass
    assert "request_max_bytes=20971520 exceeds 16777216" in str(caught.value)


def test_the_request_body_limit_caps_declarations_whatever_the_ceiling():
    settings = {"BFF_REQUEST_MAX_BYTES": 8 * MIB, "MAX_REQUEST_BODY_BYTES": 16 * MIB}
    policy = LimitPolicy(settings.__getitem__, {"request_max_bytes": 32 * MIB},
                         hard_caps={"request_max_bytes": "MAX_REQUEST_BODY_BYTES"})
    assert policy.violations({"limits": {"request_max_bytes": 20 * MIB}}) == [
        "request_max_bytes=20971520 exceeds 16777216 (MAX_REQUEST_BODY_BYTES, the server's hard cap)"]
    assert policy.violations({"limits": {"request_max_bytes": 40 * MIB}}) == [
        "request_max_bytes=41943040 exceeds 33554432 (BFF_REQUEST_MAX_BYTES)"]
    assert policy.violations({"limits": {"request_max_bytes": 16 * MIB}}) == []
    assert policy.ceiling("request_max_bytes") == 16 * MIB


UPLOAD_SETTINGS = {**{limit.setting: 1000 for limit in LIMITS.values()},
                   "BFF_REQUEST_MAX_BYTES": 8 * MIB, "BFF_REQUEST_INGRESS_TIMEOUT_SECONDS": 30.0,
                   "MAX_REQUEST_BODY_BYTES": 16 * MIB}


def upload_policy(ceilings):
    return LimitPolicy(UPLOAD_SETTINGS.__getitem__, parse_limit_ceilings(ceilings),
                       hard_caps={"request_max_bytes": "MAX_REQUEST_BODY_BYTES"})


def test_raising_an_upload_limit_needs_its_own_ceiling_entry():
    policy = upload_policy({"result_max_bytes": "1MiB"})  # an entry for another limit
    assert policy.violations({"limits": {"request_max_bytes": 12 * MIB}}) == [
        "request_max_bytes=12582912 exceeds 8388608 (BFF_REQUEST_MAX_BYTES); "
        "raising it needs a request_max_bytes entry in BFF_LIMIT_CEILINGS"]
    assert policy.violations({"limits": {"request_ingress_timeout_seconds": 60.0}}) == [
        "request_ingress_timeout_seconds=60.0 exceeds 30.0 (BFF_REQUEST_INGRESS_TIMEOUT_SECONDS); "
        "raising it needs a request_ingress_timeout_seconds entry in BFF_LIMIT_CEILINGS"]
    # An ordinary limit still rises without a ceiling.
    assert policy.violations({"limits": {"result_max_items": 2_000_000}}) == []


def test_an_upload_ceiling_entry_allows_raising_up_to_it():
    policy = upload_policy({"request_max_bytes": "12MiB", "request_ingress_timeout_seconds": 60})
    raised = {"limits": {"request_max_bytes": 12 * MIB, "request_ingress_timeout_seconds": 60.0}}
    assert policy.violations(raised) == []
    limits = policy.resolve(raised)
    assert (limits.request_max_bytes, limits.request_ingress_timeout_seconds) == (12 * MIB, 60.0)
    over = {"limits": {"request_max_bytes": 12 * MIB + 1, "request_ingress_timeout_seconds": 61.0}}
    assert len(policy.violations(over)) == 2


def test_upload_limits_can_be_lowered_without_an_entry():
    policy = upload_policy({})
    lowered = {"limits": {"request_max_bytes": 1024, "request_ingress_timeout_seconds": 5.0}}
    assert policy.violations(lowered) == []
    limits = policy.resolve(lowered)
    assert (limits.request_max_bytes, limits.request_ingress_timeout_seconds) == (1024, 5.0)


def test_20_mib_fails_startup_without_a_ceiling(tmp_path):
    # With ordinary limits free to rise, the upload rule and the hard cap both
    # still stop a declaration the server could never accept.
    write(tmp_path, UPLOADS.replace("12MiB", "20MiB"))
    with pytest.raises(RuntimeError) as caught:
        with client(tmp_path):
            pass
    assert "request_max_bytes=20971520 exceeds 8388608 (BFF_REQUEST_MAX_BYTES); raising it needs" in str(caught.value)


def test_raising_the_upload_timeout_needs_a_ceiling_at_startup(tmp_path):
    write(tmp_path, UPLOADS.replace('request_max_bytes="12MiB"', "request_ingress_timeout_seconds=60"))
    with pytest.raises(RuntimeError) as caught:
        with client(tmp_path):
            pass
    assert "request_ingress_timeout_seconds=60.0 exceeds" in str(caught.value)
    with client(tmp_path, bff_limit_ceilings={"request_ingress_timeout_seconds": 60}):
        pass

CPU_BOUND = """
    import time

    def burn(seconds):
        while time.process_time() < seconds:
            pass
        return "done"

    @backend_for_frontend
    class Demo:
        def __init__(self, _user): pass
        def plain(self): return burn(2)
        @bff_limits(isolated_cpu_seconds=4)
        def raised(self): return burn(2)
        @bff_limits(isolated_cpu_seconds=1)
        def lowered(self): return burn(2)
"""


def cpu_outcome(http, method):
    response = call(http, method)
    if response.status_code == 200:
        return response.json()
    return (response.status_code, response.headers.get("x-pytincture-limit"),
            response.headers.get("x-pytincture-limit-value"))


def test_isolated_cpu_limit_is_raised_and_lowered_per_method(tmp_path):
    write(tmp_path, CPU_BOUND)
    with client(tmp_path, bff_execution_mode="isolated-process", bff_isolated_cpu_seconds=1,
                bff_limit_ceilings={"isolated_cpu_seconds": 4}) as http:
        assert cpu_outcome(http, "plain") == (504, "BFF_ISOLATED_CPU_SECONDS", "1")
        assert cpu_outcome(http, "raised") == "done"
    write(tmp_path, CPU_BOUND)
    with client(tmp_path, bff_execution_mode="isolated-process", bff_isolated_cpu_seconds=4) as http:
        assert cpu_outcome(http, "plain") == "done"
        assert cpu_outcome(http, "lowered") == (504, "BFF_ISOLATED_CPU_SECONDS", "1")


def test_other_child_exits_stay_generic_failures(tmp_path):
    write(tmp_path, """
        import os

        @backend_for_frontend
        class Demo:
            def __init__(self, _user): pass
            def dies(self): os._exit(3)
    """)
    with client(tmp_path, bff_execution_mode="isolated-process") as http:
        with pytest.raises(RuntimeError, match="Isolated BFF execution failed"):
            call(http, "dies")


def test_the_isolated_cpu_limit_rises_without_a_ceiling(tmp_path):
    # Like other non-upload limits, BFF_LIMIT_CEILINGS is optional (#447).
    write(tmp_path, CPU_BOUND)
    with client(tmp_path, bff_execution_mode="isolated-process", bff_isolated_cpu_seconds=1) as http:
        assert cpu_outcome(http, "raised") == "done"


def test_lower_only_refuses_a_raised_isolated_cpu_limit(tmp_path):
    write(tmp_path, CPU_BOUND)
    with pytest.raises(RuntimeError) as caught:
        with client(tmp_path, bff_execution_mode="isolated-process", bff_isolated_cpu_seconds=1,
                    bff_limits_lower_only=True, bff_limit_ceilings={"isolated_cpu_seconds": 4}):
            pass
    assert "isolated_cpu_seconds=4.0 exceeds 1.0 (BFF_ISOLATED_CPU_SECONDS)" in str(caught.value)


def test_maximum_configurable_depth_is_safe(tmp_path):
    write(tmp_path, """
        @backend_for_frontend
        class Demo:
            def __init__(self, _user): pass
            @bff_limits(request_max_depth=128, result_max_depth=128)
            def echo(self, value): return value
    """)
    value = 1
    for _ in range(120):
        value = [value]
    ceilings = {"request_max_depth": 128, "result_max_depth": 128}
    with client(tmp_path, bff_limit_ceilings=ceilings) as http:
        response = call(http, "echo", value)
        assert response.status_code == 200, response.text
        assert response.json() == value


# Browser proxies ------------------------------------------------------------


STUB_SOURCE = """
    @backend_for_frontend
    class Demo:
        async def plain(self): pass
        @bff_limits(call_timeout_seconds=100)
        async def slow(self): pass
        @bff_limits(call_timeout_seconds=5)
        async def quick(self): pass
        @bff_limits(stream_idle_timeout_seconds=90)
        @bff_stream()
        async def rows(self):
            yield 1
"""


def stub(tmp_path, monkeypatch):
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    return generate_stub_classes(
        str(write(tmp_path, STUB_SOURCE)), "example.com", "https", application="demo"
    )


class _Proxy:
    """Run generated Pyodide proxies against a fake page."""

    def __init__(self, monkeypatch, source, page=None):
        window = types.SimpleNamespace(location=types.SimpleNamespace(href="https://h/demo"))
        if page is not None:
            setattr(window, "__pytinctureBffTimeouts", types.SimpleNamespace(**page))
        js = types.ModuleType("js")
        js.AbortController = types.SimpleNamespace(
            new=lambda: types.SimpleNamespace(signal=None, abort=lambda: None)
        )
        js.window = window
        js.document = types.SimpleNamespace(cookie="")
        js.XMLHttpRequest = object
        ffi = types.ModuleType("pyodide.ffi")
        ffi.to_js = lambda value, **_kwargs: value
        for name, module in (("js", js), ("pyodide", types.ModuleType("pyodide")), ("pyodide.ffi", ffi)):
            monkeypatch.setitem(sys.modules, name, module)
        namespace = {}
        exec(compile(source, "stub", "exec"), namespace)
        self.js, self.demo, self.namespace = js, namespace["Demo"](), namespace

    def waits(self):
        return {
            name: self.demo._pytincture_wait_seconds(f"/demo/classcall/demo.py/Demo/{name}")
            for name in ("plain", "slow", "quick", "rows")
        }


def test_proxies_outwait_the_server(tmp_path, monkeypatch):
    monkeypatch.delenv("BFF_CALL_TIMEOUT_SECONDS", raising=False)
    proxy = _Proxy(monkeypatch, stub(tmp_path, monkeypatch))
    assert proxy.waits() == {"plain": 35.0, "slow": 105.0, "quick": 35.0, "rows": 95.0}
    assert proxy.demo._pytincture_wait_seconds() == 35.0


def test_prebuilt_proxies_follow_the_page_instead_of_the_build(tmp_path, monkeypatch):
    monkeypatch.setenv("BFF_CALL_TIMEOUT_SECONDS", "60")
    source = stub(tmp_path, monkeypatch)
    # Standalone pages supply nothing, so the build's own value applies.
    assert _Proxy(monkeypatch, source).waits()["plain"] == 65.0
    raised = _Proxy(monkeypatch, source, {"callSeconds": 120, "streamIdleSeconds": 200})
    # A declared limit still wins, except where it was left to the deployment.
    assert raised.waits() == {"plain": 125.0, "slow": 105.0, "quick": 35.0, "rows": 125.0}
    lowered = _Proxy(monkeypatch, source, {"callSeconds": 40, "streamIdleSeconds": 10})
    assert lowered.waits()["plain"] == 45.0


@pytest.mark.parametrize("value", [None, "x", 0, -1, float("nan"), float("inf")])
def test_invalid_page_timeouts_fall_back_to_the_build(tmp_path, monkeypatch, value):
    monkeypatch.delenv("BFF_CALL_TIMEOUT_SECONDS", raising=False)
    page = {"callSeconds": value, "streamIdleSeconds": value}
    waits = _Proxy(monkeypatch, stub(tmp_path, monkeypatch), page).waits()
    assert waits == {"plain": 35.0, "slow": 105.0, "quick": 35.0, "rows": 95.0}


def test_undeclared_streams_follow_the_page_idle_timeout(tmp_path, monkeypatch):
    path = write(tmp_path, """
        @backend_for_frontend
        class Demo:
            @bff_stream()
            async def rows(self): yield 1
    """)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    source = generate_stub_classes(str(path), "example.com", "https", application="demo")
    proxy = _Proxy(monkeypatch, source, {"callSeconds": 30, "streamIdleSeconds": 90})
    assert proxy.waits()["rows"] == 95.0


def test_page_supplies_the_current_deployment_timeouts(tmp_path):
    (tmp_path / "demo.py").write_text("from dhxpyt.layout import MainWindow\nclass Demo(MainWindow): pass\n")
    with client(tmp_path, bff_call_timeout_seconds=90, bff_stream_idle_timeout_seconds=45) as http:
        page = http.get("/demo/")
    assert page.status_code == 200, page.text
    assert 'bffTimeouts: {"callSeconds":90.0,"streamIdleSeconds":45.0}' in page.text


def test_compiled_clients_forward_only_declared_call_timeouts(tmp_path, monkeypatch):
    calls = []

    async def request(*args):
        calls.append(args)
        return "1"

    stream = types.ModuleType("_pytincture_bff")
    stream.Stream = object
    monkeypatch.setitem(sys.modules, "js", types.SimpleNamespace(pytinctureBrowserBff=request))
    monkeypatch.setitem(sys.modules, "_pytincture_bff", stream)
    namespace = {}
    exec(_bff_stub("demo.py", HEADER + textwrap.dedent(STUB_SOURCE)), namespace)
    demo = namespace["Demo"]()
    asyncio.run(demo.plain())
    asyncio.run(demo.slow())
    assert calls == [
        ("demo", "Demo", "plain", "{}"),
        ("demo", "Demo", "slow", "{}", "POST", 100.0),
    ]


def test_generated_microapp_bridge_accepts_declared_timeouts():
    namespace = {}
    exec(_BRIDGE.replace("ENVELOPES", "()"), namespace)

    async def call_bff(*args):
        return args[2]

    namespace["bind"](types.SimpleNamespace(callBff=call_bff))
    result = asyncio.run(namespace["pytinctureBrowserBff"]("demo", "Demo", "slow", "{}", "POST", 100.0))
    assert result == '"slow"'


def test_proxy_uses_the_method_timeout_for_its_request(tmp_path, monkeypatch):
    proxy = _Proxy(monkeypatch, stub(tmp_path, monkeypatch))
    used = []

    async def wait_for(awaitable, timeout):
        used.append(timeout)
        return await awaitable

    async def fetch(_url, _options):
        async def text():
            return "1"
        return types.SimpleNamespace(
            status=200, headers=types.SimpleNamespace(get=lambda _name: None), text=text
        )

    proxy.namespace["asyncio"] = types.SimpleNamespace(wait_for=wait_for)
    proxy.js.fetch = fetch
    assert asyncio.run(proxy.demo.slow()) == 1
    assert used == [105.0, 105.0]  # Headers, then body.
    used.clear()
    assert asyncio.run(proxy.demo.plain()) == 1
    assert used == [35.0, 35.0]


# Microapps ------------------------------------------------------------------


@pytest.mark.parametrize("seconds,allowed", [(10, True), (60, False)])
def test_microapps_can_only_lower_limits(tmp_path, seconds, allowed):
    from test_live_microapps import artifacts, build_app_manifest, wheel
    from pytincture.microapps import LiveMicroappManager

    _backend, browser = artifacts(tmp_path)
    root = tmp_path / "source-0.1.0"
    (root / "services.py").write_text(
        HEADER + "@backend_for_frontend\nclass Data:\n"
        "    def __init__(self, _user): pass\n"
        f"    @bff_limits(call_timeout_seconds={seconds})\n"
        "    def read(self): return 42\n"
    )
    build_app_manifest(root, "orders")
    backend = wheel(tmp_path, "demo_backend", "0.1.0", {
        "demo_backend/apps/" + path.name: path.read_text() for path in root.iterdir()
    })

    async def exercise():
        # The host's own ceiling would allow 60 seconds.
        config = PytinctureConfig(bff_limit_ceilings={"call_timeout_seconds": 300})
        manager = LiveMicroappManager(tmp_path / "store", config, sandbox=False)
        await manager.start()
        try:
            if allowed:
                await manager.install("orders", backend, browser, approval_id="review")
                assert len(manager.catalog()["apps"]) == 1
            else:
                with pytest.raises(ValueError) as caught:
                    await manager.install("orders", backend, browser, approval_id="review")
                assert str(caught.value) == (
                    "Microapp orders release 0.1.0 declares limits above this host's:\n"
                    "services.py:Data.read: call_timeout_seconds=60.0 exceeds 30.0 "
                    "(BFF_CALL_TIMEOUT_SECONDS)")
                assert manager.catalog() == {"schema": 1, "revision": 0, "apps": []}
                assert not list((tmp_path / "store").rglob("worker.log"))  # No worker started.
        finally:
            await manager.close()
    asyncio.run(exercise())


def test_a_host_restarted_with_a_lower_limit_names_the_release(tmp_path):
    from test_live_microapps import artifacts, build_app_manifest, wheel
    from pytincture.microapps import LiveMicroappManager

    _backend, browser = artifacts(tmp_path)
    root = tmp_path / "source-0.1.0"
    (root / "services.py").write_text(
        HEADER + "@backend_for_frontend\nclass Data:\n"
        "    def __init__(self, _user): pass\n"
        "    @bff_limits(call_timeout_seconds=50)\n"
        "    def read(self): return 42\n"
    )
    build_app_manifest(root, "orders")
    backend = wheel(tmp_path, "demo_backend", "0.1.0", {
        "demo_backend/apps/" + path.name: path.read_text() for path in root.iterdir()
    })

    async def exercise():
        first = LiveMicroappManager(tmp_path / "store", PytinctureConfig(bff_call_timeout_seconds=60))
        await first.start()
        try:
            await first.install("orders", backend, browser, approval_id="review")
        finally:
            await first.close()
        lowered = LiveMicroappManager(tmp_path / "store", PytinctureConfig())
        with pytest.raises(ValueError, match=(
                r"^Microapp orders release 0\.1\.0 declares limits above this host's:\n"
                r"services\.py:Data\.read: call_timeout_seconds=50\.0 exceeds 30\.0 "
                r"\(BFF_CALL_TIMEOUT_SECONDS\)$")):
            await lowered.start()
    asyncio.run(exercise())
