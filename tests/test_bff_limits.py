import ast
import asyncio
import sys
import textwrap
import time
import types

import pytest
from fastapi.testclient import TestClient

from pytincture import PytinctureConfig, create_app
from pytincture.backend.bff import BFFRegistry, LIMIT_EXCEEDS_CEILING
from pytincture.backend.bff_manifest import build_bff_manifest
from pytincture.backend.limit_overrides import (
    LIMITS,
    LimitPolicy,
    canonical_limit_ceilings,
    parse_limit_ceilings,
    parse_limits,
)
from pytincture.dataclass import bff_limits, generate_stub_classes, get_bff_manifest

MIB = 1024 * 1024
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
    {"request_max_bytes": 1}, {"max_concurrency": 1},
])
def test_invalid_limits_are_rejected_by_parser_and_decorator(limits):
    with pytest.raises(ValueError):
        parse_limits(limits)
    with pytest.raises(ValueError):
        bff_limits(**limits)


@pytest.mark.parametrize("decorator", [
    "@bff_limits", "@bff_limits()", "@bff_limits(5)",
    "@bff_limits(result_max_bytes=200 * 1024)", "@bff_limits(result_max_bytes=SIZE)",
    "@bff_limits(**{'result_max_bytes': 5})", "@bff_limits(request_max_bytes=5)",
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


def test_builtin_ceilings_are_multiples_of_the_typed_defaults():
    defaults = PytinctureConfig()
    for name, limit in LIMITS.items():
        factor = 2 if name.endswith("_depth") else 4
        assert limit.ceiling == factor * getattr(defaults, limit.setting.lower()), name


def test_configured_ceilings_overlay_builtin_ones():
    ceilings = parse_limit_ceilings('{"result_max_bytes": "500MiB"}')
    assert ceilings["result_max_bytes"] == 500 * MIB
    assert ceilings["result_max_items"] == LIMITS["result_max_items"].ceiling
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


OVER = """
    @backend_for_frontend
    class Demo:
        def __init__(self, _user): pass
        @bff_limits(result_max_bytes="201MiB", call_timeout_seconds=121)
        def big(self): return 1
        def ok(self): return 1
"""


def test_startup_lists_every_violation(tmp_path):
    write(tmp_path, OVER)
    with pytest.raises(RuntimeError) as caught:
        with client(tmp_path):
            pass
    message = str(caught.value)
    assert "demo.py:Demo.big: result_max_bytes=210763776 exceeds 209715200" in message
    assert "demo.py:Demo.big: call_timeout_seconds=121.0 exceeds 120.0" in message


def test_operator_ceiling_allows_the_same_declaration(tmp_path):
    write(tmp_path, OVER)
    ceilings = {"result_max_bytes": "1GiB", "call_timeout_seconds": 300}
    with client(tmp_path, bff_limit_ceilings=ceilings) as http:
        assert call(http, "big").json() == 1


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

    with client(tmp_path) as http:
        assert (status(http, "One"), status(http, "Two")) == (200, 200)
        write(tmp_path, body.format(name="One", items=4_000_001), "one.py")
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
        with client(root, bff_prebuilt_manifest=str(target)):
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
    with client(tmp_path, bff_result_max_bytes=100) as http:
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
    with client(tmp_path, bff_result_max_bytes=100) as http:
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
    with client(tmp_path, bff_request_max_items=10, bff_request_max_depth=8) as http:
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
        tmp_path, bff_call_timeout_seconds=0.5, bff_async_execution_mode=mode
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

    with client(tmp_path, bff_stream_max_items=4) as http:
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
        tmp_path, bff_execution_mode="isolated-process", bff_result_max_bytes=1000,
    ) as http:
        assert call(http, "default").headers["x-pytincture-limit-value"] == "1000"
        raised = call(http, "raised")
        assert raised.status_code == 200, raised.text
        lowered = call(http, "lowered")
        assert (lowered.status_code, lowered.headers["x-pytincture-limit-value"]) == (413, "50")
        assert call(http, "slow").status_code == 504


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


def timeouts(source):
    cls = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == "Demo")
    values = {
        n.targets[0].id: ast.literal_eval(n.value)
        for n in cls.body
        if isinstance(n, ast.Assign) and n.targets[0].id.startswith("_pytincture_browser")
    }
    return values["_pytincture_browser_timeout"], {
        url.rsplit("/", 1)[1]: value
        for url, value in values["_pytincture_browser_timeouts"].items()
    }


def test_proxies_outwait_the_server(tmp_path, monkeypatch):
    monkeypatch.delenv("BFF_CALL_TIMEOUT_SECONDS", raising=False)
    assert timeouts(stub(tmp_path, monkeypatch)) == (35.0, {"slow": 105.0, "rows": 95.0})


def test_proxies_follow_a_raised_global_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("BFF_CALL_TIMEOUT_SECONDS", "60")
    default, overrides = timeouts(stub(tmp_path, monkeypatch))
    assert default == 65.0
    assert overrides == {"slow": 105.0, "quick": 35.0, "rows": 95.0}


def test_proxy_uses_the_method_timeout_for_its_request(tmp_path, monkeypatch):
    source = stub(tmp_path, monkeypatch)
    js = types.ModuleType("js")
    js.AbortController = types.SimpleNamespace(
        new=lambda: types.SimpleNamespace(signal=None, abort=lambda: None)
    )

    async def fetch(_url, _options):
        await asyncio.sleep(0.3)
        async def text():
            return "1"
        return types.SimpleNamespace(
            status=200, headers=types.SimpleNamespace(get=lambda _name: None), text=text
        )

    js.fetch = fetch
    js.window = types.SimpleNamespace(location=types.SimpleNamespace(href="https://h/demo"))
    js.document = types.SimpleNamespace(cookie="")
    js.XMLHttpRequest = object
    ffi = types.ModuleType("pyodide.ffi")
    ffi.to_js = lambda value, **_kwargs: value
    for name, module in (("js", js), ("pyodide", types.ModuleType("pyodide")), ("pyodide.ffi", ffi)):
        monkeypatch.setitem(sys.modules, name, module)
    namespace = {}
    exec(compile(source, "stub", "exec"), namespace)
    demo = namespace["Demo"]()
    # Shrink the default so only methods with their own timeout survive.
    demo._pytincture_browser_timeout = 0.05
    assert asyncio.run(demo.slow()) == 1
    started = time.monotonic()
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(demo.plain())
    assert time.monotonic() - started < 0.3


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
        manager = LiveMicroappManager(tmp_path / "store", config)
        await manager.start()
        try:
            if allowed:
                await manager.install("orders", backend, browser, approval_id="review")
                assert len(manager.catalog()["apps"]) == 1
            else:
                with pytest.raises(RuntimeError, match="Microapp worker exited"):
                    await manager.install("orders", backend, browser, approval_id="review")
                assert manager.catalog() == {"schema": 1, "revision": 0, "apps": []}
                logs = [path.read_text() for path in (tmp_path / "store").rglob("worker.log")]
                assert any("exceed the deployment ceilings" in log for log in logs)
        finally:
            await manager.close()
    asyncio.run(exercise())
