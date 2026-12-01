import ast
import asyncio
import os
import sys
import textwrap
import types
import pytest
from os import sep
from pathlib import Path

# Import functions to test from dataclass.py
from pytincture.dataclass import (
    backend_for_frontend,
    bff_http_methods,
    bff_stream,
    get_bff_manifest,
    get_imports_used_in_class,
    generate_stub_classes,
    get_parsed_output,
    bff_routes,
)


def _install_abort_controller(js_module):
    controllers = []

    class Controller:
        def __init__(self):
            self.signal = object()
            self.abort_calls = 0

        def abort(self):
            self.abort_calls += 1

    js_module.AbortController = types.SimpleNamespace(
        new=lambda: controllers.append(Controller()) or controllers[-1]
    )
    return controllers

# --------------------------------------------
# Tests for backend_for_frontend decorator
# --------------------------------------------

def test_backend_for_frontend_decorator():
    """Test that the decorator wraps a class and captures _user."""
    
    @backend_for_frontend
    class Dummy:
        def __init__(self, x):
            self.x = x
        def get_x(self):
            return self.x

    # Create an instance with a _user parameter.
    instance = Dummy(10, _user="tester")
    # The wrapper should have stored _user in the wrapper instance
    # and proxied attribute access to the real instance.
    assert hasattr(instance, "_user")
    assert instance._user == "tester"
    # Access the underlying method via proxy.
    assert instance.get_x() == 10
    # Also, the real instance should have _user set.
    assert hasattr(instance._real_instance, "_user")
    assert instance._real_instance._user == "tester"


def test_backend_for_frontend_passes_user_into_constructor():
    """Classes that explicitly accept _user should receive it during construction."""

    @backend_for_frontend
    class NeedsUser:
        def __init__(self, _user):
            self.user = _user

    instance = NeedsUser(_user={"email": "tester@example.com"})

    assert instance.user == {"email": "tester@example.com"}
    assert instance._real_instance.user == {"email": "tester@example.com"}


def test_backend_for_frontend_stream_registration():
    """Ensure streaming metadata is recorded for documentation."""
    previous_routes = dict(bff_routes)
    bff_routes.clear()
    
    @backend_for_frontend
    class StreamDummy:
        @bff_stream()
        def stream(self):
            yield {"value": 1}

    try:
        assert bff_routes, "Streaming route should be registered"
        route_spec = next(iter(bff_routes.values()))
        assert route_spec.get("x-bff-streaming") is True
        responses = route_spec.get("responses", {})
        assert "text/event-stream" in responses.get("200", {}).get("content", {})
    finally:
        bff_routes.clear()
        bff_routes.update(previous_routes)


def test_bff_http_methods_and_static_manifest(tmp_path):
    file_path = tmp_path / "reports.py"
    file_path.write_text(textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend, bff_http_methods, bff_policy

        @backend_for_frontend
        @bff_policy(tenant="acme")
        class Reports:
            @bff_http_methods("GET")
            @bff_policy(role="reader")
            def status(self):
                return {"ready": True}

            def refresh(self):
                return {"ready": True}
    """))

    manifest = get_bff_manifest(str(file_path))
    operation = manifest[("Reports", "status")]
    assert operation["policy"] == {"tenant": "acme", "role": "reader"}
    assert operation["http_methods"] == ("GET",)
    assert operation["kind"] == "method"
    assert operation["parameters"] == ()
    assert operation["_class_definition"]["start_line"] == 4
    assert operation["_member_definition"]["start_line"] == 7
    assert len(operation["_class_definition"]["sha256"]) == 64
    assert len(operation["_member_definition"]["sha256"]) == 64
    assert manifest[("Reports", "refresh")]["http_methods"] == ("POST",)


def test_bff_http_methods_rejects_unsupported_method():
    with pytest.raises(ValueError):
        bff_http_methods("TRACE")


def test_static_manifest_defines_get_as_parameterless_read_only_contract(tmp_path):
    file_path = tmp_path / "unsafe_get.py"
    file_path.write_text(textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend, bff_http_methods

        @backend_for_frontend
        class UnsafeGet:
            @bff_http_methods("GET")
            def read(self, value: int = 1):
                return value
    """))
    with pytest.raises(ValueError, match="parameterless and read-only"):
        get_bff_manifest(str(file_path))


def test_static_manifest_retains_safe_annotation_contracts(tmp_path):
    file_path = tmp_path / "typed.py"
    file_path.write_text(textwrap.dedent("""
        from typing import Optional
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class Typed:
            def run(self, count: int, labels: list[str], enabled: Optional[bool] = None):
                return count
    """))
    parameters = get_bff_manifest(str(file_path))[("Typed", "run")]["parameters"]
    assert [parameter["annotation"] for parameter in parameters] == [
        "int",
        "list[str]",
        "Optional[bool]",
    ]


@pytest.mark.parametrize(
    "declaration",
    [
        "def backend_for_frontend(cls): return cls",
        "from unrelated import backend_for_frontend",
        (
            "from pytincture.dataclass import backend_for_frontend\n"
            "backend_for_frontend = lambda cls: cls"
        ),
        (
            "import pytincture.dataclass as dc\n"
            "dc.backend_for_frontend = lambda cls: cls"
        ),
    ],
)
def test_static_manifest_rejects_spoofed_or_rebound_export_decorators(declaration):
    source = declaration + textwrap.dedent("""

        @backend_for_frontend
        class Accidental:
            def secret(self):
                return True
    """)
    if " as dc" in declaration:
        source = source.replace("@backend_for_frontend", "@dc.backend_for_frontend")

    assert get_bff_manifest("accidental.py", source=source) == {}


@pytest.mark.parametrize(
    ("decorator_name", "declaration", "expected"),
    [
        (
            "bff_policy",
            "def bff_policy(**metadata): return lambda target: target",
            {"policy": {}, "http_methods": ("POST",)},
        ),
        (
            "bff_policy",
            "from unrelated import bff_policy",
            {"policy": {}, "http_methods": ("POST",)},
        ),
        (
            "bff_policy",
            (
                "from pytincture.dataclass import bff_policy\n"
                "bff_policy = lambda **metadata: (lambda target: target)"
            ),
            {"policy": {}, "http_methods": ("POST",)},
        ),
        (
            "bff_http_methods",
            "def bff_http_methods(*methods): return lambda target: target",
            {"policy": {}, "http_methods": ("POST",)},
        ),
        (
            "bff_http_methods",
            "from unrelated import bff_http_methods",
            {"policy": {}, "http_methods": ("POST",)},
        ),
        (
            "bff_http_methods",
            (
                "from pytincture.dataclass import bff_http_methods\n"
                "bff_http_methods = lambda *methods: (lambda target: target)"
            ),
            {"policy": {}, "http_methods": ("POST",)},
        ),
    ],
)
def test_static_manifest_rejects_spoofed_or_rebound_security_metadata(
    decorator_name, declaration, expected
):
    argument = 'role="admin"' if decorator_name == "bff_policy" else '"GET"'
    source = (
        "from pytincture.dataclass import backend_for_frontend\n"
        + declaration
        + textwrap.dedent(f"""

            @backend_for_frontend
            class Reports:
                @{decorator_name}({argument})
                def status(self):
                    return True
        """)
    )

    operation = get_bff_manifest("reports.py", source=source)[("Reports", "status")]
    assert operation["policy"] == expected["policy"]
    assert operation["http_methods"] == expected["http_methods"]


def test_static_manifest_accepts_proven_direct_and_module_aliases():
    source = textwrap.dedent("""
        from pytincture.dataclass import (
            backend_for_frontend as expose,
            bff_http_methods as methods,
            bff_policy as policy,
        )

        @expose
        @policy(tenant="acme")
        class Reports:
            @methods("GET")
            @policy(role="reader")
            def status(self):
                return True
    """)

    operation = get_bff_manifest("reports.py", source=source)[("Reports", "status")]
    assert operation["policy"] == {"tenant": "acme", "role": "reader"}
    assert operation["http_methods"] == ("GET",)


def test_static_manifest_tracks_rebinding_in_source_order():
    source = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class Intended:
            def status(self):
                return True

        backend_for_frontend = lambda cls: cls

        @backend_for_frontend
        class Accidental:
            def secret(self):
                return True
    """)

    assert set(get_bff_manifest("ordered.py", source=source)) == {
        ("Intended", "status")
    }


@pytest.mark.parametrize(
    "rebind_statement",
    [
        "match value:\n    case backend_for_frontend:\n        pass",
        (
            "@(backend_for_frontend := (lambda target: target))\n"
            "def helper():\n"
            "    pass"
        ),
    ],
)
def test_static_manifest_rejects_less_common_rebindings(rebind_statement):
    source = (
        "from pytincture.dataclass import backend_for_frontend\n"
        "value = object()\n"
        + rebind_statement
        + textwrap.dedent("""

            @backend_for_frontend
            class Accidental:
                def secret(self):
                    return True
        """)
    )

    assert get_bff_manifest("accidental.py", source=source) == {}


def test_static_manifest_tracks_named_expression_rebinding_in_comprehensions():
    source = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        [(backend_for_frontend := (lambda target: target)) for _ in (0,)]

        @backend_for_frontend
        class Accidental:
            def secret(self):
                return True
    """)

    assert get_bff_manifest("accidental.py", source=source) == {}


def test_static_manifest_does_not_treat_comprehension_targets_as_module_rebinding():
    source = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        [None for backend_for_frontend in ()]

        @backend_for_frontend
        class Intended:
            def status(self):
                return True
    """)

    assert set(get_bff_manifest("intended.py", source=source)) == {
        ("Intended", "status")
    }


@pytest.mark.parametrize(
    "replacement",
    [
        textwrap.dedent("""
            @backend_for_frontend
            class API:
                def read(self):
                    return "public"

            class API:
                def read(self):
                    return "internal"
        """),
        textwrap.dedent("""
            @backend_for_frontend
            class API:
                def read(self):
                    return "public"

            API = Internal
        """),
        textwrap.dedent("""
            @backend_for_frontend
            class API:
                def read(self):
                    return "public"

            API.read = Internal.read
        """),
        textwrap.dedent("""
            @backend_for_frontend
            class API:
                def read(self):
                    return "public"

            from unrelated import *
        """),
    ],
)
def test_static_manifest_rejects_exported_class_or_member_replacement(replacement):
    source = (
        "from pytincture.dataclass import backend_for_frontend\n"
        "class Internal:\n"
        "    def read(self): return 'internal'\n\n"
        + replacement
    )

    with pytest.raises(ValueError, match="BFF class 'API'"):
        get_bff_manifest("replacement.py", source=source)


def test_static_manifest_requires_bff_export_decorator_to_be_outermost():
    source = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        def replace(target):
            return target

        @replace
        @backend_for_frontend
        class API:
            def read(self):
                return "public"
    """)

    with pytest.raises(ValueError, match="single outermost"):
        get_bff_manifest("replacement.py", source=source)


def test_static_manifest_rejects_class_scope_security_decorator_rebinding():
    source = textwrap.dedent("""
        from pytincture.dataclass import (
            backend_for_frontend,
            bff_http_methods,
            bff_policy,
        )

        @backend_for_frontend
        class Reports:
            bff_policy = lambda **metadata: (lambda target: target)

            @bff_policy(role="admin")
            def private_status(self):
                return True

            bff_http_methods = lambda *methods: (lambda target: target)

            @bff_http_methods("GET")
            def mutate(self):
                return True
    """)

    manifest = get_bff_manifest("reports.py", source=source)
    assert manifest[("Reports", "private_status")]["policy"] == {}
    assert manifest[("Reports", "mutate")]["http_methods"] == ("POST",)


def test_stub_generation_rejects_a_spoofed_stream_decorator(tmp_path, monkeypatch):
    source = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        def bff_stream(**metadata):
            return lambda target: target

        @backend_for_frontend
        class Reports:
            @bff_stream(raw=True)
            async def status(self):
                return {"ready": True}
    """)
    file_path = tmp_path / "reports.py"
    file_path.write_text(source)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))

    stub = generate_stub_classes(
        str(file_path),
        "example.test",
        "https",
        application="reports",
        source_code=source,
    )

    assert "async def fetch_stream" not in stub
    assert "async def status(self, *args, **kwargs):" in stub

# --------------------------------------------
# Tests for get_imports_used_in_class
# --------------------------------------------

def test_get_imports_used_in_class(tmp_path):
    """
    Create a temporary Python file with some import statements and a dummy class.
    Verify that get_imports_used_in_class returns the correct import lines and
    the set of imports used in the class.
    """
    code = textwrap.dedent("""
        import os
        import sys
        from math import sqrt, pi
        from collections import defaultdict
        
        class MyClass:
            def method(self):
                print(os.getcwd())
                x = sqrt(4)
    """)
    file_path = tmp_path / "dummy.py"
    file_path.write_text(code)
    
    import_lines, imports_used = get_imports_used_in_class(str(file_path), "MyClass")
    # Expect import_lines to include these four lines (order might differ)
    expected_import_lines = {
        "import os",
        "import sys",
        "from math import sqrt",
        "from math import pi",
        "from collections import defaultdict"
    }
    # We allow extra spaces or order variations.
    for line in expected_import_lines:
        assert any(line in imp for imp in import_lines), f"Missing import line: {line}"
    
    # In MyClass, "os" and "sqrt" are used.
    assert "os" in imports_used
    assert "sqrt" in imports_used
    # "sys", "pi", and "defaultdict" are not used in the class body.
    assert "sys" not in imports_used
    assert "pi" not in imports_used
    assert "defaultdict" not in imports_used

# --------------------------------------------
# Tests for generate_stub_classes and get_parsed_output
# --------------------------------------------

def test_generate_stub_classes_returns_stub(tmp_path, monkeypatch):
    """
    Create a dummy file that contains a class decorated with @backend_for_frontend.
    Verify that generate_stub_classes returns a stub with the fetch method and generated URL.
    """
    # Note: The marker '@backend_for_frontend' must appear in the code.
    dummy_code = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class MyService:
            def foo(self, a):
                return a * 2
    """)
    file_path = tmp_path / "service.py"
    file_path.write_text(dummy_code)

    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    
    # Call generate_stub_classes with dummy return values.
    stub = generate_stub_classes(
        str(file_path), "example.com", "https", application="demoapp"
    )
    # Sync backend methods should keep synchronous stubs.
    assert "class MyService:" in stub
    assert "async def fetch(self, url, payload=None, method='GET', _replay_retry=True):" in stub
    assert "def foo(self, *args, **kwargs):" in stub
    assert "response = self.fetch_sync(url, payload, 'POST')" in stub
    assert "async def foo_async(self, *args, **kwargs):" in stub
    assert "response = await self.fetch(url, payload, 'POST')" in stub
    assert "async def foo(self, *args, **kwargs):" not in stub
    expected_url = "/demoapp/classcall/service.py/MyService/foo"
    assert expected_url in stub
    # Also check that required imports are added.
    assert "import json" in stub
    assert "from js import XMLHttpRequest, document" in stub
    assert "JSON.stringify(json.dumps" not in stub
    assert "json.dumps(payload, allow_nan=False)" in stub
    assert "from io import StringIO" in stub


def test_generated_async_bff_transport_is_bounded_and_replay_refill_is_single_flight(
    tmp_path,
    monkeypatch,
):
    source = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class Service:
            def mutate(self):
                return True
    """)
    file_path = tmp_path / "service.py"
    file_path.write_text(source)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    stub = generate_stub_classes(
        str(file_path),
        "example.com",
        "https",
        application="demoapp",
        replay_client={"capsule": "opaque", "key": bytes(range(32))},
    )

    class Headers:
        @staticmethod
        def get(name):
            return None

    class Response:
        status = 200
        headers = Headers()

        @staticmethod
        async def text():
            return '{"ok": true}'

    browser_calls = []

    async def fetch(url, options=None):
        browser_calls.append((url, options))
        return Response()

    warnings_sent = []
    js_module = types.ModuleType("js")
    controllers = _install_abort_controller(js_module)
    js_module.XMLHttpRequest = types.SimpleNamespace(new=lambda: None)
    js_module.document = types.SimpleNamespace(
        cookie="__Host-pytincture-csrf=test"
    )
    js_module.fetch = fetch
    js_module.console = types.SimpleNamespace(warn=warnings_sent.append)
    js_module.window = types.SimpleNamespace(
        location=types.SimpleNamespace(href="https://example.test/demoapp")
    )
    pyodide_module = types.ModuleType("pyodide")
    pyodide_ffi_module = types.ModuleType("pyodide.ffi")
    pyodide_ffi_module.to_js = lambda value: value
    monkeypatch.setitem(sys.modules, "js", js_module)
    monkeypatch.setitem(sys.modules, "pyodide", pyodide_module)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", pyodide_ffi_module)

    namespace = {}
    exec(compile(stub, str(file_path), "exec"), namespace)
    service = namespace["Service"]()

    async def exercise():
        refill_calls = 0

        async def refill_once():
            nonlocal refill_calls
            refill_calls += 1
            await asyncio.sleep(0.01)
            service._pytincture_replay_pool.extend(["one", "two"])

        service._request_pytincture_state = refill_once
        tokens = await asyncio.gather(
            service._take_pytincture_state(),
            service._take_pytincture_state(),
        )
        assert refill_calls == 1
        assert set(tokens) == {"one", "two"}

        service._pytincture_replay_pool.clear()
        await asyncio.sleep(0)
        refill_calls = 0

        async def refill_in_batches():
            nonlocal refill_calls
            refill_calls += 1
            batch = refill_calls
            await asyncio.sleep(0.01)
            service._pytincture_replay_pool.extend(
                [f"{batch}-one", f"{batch}-two"]
            )

        service._request_pytincture_state = refill_in_batches
        tokens = await asyncio.gather(
            *(service._take_pytincture_state() for _ in range(5))
        )
        assert refill_calls == 3
        assert len(tokens) == len(set(tokens)) == 5
        assert len(service._pytincture_replay_pool) == 1

        service._pytincture_replay_pool.clear()
        await asyncio.sleep(0)
        refill_calls = 0
        refill_started = asyncio.Event()
        release_refill = asyncio.Event()

        async def cancellable_shared_refill():
            nonlocal refill_calls
            refill_calls += 1
            refill_started.set()
            await release_refill.wait()
            service._pytincture_replay_pool.append("shared-after-cancel")

        service._request_pytincture_state = cancellable_shared_refill
        cancelled_waiter = asyncio.create_task(service._take_pytincture_state())
        await refill_started.wait()
        cancelled_waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled_waiter
        surviving_waiter = asyncio.create_task(service._take_pytincture_state())
        await asyncio.sleep(0)
        release_refill.set()
        assert await surviving_waiter == "shared-after-cancel"
        assert refill_calls == 1

        service._pytincture_replay_pool.clear()
        await asyncio.sleep(0)
        refill_calls = 0

        async def retry_failed_refill():
            nonlocal refill_calls
            refill_calls += 1
            if refill_calls == 1:
                raise RuntimeError("temporary refill failure")
            service._pytincture_replay_pool.append("recovered")

        service._request_pytincture_state = retry_failed_refill
        with pytest.raises(RuntimeError, match="temporary refill failure"):
            await service._take_pytincture_state()
        await asyncio.sleep(0)
        assert await service._take_pytincture_state() == "recovered"
        assert refill_calls == 2

        service._pytincture_replay_pool[:] = ["mutation-token"]

        async def failed_prefetch():
            raise RuntimeError("prefetch unavailable")

        service._refill_pytincture_state = failed_prefetch
        result = await service.mutate_async()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert result == {"ok": True}
        assert len(browser_calls) == 1
        assert warnings_sent == [
            "Pytincture replay-token prefetch failed; the next BFF call will retry."
        ]

        service._pytincture_replay_enabled = False
        service._pytincture_browser_timeout = 0.001

        async def never_returns(url, options=None):
            await asyncio.Event().wait()

        js_module.fetch = never_returns
        with pytest.raises(TimeoutError):
            await service.mutate_async()
        assert controllers[-1].abort_calls == 1

        cancellation_started = asyncio.Event()

        async def cancelled_fetch(url, options=None):
            cancellation_started.set()
            await asyncio.Event().wait()

        js_module.fetch = cancelled_fetch
        task = asyncio.create_task(service.mutate_async())
        await cancellation_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert controllers[-1].abort_calls == 1

    asyncio.run(exercise())


def test_generated_bff_proxies_raise_safe_typed_errors_for_non_2xx(
    tmp_path,
    monkeypatch,
):
    source = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend, bff_stream

        @backend_for_frontend
        class Service:
            def sync_call(self):
                return True

            async def async_call(self):
                return True

            @bff_stream()
            async def stream_call(self):
                yield True
    """)
    file_path = tmp_path / "service.py"
    file_path.write_text(source)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    stub = generate_stub_classes(
        str(file_path),
        "example.com",
        "https",
        application="demoapp",
    )

    class Headers:
        def __init__(self, values):
            self.values = values

        def get(self, name):
            return self.values.get(name)

    class BrowserResponse:
        def __init__(self, status):
            self.status = status
            self.headers = Headers({
                "X-Request-ID": f"request-{status}",
                "X-Pytincture-Limit": "BFF_RESULT_MAX_ITEMS" if status == 413 else None,
                "X-Pytincture-Limit-Value": "1000000" if status == 413 else None,
                "X-Pytincture-Limit-Observed": "1000001" if status == 413 else None,
            })
            self.body = types.SimpleNamespace(
                getReader=lambda: pytest.fail("error response body was accessed")
            )

        async def text(self):
            pytest.fail("error response body was accessed")

    class XhrResponse:
        def __init__(self, status):
            self.status = status

        @property
        def response(self):
            pytest.fail("error response body was accessed")

        @property
        def responseText(self):
            pytest.fail("error response body was accessed")

        def open(self, *args):
            return None

        def setRequestHeader(self, *args):
            return None

        def send(self, *args):
            return None

        def getResponseHeader(self, name):
            if name == "X-Request-ID":
                return f"request-{self.status}"
            if name == "X-Pytincture-Replay":
                return "rejected" if self.status == 409 else None
            if self.status == 413:
                return {"X-Pytincture-Limit": "BFF_RESULT_MAX_ITEMS", "X-Pytincture-Limit-Value": "1000000", "X-Pytincture-Limit-Observed": "1000001"}.get(name)
            return None

    browser_state = {"status": 400}

    class XMLHttpRequest:
        @staticmethod
        def new():
            return XhrResponse(browser_state["status"])

    async def fetch(url, options=None):
        return BrowserResponse(browser_state["status"])

    window = types.SimpleNamespace(
        location=types.SimpleNamespace(href="https://example.test/demoapp")
    )
    js_module = types.ModuleType("js")
    _install_abort_controller(js_module)
    js_module.XMLHttpRequest = XMLHttpRequest
    js_module.TextDecoder = object()
    js_module.document = types.SimpleNamespace(
        cookie="__Host-pytincture-csrf=test"
    )
    js_module.fetch = fetch
    js_module.window = window
    pyodide_module = types.ModuleType("pyodide")
    pyodide_ffi_module = types.ModuleType("pyodide.ffi")
    pyodide_ffi_module.to_js = lambda value: value
    monkeypatch.setitem(sys.modules, "js", js_module)
    monkeypatch.setitem(sys.modules, "pyodide", pyodide_module)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", pyodide_ffi_module)

    namespace = {}
    exec(compile(stub, str(file_path), "exec"), namespace)
    service = namespace["Service"]()
    error_type = namespace["PytinctureBFFError"]
    statuses = (400, 403, 404, 405, 409, 413, 429, 500, 503, 504)

    async def assert_async_and_stream_errors(status):
        with pytest.raises(error_type) as async_error:
            await service.fetch(
                "/demoapp/classcall/service.py/Service/async_call",
                {"args": [], "kwargs": {}},
                "POST",
            )
        with pytest.raises(error_type) as stream_error:
            async for _ in service.fetch_stream(
                "/demoapp/classcall/service.py/Service/stream_call",
                {"args": [], "kwargs": {}},
                "POST",
            ):
                pass
        return async_error.value, stream_error.value

    for status in statuses:
        browser_state["status"] = status
        with pytest.raises(error_type) as sync_error:
            service.fetch_sync(
                "/demoapp/classcall/service.py/Service/sync_call",
                {"args": [], "kwargs": {}},
                "POST",
            )
        async_error, stream_error = asyncio.run(assert_async_and_stream_errors(status))
        for error, operation in (
            (sync_error.value, "Service.sync_call"),
            (async_error, "Service.async_call"),
            (stream_error, "Service.stream_call"),
        ):
            assert error.status_code == status
            assert error.operation == operation
            assert error.correlation_id == f"request-{status}"
            assert "server-secret" not in str(error)
            if status == 413:
                assert error.limit_setting == "BFF_RESULT_MAX_ITEMS"
                assert "BFF_RESULT_MAX_ITEMS=1000000; observed at least 1000001" in str(error)
            else:
                assert error.limit_setting is None
    invalid = error_type(413, "Service.call", limit_setting="BFF_SECRET\r\nserver-secret", limit_value="100")
    assert invalid.limit_setting is None
    assert "server-secret" not in str(invalid)


def test_generated_stream_keeps_moving_and_cleans_up_on_completion_and_early_exit(
    tmp_path,
    monkeypatch,
):
    source = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend, bff_stream

        @backend_for_frontend
        class Service:
            @bff_stream(raw=True)
            async def events(self):
                yield "one"
    """)
    file_path = tmp_path / "service.py"
    file_path.write_text(source)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    stub = generate_stub_classes(
        str(file_path), "example.com", "https", application="demoapp"
    )

    class Headers:
        @staticmethod
        def get(name):
            return None

    class Decoder:
        @staticmethod
        def new():
            return Decoder()

        def decode(self, value=None, options=None):
            return "" if value is None else bytes(value).decode("utf-8")

    class Reader:
        def __init__(self, chunks, *, block_after=False):
            self.chunks = list(chunks)
            self.block_after = block_after
            self.cancel_calls = 0

        async def read(self):
            assert controllers[-1].abort_calls == 0
            await asyncio.sleep(0)
            if self.chunks:
                return types.SimpleNamespace(done=False, value=self.chunks.pop(0))
            if self.block_after:
                await asyncio.Event().wait()
            return types.SimpleNamespace(done=True, value=None)

        async def cancel(self):
            self.cancel_calls += 1

    class Response:
        status = 200
        headers = Headers()

        def __init__(self, reader):
            self.body = types.SimpleNamespace(getReader=lambda: reader)

    readers = [
        Reader([b"one", b"two"]),
        Reader([b"first"], block_after=True),
    ]
    fetch_options = []

    async def fetch(url, options=None):
        fetch_options.append(options)
        return Response(readers[len(fetch_options) - 1])

    js_module = types.ModuleType("js")
    controllers = _install_abort_controller(js_module)
    js_module.XMLHttpRequest = types.SimpleNamespace(new=lambda: None)
    js_module.TextDecoder = Decoder
    js_module.document = types.SimpleNamespace(cookie="")
    js_module.fetch = fetch
    js_module.window = types.SimpleNamespace(
        location=types.SimpleNamespace(href="https://example.test/demoapp")
    )
    pyodide_module = types.ModuleType("pyodide")
    pyodide_ffi_module = types.ModuleType("pyodide.ffi")
    pyodide_ffi_module.to_js = lambda value: value
    monkeypatch.setitem(sys.modules, "js", js_module)
    monkeypatch.setitem(sys.modules, "pyodide", pyodide_module)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", pyodide_ffi_module)

    namespace = {}
    exec(compile(stub, str(file_path), "exec"), namespace)
    service = namespace["Service"]()

    async def exercise():
        moving = [
            chunk
            async for chunk in service.fetch_stream(
                "/demoapp/classcall/service.py/Service/events",
                method="GET",
            )
        ]
        assert moving == ["one", "two"]
        assert readers[0].cancel_calls == 1
        assert controllers[0].abort_calls == 1
        assert fetch_options[0]["signal"] is controllers[0].signal

        early = service.fetch_stream(
            "/demoapp/classcall/service.py/Service/events",
            method="GET",
        )
        assert await anext(early) == "first"
        await early.aclose()
        assert readers[1].cancel_calls == 1
        assert controllers[1].abort_calls == 1
        assert fetch_options[1]["signal"] is controllers[1].signal

    asyncio.run(exercise())


@pytest.mark.parametrize("replay_client", (None, {"capsule": "opaque", "key": bytes(range(32))}))
@pytest.mark.parametrize(
    "href",
    (
        "https://example.test/demoapp",
        "https://example.test/demoapp/",
        "https://example.test/demoapp/#/orders",
        "https://example.test/demoapp/?runtime=x",
    ),
)
def test_generated_bff_proxies_preserve_401_login_redirect(
    tmp_path, monkeypatch, href, replay_client
):
    source = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend, bff_stream

        @backend_for_frontend
        class Service:
            def sync_call(self):
                return True

            async def async_call(self):
                return True

            @bff_stream()
            async def stream_call(self):
                yield True
    """)
    file_path = tmp_path / "service.py"
    file_path.write_text(source)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    stub = generate_stub_classes(
        str(file_path),
        "example.com",
        "https",
        application="demoapp",
        replay_client=replay_client,
    )

    requested = []

    class Unauthorized:
        status = 401
        response = "private response"
        responseText = response
        headers = types.SimpleNamespace(get=lambda name: "request-401")
        body = None

        def open(self, method, url, *args):
            requested.append(url)

        def setRequestHeader(self, *args):
            return None

        def send(self, *args):
            return None

        def getResponseHeader(self, name):
            return "request-401"

    async def fetch(url, options=None):
        requested.append(url)
        return Unauthorized()

    window = types.SimpleNamespace(
        location=types.SimpleNamespace(href=href)
    )
    js_module = types.ModuleType("js")
    _install_abort_controller(js_module)
    js_module.XMLHttpRequest = types.SimpleNamespace(new=lambda: Unauthorized())
    js_module.TextDecoder = object()
    js_module.document = types.SimpleNamespace(cookie="")
    js_module.fetch = fetch
    js_module.window = window
    pyodide_module = types.ModuleType("pyodide")
    pyodide_ffi_module = types.ModuleType("pyodide.ffi")
    pyodide_ffi_module.to_js = lambda value: value
    monkeypatch.setitem(sys.modules, "js", js_module)
    monkeypatch.setitem(sys.modules, "pyodide", pyodide_module)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", pyodide_ffi_module)
    namespace = {}
    exec(compile(stub, str(file_path), "exec"), namespace)
    service = namespace["Service"]()

    async def consume_stream():
        assert [item async for item in service.stream_call()] == []

    async def call_async():
        assert await service.async_call() is None

    def call_sync():
        assert service.sync_call() is None

    for exercise in (
        call_sync,
        lambda: asyncio.run(call_async()),
        lambda: asyncio.run(consume_stream()),
    ):
        window.location.href = href
        requested.clear()
        exercise()
        assert window.location.href == "/demoapp/login"
        # With an empty pool the refill is the request that discovers the 401.
        assert len(requested) == 1
        assert (requested[0] == "/_pytincture/state") is bool(replay_client)


def test_generate_stub_classes_requires_application_for_bff_clients(
    tmp_path, monkeypatch
):
    file_path = tmp_path / "service.py"
    file_path.write_text(textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class Service:
            def read(self):
                return True
    """))
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))

    with pytest.raises(ValueError, match="application is required"):
        generate_stub_classes(str(file_path), "example.com", "https")


def test_generate_stub_classes_streaming(tmp_path, monkeypatch):
    """
    Streaming methods should generate async stub methods that iterate over the stream.
    """
    dummy_code = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend, bff_stream

        @backend_for_frontend
        class StreamService:
            @bff_stream()
            async def ticker(self):
                yield {"value": 1}
    """)
    file_path = tmp_path / "stream_service.py"
    file_path.write_text(dummy_code)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))

    stub = generate_stub_classes(
        str(file_path), "example.com", "https", application="demoapp"
    )
    assert "class StreamService:" in stub
    assert "async def fetch_stream" in stub
    assert "async def ticker" in stub
    assert "async for chunk in stream_iter" in stub
    assert "yield json.loads(line)" in stub


def test_static_manifest_records_streaming_without_changing_decorator_forms(tmp_path):
    file_path = tmp_path / "stream_manifest.py"
    file_path.write_text(textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend, bff_stream

        @backend_for_frontend
        class StreamService:
            @bff_stream
            async def default_stream(self):
                yield 1

            @bff_stream(raw=True, media_type="application/octet-stream")
            async def raw_stream(self):
                yield b"x"
    """))

    manifest = get_bff_manifest(str(file_path))

    assert manifest[("StreamService", "default_stream")]["stream"] == {
        "enabled": True,
        "raw": False,
        "media_type": "text/event-stream",
    }
    assert manifest[("StreamService", "raw_stream")]["stream"] == {
        "enabled": True,
        "raw": True,
        "media_type": "application/octet-stream",
    }


def test_generate_stub_classes_supports_decorator_aliases_and_async_methods(tmp_path, monkeypatch):
    """
    Stub generation should work with module-qualified decorators and async methods.
    """
    dummy_code = textwrap.dedent("""
        import pytincture.dataclass as dc

        @dc.backend_for_frontend
        class AsyncService:
            @dc.bff_stream()
            async def ticker(self):
                yield {"value": 1}

            async def ping(self):
                return {"status": "ok"}
    """)
    file_path = tmp_path / "async_service.py"
    file_path.write_text(dummy_code)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))

    stub = generate_stub_classes(
        str(file_path), "example.com", "https", application="demoapp"
    )
    assert "class AsyncService:" in stub
    assert "async def fetch(self, url, payload=None, method='GET', _replay_retry=True):" in stub
    assert "async def ticker(self, *args, **kwargs):" in stub
    assert "async def ping(self, *args, **kwargs):" in stub
    assert "response = await self.fetch(url, payload, 'POST')" in stub
    assert "stream_iter = self.fetch_stream(url, payload, 'POST')" in stub


def test_generate_stub_classes_keeps_sync_alias_methods_sync(tmp_path, monkeypatch):
    """
    Module-qualified decorators should still preserve sync stubs for sync methods.
    """
    dummy_code = textwrap.dedent("""
        import pytincture.dataclass as dc

        @dc.backend_for_frontend
        class AliasSyncService:
            def ping(self):
                return {"status": "ok"}
    """)
    file_path = tmp_path / "alias_sync_service.py"
    file_path.write_text(dummy_code)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))

    stub = generate_stub_classes(
        str(file_path), "example.com", "https", application="demoapp"
    )
    assert "def ping(self, *args, **kwargs):" in stub
    assert "response = self.fetch_sync(url, payload, 'POST')" in stub
    assert "async def ping(self, *args, **kwargs):" not in stub


def test_generate_stub_classes_nested_path(tmp_path, monkeypatch):
    """
    Stubs should reference the relative folder structure when files live in subdirectories.
    """
    nested_dir = tmp_path / "api" / "v1"
    nested_dir.mkdir(parents=True)
    dummy_code = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class NestedService:
            def ping(self):
                return "pong"
    """)
    file_path = nested_dir / "service.py"
    file_path.write_text(dummy_code)
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))

    stub = generate_stub_classes(
        str(file_path), "example.com", "https", application="demoapp"
    )
    expected_url = "/demoapp/classcall/api/v1/service.py/NestedService/ping"
    assert expected_url in stub


def test_generated_stub_sends_csrf_and_declared_http_method(tmp_path, monkeypatch):
    file_path = tmp_path / "status.py"
    file_path.write_text(textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend, bff_http_methods

        @backend_for_frontend
        class Status:
            @bff_http_methods("GET")
            def read(self):
                return True
    """))
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))

    stub = generate_stub_classes(
        str(file_path), "example.com", "https", application="demoapp"
    )
    assert "X-CSRF-Token" in stub
    assert "__Host-pytincture-csrf" in stub
    assert "pytincture-dev-csrf" in stub
    assert "name == cookie_name" in stub
    assert "name in {'__Host-pytincture-csrf', 'pytincture-dev-csrf'}" not in stub
    assert "response = self.fetch_sync(url, payload, 'GET')" in stub


def test_generated_stub_uses_only_the_runtime_selected_csrf_cookie(
    tmp_path, monkeypatch
):
    file_path = tmp_path / "status.py"
    file_path.write_text(textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class Status:
            def mutate(self):
                return True
    """))
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    stub = generate_stub_classes(
        str(file_path), "example.com", "https", application="demoapp"
    )

    js_module = types.ModuleType("js")
    js_module.XMLHttpRequest = types.SimpleNamespace(new=lambda: None)
    js_module.document = types.SimpleNamespace(
        cookie=(
            "pytincture-dev-csrf=sibling-value; "
            "__Host-pytincture-csrf=production-value"
        )
    )
    js_module.window = types.SimpleNamespace(
        __pytinctureCsrfCookieName="__Host-pytincture-csrf",
        location=types.SimpleNamespace(href="https://example.com/demoapp"),
    )
    monkeypatch.setitem(sys.modules, "js", js_module)

    namespace = {}
    exec(compile(stub, str(file_path), "exec"), namespace)
    service = namespace["Status"]()
    assert service._csrf_token() == "production-value"

    js_module.window.__pytinctureCsrfCookieName = "pytincture-dev-csrf"
    assert service._csrf_token() == "sibling-value"

    # A service with its own AUTH_COOKIE_NAMESPACE (pytincture#375).
    js_module.document.cookie = (
        "__Host-pytincture-csrf=other-service; __Host-monguana-csrf=own-value; "
        "monguana-dev-csrf=own-dev-value"
    )
    js_module.window.__pytinctureCsrfCookieName = "__Host-monguana-csrf"
    assert service._csrf_token() == "own-value"
    js_module.window.__pytinctureCsrfCookieName = "monguana-dev-csrf"
    assert service._csrf_token() == "own-dev-value"

    # Anything else falls back to the default name for the page's scheme.
    for rejected in ("session", "__Host-monguana-session", "__Host-Bad-csrf", "a--b-dev-csrf"):
        js_module.window.__pytinctureCsrfCookieName = rejected
        assert service._csrf_token() == "other-service"


def test_generated_stub_injects_opaque_replay_state_client(tmp_path, monkeypatch):
    file_path = tmp_path / "service.py"
    file_path.write_text(textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class Service:
            def read(self):
                return True
    """))
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    replay_client = {"capsule": "opaque-capsule", "key": bytes(range(32))}

    stub = generate_stub_classes(
        str(file_path),
        "example.com",
        "https",
        application="demoapp",
        replay_client=replay_client,
    )

    assert "_pytincture_replay_enabled = True" in stub
    assert "_pytincture_replay_capsule = 'opaque-capsule'" in stub
    assert "'/_pytincture/state'" in stub
    assert "X-Pytincture-BFF-Token" in stub
    assert "X-Pytincture-Client" in stub
    assert "_decode_pytincture_state" in stub
    compile(stub, str(file_path), "exec")


def test_generated_stub_never_embeds_request_origin(tmp_path, monkeypatch):
    file_path = tmp_path / "service.py"
    file_path.write_text(textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class Service:
            def read(self):
                return True
    """))
    monkeypatch.setenv("MODULES_PATH", str(tmp_path))
    hostile_host = "host-with-'quote.example"

    stub = generate_stub_classes(
        str(file_path),
        hostile_host,
        "protocol-with-'quote",
        application="demoapp",
        replay_client={"capsule": "opaque", "key": bytes(range(32))},
    )

    assert hostile_host not in stub
    assert "protocol-with-" not in stub
    assert "url = '/demoapp/classcall/service.py/Service/read'" in stub
    assert "'/_pytincture/state'" in stub
    compile(stub, str(file_path), "exec")

def test_get_parsed_output_returns_stub(tmp_path):
    """
    When the file contains '@backend_for_frontend', get_parsed_output should return stub code.
    Otherwise, it should return None (or the original code if no marker is found).
    """
    # Case 1: File contains the marker.
    dummy_code_with_marker = textwrap.dedent("""
        from pytincture.dataclass import backend_for_frontend

        @backend_for_frontend
        class MyService:
            def foo(self, a):
                return a * 2
    """)
    file_path = tmp_path / "service_with_marker.py"
    file_path.write_text(dummy_code_with_marker)
    
    parsed_output = get_parsed_output(
        str(file_path), "example.com", "https", application="demoapp"
    )
    assert parsed_output is not None
    assert "class MyService:" in parsed_output
    assert "async def fetch(" in parsed_output
    
    # Case 2: File does NOT contain the marker.
    dummy_code_without_marker = textwrap.dedent("""
        class PlainService:
            def foo(self, a):
                return a * 3
    """)
    file_path2 = tmp_path / "service_without_marker.py"
    file_path2.write_text(dummy_code_without_marker)
    parsed_output2 = get_parsed_output(
        str(file_path2), "example.com", "https", application="demoapp"
    )
    # In this case, our function returns the original code.
    # (Your code returns stub_code only if stub_code is truthy.)
    assert parsed_output2 is not None
    assert "class PlainService:" in parsed_output2
    # It should not contain any fetch method.
    assert "async def fetch(" not in parsed_output2


def test_external_api_decorator_and_include_session_methods_in_docs_are_static_and_provenance_checked():
    from pytincture.dataclass import get_bff_manifest
    source = '''from pytincture.dataclass import backend_for_frontend as bff, bff_external as external
raise RuntimeError("must never execute")
@bff(include_session_methods_in_docs=True)
class Catalog:
    @external
    def search(self): pass
    def internal(self): pass
'''
    manifest = get_bff_manifest('catalog.py', source=source)
    assert manifest['Catalog', 'search']['external'] is True
    assert manifest['Catalog', 'internal']['external'] is False
    assert all(operation['include_session_methods_in_docs'] for operation in manifest.values())
    hidden = get_bff_manifest('catalog.py', source=source.replace('@bff(include_session_methods_in_docs=True)', '@bff'))
    assert not any(operation['include_session_methods_in_docs'] for operation in hidden.values())
    spoofed = source.replace('raise RuntimeError("must never execute")', 'external = lambda f: f')
    assert get_bff_manifest('catalog.py', source=spoofed)['Catalog', 'search']['external'] is False
    for invalid in ('include_session_methods_in_docs="true"', 'include_session_methods_in_docs=execute()', '**options', 'unrecognized=True'):
        with pytest.raises(ValueError):
            get_bff_manifest('catalog.py', source=source.replace('include_session_methods_in_docs=True', invalid))
    with pytest.raises(ValueError, match='does not accept options'):
        get_bff_manifest('catalog.py', source=source.replace('@external\n', '@external(anonymous=True)\n'))
