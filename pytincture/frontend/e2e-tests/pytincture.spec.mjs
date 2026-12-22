import { expect, test } from "@playwright/test";
import { readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";


const WIDGET_WHEEL = "dhxpyt-0.9.18+backend-py3-none-any.whl";
const PERFORMANCE_BUDGETS = JSON.parse(readFileSync(
    new URL("../../../contracts/performance-budgets-v1.json", import.meta.url),
));
const TARFILE_LINK_CHECKS = readFileSync(
    new URL("../../../tests/fixtures/tarfile_links.py", import.meta.url), "utf8",
);

test("vendored Pyodide prevents tar hard-link relocation outside the extraction directory", async ({ page }) => {
    await loginAndStartPackagedApp(page);
    const result = await page.evaluate(async source => {
        const runtime = globalThis.pytinctureBrowserRuntime.runtime;
        return JSON.parse(await runtime.runPythonAsync(
            source + "\nimport tarfile\njson.dumps(check_tarfile_links(tarfile))",
        ));
    }, TARFILE_LINK_CHECKS);
    expect(result).toEqual({ link_cases: 8, streaming: true, native_hardlinks: false });
});

function percentile(values, percent) {
    const ordered = [...values].sort((left, right) => left - right);
    return ordered[Math.max(0, Math.ceil(percent * ordered.length) - 1)];
}

function collectDiagnostics(page) {
    const consoleEntries = [];
    const requests = [];
    page.on("console", message => {
        consoleEntries.push({ type: message.type(), text: message.text() });
    });
    page.on("request", request => {
        requests.push({ method: request.method(), resourceType: request.resourceType(), url: request.url() });
    });
    page.on("requestfailed", request => {
        requests.push({ method: request.method(), failure: request.failure(), url: request.url() });
    });
    return { consoleEntries, requests };
}

async function attachFailureDiagnostics(testInfo, diagnostics) {
    await testInfo.attach("console.json", {
        body: Buffer.from(JSON.stringify(diagnostics.consoleEntries, null, 2)),
        contentType: "application/json",
    });
    await testInfo.attach("network.json", {
        body: Buffer.from(JSON.stringify(diagnostics.requests, null, 2)),
        contentType: "application/json",
    });
}

async function blockExternalWidgetIndex(page) {
    await page.route("**/*", async route => {
        const url = new URL(route.request().url());
        if (url.hostname !== "127.0.0.1" && url.href.toLowerCase().includes("dhxpyt")) {
            const isJsonIndex = url.pathname.endsWith("/json");
            await route.fulfill({
                status: 200,
                headers: {
                    "Access-Control-Allow-Origin": "http://127.0.0.1:8079",
                    "Content-Type": isJsonIndex ? "application/json" : "text/html",
                },
                body: isJsonIndex
                    ? JSON.stringify({ info: { version: "0.0.0" }, releases: {} })
                    : "<!doctype html><html><body></body></html>",
            });
            return;
        }
        await route.continue();
    });
}

async function loginAndStartPackagedApp(page) {
    await page.addInitScript(() => {
        window.__pytinctureTestBffErrors = true;
        window.__pytinctureLifecycle = [];
        window.addEventListener("pytincture:lifecycle", event => {
            window.__pytinctureLifecycle.push(event.detail);
        });
    });
    await blockExternalWidgetIndex(page);
    await page.goto("/e2e_app");
    await expect(page).toHaveURL(/\/e2e_app\/login$/);
    await expect(page.getByText("E2E credentials: e2e@example.com / demo-password")).toBeVisible();
    await page.getByPlaceholder("Email").fill("e2e@example.com");
    await page.getByPlaceholder("Password").fill("demo-password");
    await Promise.all([
        page.waitForURL(/\/e2e_app\/$/),
        page.getByRole("button", { name: "Login with Email" }).click(),
    ]);
    await expect(page.locator("#e2e-ready")).toBeVisible();
}

async function callAuthenticatedBff(page) {
    return page.evaluate(async () => {
        const csrfToken = document.cookie
            .split(";")
            .map(value => value.trim().split("="))
            .find(([name]) => ["__Host-pytincture-csrf", "pytincture-dev-csrf"].includes(name))
            ?.slice(1).join("=") || "";
        const invoke = async (method, kwargs) => {
            const response = await fetch(`/e2e_app/classcall/e2e_data.py/E2EData/${method}`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrfToken,
                },
                body: JSON.stringify({ args: [], kwargs }),
            });
            return { status: response.status, body: await response.text() };
        };
        return {
            sync: await invoke("sync_call", { value: 11 }),
            asyncResult: await invoke("async_call", { value: 22 }),
            stream: await invoke("stream_call", { count: 3 }),
        };
    });
}

async function measureAuthenticatedBff(page, sampleCount) {
    return page.evaluate(async count => {
        const csrfToken = document.cookie
            .split(";")
            .map(value => value.trim().split("="))
            .find(([name]) => ["__Host-pytincture-csrf", "pytincture-dev-csrf"].includes(name))
            ?.slice(1).join("=") || "";
        const measurements = [];
        for (let index = 0; index < count; index += 1) {
            const startedAt = performance.now();
            const response = await fetch("/e2e_app/classcall/e2e_data.py/E2EData/sync_call", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrfToken,
                },
                body: JSON.stringify({ args: [], kwargs: { value: index } }),
            });
            if (!response.ok) {
                throw new Error(`BFF performance sample failed with HTTP ${response.status}`);
            }
            await response.text();
            measurements.push(performance.now() - startedAt);
        }
        return measurements;
    }, sampleCount);
}

test("BFF downloads stream to the chosen file, or report an unsupported browser", async ({ page, browserName }) => {
    await loginAndStartPackagedApp(page);
    const downloadRequests = [];
    page.on("request", request => { if (request.url().includes("/export_file")) downloadRequests.push(request.url()); });
    if (browserName !== "chromium") {
        // No save dialog in these browsers: a clear result, and nothing is requested or buffered.
        const result = await page.evaluate(async () => {
            const {createBffDownloadCaller} = await import('/e2e_app/frontend/browser-runtimes.js');
            return createBffDownloadCaller({application: 'e2e_app'})('e2e_data', 'E2EData', 'export_file', {},
                {filename: 'export.bin', contentType: 'application/octet-stream'}).result;
        });
        expect(result).toMatchObject({status: 'failed', code: 'unsupported', bytes: 0});
        expect(downloadRequests).toEqual([]);
        return;
    }
    const megabytes = 3;
    const outcome = await page.evaluate(async megabytes => {
        const {createBffDownloadCaller} = await import('/e2e_app/frontend/browser-runtimes.js');
        // Playwright can't drive the native save dialog. A file in the origin's
        // private file system has the same handle and writable stream.
        const root = await navigator.storage.getDirectory();
        globalThis.showSaveFilePicker = ({suggestedName}) => root.getFileHandle(suggestedName, {create: true});
        const saved = async name => {
            const file = await (await root.getFileHandle(name)).getFile();
            const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
            return {size: file.size, sha256: Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')};
        };
        const run = (filename, args, config = {}) => createBffDownloadCaller(
            {application: 'e2e_app', csrfCookieName: globalThis.__pytinctureCsrfCookieName, ...config})(
            'e2e_data', 'E2EData', 'export_file', args, {filename, contentType: 'application/octet-stream', onProgress: (received, total) => progress.push([received, total])}).result;
        const progress = [];
        const complete = await run('complete.bin', {megabytes});
        const completeProgress = progress.splice(0);
        return {
            complete, completeFile: await saved('complete.bin'), lastProgress: completeProgress.at(-1),
            appError: await run('error.bin', {error: true}), appErrorFile: await saved('error.bin'),
            broken: await run('broken.bin', {megabytes, fail_after: 20}), brokenFile: await saved('broken.bin'),
            badCsrf: await run('csrf.bin', {megabytes}, {csrfCookieName: 'no-such-cookie'}), badCsrfFile: await saved('csrf.bin'),
        };
    }, megabytes);
    const size = megabytes * 1024 * 1024;
    const expected = createHash("sha256").update(Uint8Array.from({length: size}, (_, index) => index % 256)).digest("hex");
    expect(outcome.complete).toEqual({status: 'completed', code: null, appCode: null, httpStatus: 200, bytes: size, cleanedUp: true});
    expect(outcome.completeFile).toEqual({size, sha256: expected});
    expect(outcome.lastProgress).toEqual([size, size]);
    expect(outcome.appError).toMatchObject({status: 'failed', code: 'app-error', appCode: 'export_expired', bytes: 0});
    expect(JSON.stringify(outcome.appError)).not.toContain('not for users');
    // The server stopped mid-file: never completed, and the partial bytes are gone.
    expect(outcome.broken.status).toBe('failed');
    expect(['interrupted', 'size-mismatch']).toContain(outcome.broken.code);
    expect(outcome.broken.cleanedUp).toBe(true);
    expect(outcome.badCsrf).toMatchObject({status: 'failed', code: 'permission-denied', httpStatus: 403, bytes: 0});
    for (const file of [outcome.appErrorFile, outcome.brokenFile, outcome.badCsrfFile]) expect(file.size).toBe(0);
});

test("BFF regression fixes work through real Pyodide and portable transports", async ({ page }) => {
    await loginAndStartPackagedApp(page);
    const result = await page.evaluate(async () => {
        const runtime = globalThis.pytinctureBrowserRuntime.runtime;
        return JSON.parse(await runtime.runPythonAsync(`
import json
from e2e_data import E2EData
_regression_service = E2EData()
json.dumps({
    "fetch": await _regression_service.fetch(),
    "sync": _regression_service.fetch_sync(),
    "sync_async": await _regression_service.fetch_sync_async(),
    "strings": [item async for item in _regression_service.fetch_stream()],
    "count": _regression_service.count,
    "model": await _regression_service.model_result_async(),
})
`));
    });
    expect(result).toEqual({fetch: 'fetch', sync: 'fetch_sync', sync_async: 'fetch_sync',
        strings: ['hello', '123', 'true', '', 'a\nb', 'café'], count: 3,
        model: {displayName: 'EXAMPLE'}});
    const mutations = await page.evaluate(async () => {
        const {createBffCaller, createBffSyncCaller} = await import('/e2e_app/frontend/browser-runtimes.js');
        const config = {application: 'e2e_app', csrfCookieName: globalThis.__pytinctureCsrfCookieName};
        const results = [];
        for (const method of ['PUT', 'PATCH', 'DELETE']) {
            results.push(await createBffCaller(config)('e2e_data', 'E2EData', 'update', {value: method}, {method}));
            results.push(createBffSyncCaller(config)('e2e_data', 'E2EData', 'update', {value: method}, {method}));
        }
        return results;
    });
    expect(mutations).toEqual(['PUT', 'PUT', 'PATCH', 'PATCH', 'DELETE', 'DELETE'].map(value => ({value})));
});

test("portable BFF calls send an expired session to the login page", async ({ page, context }) => {
    await loginAndStartPackagedApp(page);
    // The fragment must not end up in the login location.
    await page.evaluate(() => { location.hash = "#/orders"; });
    await context.clearCookies({ name: /session/i });
    const outcome = page.evaluate(async () => {
        const {createBffCaller} = await import('/e2e_app/frontend/browser-runtimes.js');
        const config = {application: 'e2e_app', csrfCookieName: globalThis.__pytinctureCsrfCookieName};
        return createBffCaller(config)('e2e_data', 'E2EData', 'fetch', {}).then(
            () => 'returned data', error => `${error.status_code} ${error.sign_in_required}`);
    }).catch(() => 'page left');
    await expect(page).toHaveURL(/\/e2e_app\/login$/);
    // The call never looks like data: it fails, or the page is gone before it can report.
    expect(['401 true', 'page left']).toContain(await outcome);
});

test("a declared call timeout outlasts 35 seconds in real Pyodide", async ({ page }) => {
    await loginAndStartPackagedApp(page);
    const result = await page.evaluate(() => globalThis.pytinctureBrowserRuntime.runtime.runPythonAsync(`
from e2e_data import E2EData
await E2EData().slow_call()
`));
    expect(result).toBe("slow");
});

test("packaged Pyodide clients follow the timeouts the page supplies", async ({ page }) => {
    await loginAndStartPackagedApp(page);
    const waits = await page.evaluate(async () => {
        const supplied = { ...globalThis.__pytinctureBffTimeouts };
        const results = [];
        for (const value of [supplied, { callSeconds: 120, streamIdleSeconds: 30 }, null]) {
            globalThis.__pytinctureBffTimeouts = value;
            results.push(await globalThis.pytinctureBrowserRuntime.runtime.runPythonAsync(`
from e2e_data import E2EData
E2EData()._pytincture_wait_seconds()
`));
        }
        return { supplied, results };
    });
    expect(waits).toEqual({ supplied: { callSeconds: 30, streamIdleSeconds: 30 }, results: [35, 125, 35] });
});

test("BFF documentation uses packaged hash-locked assets", async ({ page }) => {
    const diagnostics = collectDiagnostics(page);
    const response = await page.goto("/e2e_app/e2e_data/bff-docs");
    expect(response.ok()).toBe(true);
    await expect(page).toHaveURL("/e2e_app/e2e_data/bff-docs");
    await expect(page.locator(".swagger-ui .info .title")).toContainText("Pytincture E2E API");

    const documentationRequests = diagnostics.requests.filter(entry => {
        const url = new URL(entry.url);
        return url.pathname.includes("swagger-ui")
            || url.pathname.endsWith("/bff-docs.js")
            || url.pathname.endsWith("/bff-docs/openapi.json");
    });
    expect(documentationRequests.length).toBe(4);
    for (const entry of documentationRequests) {
        const url = new URL(entry.url);
        expect(url.origin).toBe("http://127.0.0.1:8079");
        expect(url.searchParams.get("uuid")).toMatch(/^[a-f0-9]{32}$/);
    }
    expect(diagnostics.requests.some(entry => entry.url.includes("cdn.jsdelivr.net"))).toBe(false);
    expect(diagnostics.consoleEntries.filter(entry => entry.type === "error")).toEqual([]);
});

test("application BFF documentation renders concrete class calls", async ({ page }) => {
    const diagnostics = collectDiagnostics(page);
    const response = await page.goto("/e2e_app/e2e_data/bff-docs");
    expect(response.ok()).toBe(true);
    await expect(page).toHaveURL("/e2e_app/e2e_data/bff-docs");
    await expect(page.locator(".swagger-ui .info .title")).toContainText("Pytincture E2E API");
    await expect(page.locator(".opblock-summary-path").first()).toBeVisible();
    const paths = await page.locator(".opblock-summary-path").allTextContents();
    expect(paths.every(path => path.startsWith("/E2EData/"))).toBe(true);
    expect(paths.some(path => path.includes("{application}") || path.includes(".py"))).toBe(false);
    await expect(page.locator(".servers select")).toHaveValue("/e2e_app/classcall/e2e_data");
    await expect(page.locator(".errors-wrapper")).toHaveCount(0);
    expect(diagnostics.requests.some(entry => (
        new URL(entry.url).pathname === "/e2e_app/e2e_data/bff-docs/openapi.json"
    ))).toBe(true);
    expect(diagnostics.consoleEntries.filter(entry => entry.type === "error")).toEqual([]);
});

test("Swagger executes named function arguments with session CSRF protection", async ({ page }) => {
    await page.goto("/e2e_app/login");
    await page.getByPlaceholder("Email").fill("e2e@example.com");
    await page.getByPlaceholder("Password").fill("demo-password");
    await Promise.all([
        page.waitForURL(/\/e2e_app\/$/),
        page.getByRole("button", { name: "Login with Email" }).click(),
    ]);
    await page.goto("/e2e_app/e2e_data/bff-docs");
    const operation = page.locator(".opblock").filter({
        has: page.locator(".opblock-summary-path", { hasText: "/E2EData/sync_call" }),
    });
    await operation.locator(".opblock-summary-control").click();
    await page.reload();
    await expect(operation.locator(".opblock-description-wrapper table")).toContainText("value");
    await operation.getByRole("button", { name: "Try it out" }).click();
    await operation.locator("textarea").fill(JSON.stringify({ value: 42 }));
    const response = page.waitForResponse(response => response.url().endsWith("/e2e_app/classcall/e2e_data/E2EData/sync_call"));
    await operation.getByRole("button", { name: "Execute", exact: true }).click();
    const actual = await response;
    expect(actual.status()).toBe(200);
    expect(await actual.json()).toEqual({ kind: "sync", value: 42, email: "e2e@example.com" });
    await expect(operation.locator(".live-responses-table")).toContainText('42');
});

test("authenticated packaged and inline apps run through real Pyodide", async ({ page, request }, testInfo) => {
    const diagnostics = collectDiagnostics(page);
    const performanceEvidence = { browser: testInfo.project.name };
    try {
        const coldStartedAt = Date.now();
        await loginAndStartPackagedApp(page);
        // No runtime settings: keep the established Pyodide/package path.
        const startupPaths = diagnostics.requests.map(entry => new URL(entry.url).pathname);
        expect(startupPaths.some(path => path.endsWith("/pyodide.asm.wasm"))).toBe(true);
        expect(startupPaths.some(path => path.endsWith("/appcode.pyt"))).toBe(true);
        expect(startupPaths.some(path => path.includes("micropython")
            || path.endsWith("/browser-runtimes.js") || path.endsWith("/sources.json"))).toBe(false);
        performanceEvidence.cold_authenticated_start_ms = Date.now() - coldStartedAt;
        expect(performanceEvidence.cold_authenticated_start_ms).toBeLessThanOrEqual(
            PERFORMANCE_BUDGETS.browser.cold_authenticated_start_ms,
        );

        await expect(page).toHaveURL("/e2e_app/");
        expect(new URL(page.url()).search).toBe("");
        await expect(page.locator("#static-import")).toHaveText("static-import-ok");
        await expect(page.locator("#dynamic-import")).toHaveText("dynamic-browser-file-ok");
        expect(await page.locator("#e2e-ready").evaluate(element => getComputedStyle(element).color)).toBe("rgb(12, 110, 72)");
        await expect(page.locator("#bff-error-contract")).not.toHaveText("");
        const proxyErrors = JSON.parse(await page.locator("#bff-error-contract").textContent());
        const expectedOperations = {
            async: "E2EData.async_call",
            stream: "E2EData.stream_call",
            sync: "E2EData.sync_call",
        };
        expect(Object.keys(proxyErrors).sort()).toEqual(["async", "stream", "sync"]);
        for (const [style, error] of Object.entries(proxyErrors)) {
            expect(error.type, style).toBe("PytinctureBFFError");
            expect(error.status_code, style).toBe(400);
            expect(error.operation, style).toBe(expectedOperations[style]);
            expect(error.correlation_id, style).toMatch(/^[A-Za-z0-9._:-]{1,128}$/);
            expect(error.message, style).not.toContain("missing required");
        }

        const lifecycle = await page.evaluate(() => window.__pytinctureLifecycle);
        const compatibility = lifecycle.find(event => event.type === "compatibility")?.compatibility;
        const health = await (await request.get("/healthz")).json();
        expect(compatibility.runtimeVersion).toBe(health.version);
        expect(compatibility.pyodideVersion).toBeTruthy();
        expect(compatibility.pythonVersion).toMatch(/^3\.13\./);
        expect(compatibility.widgetPackage).toBe("dhxpyt");
        expect(compatibility.widgetVersion).toBe("0.9.18");
        expect(compatibility.dhxAvailable).toBe(true);
        expect(compatibility.javascriptAssets).toBe(9);
        expect(compatibility.cssAssets).toBe(4);
        expect(compatibility.assetManifest).toContain("dhxpyt@0.9.18");
        expect(lifecycle.at(-1).type).toBe("ready");
        expect(await page.locator("style").evaluateAll(styles => (
            styles.some(style => style.textContent.includes("data:font/woff2;base64,"))
        ))).toBe(true);

        const workerPath = () => page.evaluate(() => (
            navigator.serviceWorker.controller
                ? new URL(navigator.serviceWorker.controller.scriptURL).pathname : null
        ));
        // Registration and warmed Cache Storage alone do not prove control (#372).
        expect(await workerPath()).toBe("/e2e_app/frontend/sw.js");
        const workerTiming = await page.evaluate(() => (
            window.pytinctureRuntime.getInfo().startupTimings.find(t => t.stage === "service-worker")
        ));
        expect(workerTiming).toBeTruthy();

        // Prove the fetch handler reads this cache entry, rather than fetching
        // another successful response from the server. Restore it after probing.
        await expect.poll(() => page.evaluate(async () => {
            const registration = await navigator.serviceWorker.getRegistration();
            const uuid = new URL(registration.active.scriptURL).searchParams.get("uuid");
            return Boolean(await caches.match(`/e2e_app/frontend/pyodide/0.29.3/full/pyodide.asm.wasm?uuid=${uuid}`));
        })).toBe(true);
        const cachedFetch = await page.evaluate(async () => {
            const asset = "/e2e_app/frontend/pyodide/0.29.3/full/pyodide.asm.wasm";
            const registration = await navigator.serviceWorker.getRegistration();
            const uuid = new URL(registration.active.scriptURL).searchParams.get("uuid");
            const cacheKey = `${asset}?uuid=${uuid}`;
            const names = await caches.keys();
            const name = names.find(name => name.startsWith("pytincture:e2e_app:") && name.endsWith(`:${uuid}`));
            const cache = await caches.open(name);
            const original = await cache.match(cacheKey);
            const headers = new Headers(original.headers);
            const marker = crypto.randomUUID();
            headers.set("X-Pytincture-Cache-Probe", marker);
            await cache.put(cacheKey, new Response(await original.clone().arrayBuffer(), {
                status: original.status, headers,
            }));
            try {
                const response = await fetch(asset);
                return {
                    cacheHit: response.headers.get("X-Pytincture-Cache-Probe") === marker,
                    bytes: (await response.arrayBuffer()).byteLength,
                };
            } finally {
                await cache.put(cacheKey, original);
            }
        });
        expect(cachedFetch.cacheHit).toBe(true);
        expect(cachedFetch.bytes).toBeGreaterThan(1_000_000);
        // Playwright's offline service-worker emulation is Chromium-only:
        // https://playwright.dev/docs/service-workers
        if (testInfo.project.name === "chromium") {
            await page.context().setOffline(true);
            try {
                const bytes = await page.evaluate(async () => {
                    const response = await fetch("/e2e_app/frontend/pyodide/0.29.3/full/pyodide.asm.wasm");
                    return (await response.arrayBuffer()).byteLength;
                });
                expect(bytes).toBeGreaterThan(1_000_000);
            } finally {
                await page.context().setOffline(false);
            }
        }

        const warmStartedAt = Date.now();
        // Playwright Firefox loses control on subsequent network-served pages,
        // even in a minimal framework-free reproduction. Keep first-load cache
        // proof above; verify warm worker control in Chromium and WebKit.
        // https://github.com/microsoft/playwright/issues/37012
        const verifyWarmControl = testInfo.project.name !== "firefox";
        const wasmResponse = verifyWarmControl ? page.waitForResponse(response => (
            new URL(response.url()).pathname.endsWith("/pyodide.asm.wasm")
            && response.fromServiceWorker()
        )) : null;
        await page.goto("/e2e_app");
        await expect(page.locator("#e2e-ready")).toBeVisible();
        if (verifyWarmControl) {
            expect(await workerPath()).toBe("/e2e_app/frontend/sw.js");
            expect((await wasmResponse).ok()).toBe(true);
        }
        performanceEvidence.warm_authenticated_start_ms = Date.now() - warmStartedAt;
        expect(performanceEvidence.warm_authenticated_start_ms).toBeLessThanOrEqual(
            PERFORMANCE_BUDGETS.browser.warm_authenticated_start_ms,
        );

        const widgetRequest = diagnostics.requests.find(entry => new URL(entry.url).pathname.endsWith(WIDGET_WHEEL));
        expect(widgetRequest).toBeTruthy();
        expect(new URL(widgetRequest.url).hostname).toBe("127.0.0.1");
        expect(new URL(widgetRequest.url).searchParams.get("uuid")).toBeTruthy();
        const wheelHead = await request.head(`/e2e_app/appcode/${WIDGET_WHEEL}`);
        expect(wheelHead.ok()).toBe(true);
        expect(wheelHead.headers()["x-pytincture-sha256"]).toMatch(/^[a-f0-9]{64}$/);
        const wheelGet = await request.get(`/e2e_app/appcode/${WIDGET_WHEEL}`);
        expect(wheelGet.headers()["x-pytincture-sha256"]).toMatch(/^[a-f0-9]{64}$/);
        const wheelConditional = await request.get(`/e2e_app/appcode/${WIDGET_WHEEL}`, {
            headers: { "If-None-Match": wheelHead.headers().etag },
        });
        expect(wheelConditional.status()).toBe(304);

        const localFrontendRequests = diagnostics.requests.filter(entry => {
            const url = new URL(entry.url);
            return entry.method === "GET"
                && url.hostname === "127.0.0.1"
                && (url.pathname.includes("/frontend/") || url.pathname.includes("/appcode/"));
        });
        expect(localFrontendRequests.length).toBeGreaterThan(5);
        for (const request of localFrontendRequests) {
            const url = new URL(request.url);
            const isPyodideInternalRequest = url.pathname.includes("/frontend/pyodide/");
            expect(
                Boolean(url.searchParams.get("uuid")) || isPyodideInternalRequest,
                request.url,
            ).toBe(true);
        }

        const bff = await callAuthenticatedBff(page);
        expect(bff.sync.status).toBe(200);
        expect(JSON.parse(bff.sync.body)).toEqual({ kind: "sync", value: 11, email: "e2e@example.com" });
        expect(bff.asyncResult.status).toBe(200);
        expect(JSON.parse(bff.asyncResult.body)).toEqual({ kind: "async", value: 22, email: "e2e@example.com" });
        expect(bff.stream.status).toBe(200);
        expect(bff.stream.body.trim().split("\n").map(line => JSON.parse(line))).toEqual([
            { kind: "stream", value: 0 },
            { kind: "stream", value: 1 },
            { kind: "stream", value: 2 },
        ]);
        const bffRequests = diagnostics.requests.filter(entry => (
            new URL(entry.url).pathname.includes("/classcall/")
        ));
        expect(bffRequests.length).toBeGreaterThan(0);
        expect(bffRequests.every(entry => !new URL(entry.url).searchParams.has("uuid"))).toBe(true);

        const bffMeasurements = await measureAuthenticatedBff(
            page,
            PERFORMANCE_BUDGETS.browser.bff_samples,
        );
        performanceEvidence.authenticated_bff_samples_ms = bffMeasurements.map(value => (
            Math.round(value * 1000) / 1000
        ));
        performanceEvidence.authenticated_bff_p95_ms = Math.round(
            percentile(bffMeasurements, 0.95) * 1000,
        ) / 1000;
        expect(performanceEvidence.authenticated_bff_p95_ms).toBeLessThanOrEqual(
            PERFORMANCE_BUDGETS.browser.authenticated_bff_p95_ms,
        );

        const worker = await page.evaluate(async () => {
            const registration = await navigator.serviceWorker.getRegistration(
                "/e2e_app/",
            );
            return { scope: registration.scope, scriptURL: registration.active?.scriptURL || "" };
        });
        expect(worker.scope).toBe("http://127.0.0.1:8079/e2e_app/");
        expect(new URL(worker.scriptURL).pathname).toBe("/e2e_app/frontend/sw.js");
        expect(new URL(worker.scriptURL).searchParams.get("uuid")).toBeTruthy();
        const readCacheEvidence = () => page.evaluate(async () => {
            const names = await caches.keys();
            const ownedNames = names.filter(name => name.startsWith("pytincture:e2e_app:"));
            const requests = (await Promise.all(ownedNames.map(async name => (
                (await caches.open(name)).keys()
            )))).flat();
            return { names, urls: requests.map(request => request.url) };
        });
        if (testInfo.project.name !== "webkit") {
            await expect.poll(
                async () => (await readCacheEvidence()).urls.length,
                { timeout: 60000 },
            ).toBeGreaterThan(5);
        }
        const cacheEvidence = await readCacheEvidence();
        expect(cacheEvidence.names.some(name => name.startsWith("pytincture:e2e_app:"))).toBe(true);
        expect(cacheEvidence.urls.every(url => new URL(url).searchParams.get("uuid"))).toBe(true);

        const neighbor = await page.context().newPage();
        try {
            await neighbor.goto("/e2e_app2/login");
            expect(await neighbor.evaluate(() => navigator.serviceWorker.controller === null)).toBe(true);
        } finally {
            await neighbor.close();
        }

        // Exercise signed queries against a real endpoint outside the framework
        // asset allowlist; lifecycle unit tests also cover cross-origin URLs.
        const signedUrl = "http://127.0.0.1:8079/external-api/signed-url-probe?X-Amz-Signature=abc123&part=1";
        expect(await page.evaluate(async url => (await fetch(url)).json(), signedUrl))
            .toEqual({ url: signedUrl });

        const upgradedCaches = await page.evaluate(async () => {
            await caches.open("foreign-library-cache");
            await caches.open("pytincture:other_app:current:other");
            await caches.open("pytincture:e2e_app:obsolete:old");
            const config = window.__pytinctureTesting.normalizeConfig({
                application: "e2e_app",
                requestUuid: "upgrade-test",
                enableServiceWorker: true,
                warmPyodideCache: false,
            });
            await window.__pytinctureTesting.DEFAULT_RUNTIME_OPERATIONS.ensureServiceWorker(config);
            return caches.keys();
        });
        expect(upgradedCaches).toContain("foreign-library-cache");
        expect(upgradedCaches).toContain("pytincture:other_app:current:other");
        expect(upgradedCaches).not.toContain("pytincture:e2e_app:obsolete:old");

        const unregisterEvidence = await page.evaluate(async () => {
            const removed = await window.__pytinctureTesting.unregisterOwnedServiceWorker({
                application: "e2e_app",
                serviceWorkerScope: "/e2e_app/",
                serviceWorkerUrl: "/e2e_app/frontend/sw.js",
            });
            return { removed, names: await caches.keys() };
        });
        expect(unregisterEvidence.removed).toBe(true);
        expect(unregisterEvidence.names.some(name => name.startsWith("pytincture:e2e_app:"))).toBe(false);
        expect(unregisterEvidence.names).toContain("foreign-library-cache");
        expect(unregisterEvidence.names).toContain("pytincture:other_app:current:other");

        await page.unrouteAll({ behavior: "wait" });
        await page.goto("/e2e_app/appcode/inline-e2e.html");
        await expect(page.locator("#inline-ready")).toBeVisible();
        expect(new URL(page.url()).search).toBe("");
        await expect.poll(() => page.evaluate(() => (
            window.__pytinctureLifecycle.at(-1)?.type
        ))).toBe("ready");
        performanceEvidence.status = "passed";
    } finally {
        performanceEvidence.status ||= "failed";
        const performancePath = testInfo.outputPath("performance.json");
        const renderedPerformance = `${JSON.stringify(performanceEvidence, null, 2)}\n`;
        writeFileSync(performancePath, renderedPerformance);
        if (process.env.PYTINCTURE_ACCEPTANCE_RESULT) {
            writeFileSync(process.env.PYTINCTURE_ACCEPTANCE_RESULT, renderedPerformance);
        }
        await testInfo.attach("performance.json", {
            path: performancePath,
            contentType: "application/json",
        });
        await attachFailureDiagnostics(testInfo, diagnostics);
    }
});

test("widget manifests reject corrupt and non-owned executable assets", async ({ browserName, page }) => {
    test.skip(browserName !== "chromium", "Manifest enforcement is deterministic Python logic and is exercised once.");
    let manifest = null;
    await blockExternalWidgetIndex(page);
    await page.addInitScript(() => {
        window.__pytinctureLifecycle = [];
        window.addEventListener("pytincture:lifecycle", event => {
            window.__pytinctureLifecycle.push(event.detail);
        });
    });
    await page.route("**/e2e_app/appcode/inline-e2e.html", async route => {
        const response = await route.fetch();
        const original = await response.text();
        const body = original.replace(
            'loadingTitle: "Inline E2E"',
            `application: "e2e_app",\n      widgetAssetManifest: ${JSON.stringify(manifest)},\n      loadingTitle: "Inline E2E"`,
        );
        await route.fulfill({ response, body, headers: { ...response.headers(), "content-type": "text/html" } });
    });

    const expectManifestFailure = async (asset, expectedMessage) => {
        manifest = {
            schema: 1,
            package: "dhxpyt",
            version: "0.9.18",
            assets: [asset],
        };
        await page.goto("/e2e_app/appcode/inline-e2e.html");
        await expect(page.locator(".pytincture-loading__status")).toContainText(
            "Failed during widgetset-load",
        );
        const lifecycle = await page.evaluate(() => window.__pytinctureLifecycle);
        expect(lifecycle.find(event => event.type === "error")?.error.rootCause).toContain(expectedMessage);
        await expect(page.locator("#inline-ready")).toHaveCount(0);
    };

    await expectManifestFailure(
        {
            path: "dhxpyt/dhxsrc/suite.js",
            type: "javascript",
            sha256: "0".repeat(64),
        },
        "integrity check failed",
    );
    await expectManifestFailure(
        {
            path: "micropip/undeclared.js",
            type: "javascript",
            sha256: "0".repeat(64),
        },
        "is not owned by dhxpyt",
    );
});

test("direct SVG navigation cannot execute application-origin script", async ({ browserName, page }) => {
    test.skip(browserName !== "chromium", "Response policy is browser-independent and is exercised once.");

    const response = await page.goto("/e2e_app/appcode/active.svg");

    expect(response.status()).toBe(200);
    expect(response.headers()["content-security-policy"]).toContain(
        "sandbox; default-src 'none'",
    );
    expect(await page.evaluate(() => globalThis.__pytinctureSvgScriptRan === true)).toBe(false);
});

test("packaged entrypoint failure is rendered without fallback", async ({ browserName, page }, testInfo) => {
    test.skip(browserName !== "chromium", "The lifecycle failure stages are cross-browser unit tested separately.");
    const diagnostics = collectDiagnostics(page);
    try {
        await page.addInitScript(() => {
            window.__pytinctureLifecycle = [];
            window.addEventListener("pytincture:lifecycle", event => window.__pytinctureLifecycle.push(event.detail));
        });
        await blockExternalWidgetIndex(page);
        await page.goto("/failure_app/login");
        await page.getByPlaceholder("Email").fill("e2e@example.com");
        await page.getByPlaceholder("Password").fill("demo-password");
        await Promise.all([
            page.waitForURL(/\/failure_app\/$/),
            page.getByRole("button", { name: "Login with Email" }).click(),
        ]);
        await expect(page.locator(".pytincture-loading__status")).toContainText("Failed during entrypoint-execution");
        const lifecycle = await page.evaluate(() => window.__pytinctureLifecycle);
        expect(lifecycle.some(event => event.type === "fallback")).toBe(false);
        expect(lifecycle.some(event => event.type === "ready")).toBe(false);
        const error = lifecycle.find(event => event.type === "error" && event.stage === "entrypoint-execution");
        expect(error.error.rootCause).toContain("intentional e2e entrypoint failure");
    } finally {
        await attachFailureDiagnostics(testInfo, diagnostics);
    }
});

test("Swagger exchanges application credentials without a user session", async ({ page, browser }) => {
    const credentials = JSON.parse(readFileSync(new URL("../../../tests/.e2e-private/client.json", import.meta.url)));
    await page.goto("/e2e_app/e2e_data/bff-docs");
    await page.locator("#api-client-access summary").click();
    await page.getByLabel("Client ID", { exact: true }).fill(credentials.client_id);
    await page.getByLabel("Client secret", { exact: true }).fill("wrong-secret");
    await page.getByRole("button", { name: "Generate application token" }).click();
    await expect(page.locator("#auth-status")).toContainText("Invalid client credentials");
    await expect(page.getByLabel("Client secret", { exact: true })).toHaveValue("");
    await page.getByLabel("Client secret", { exact: true }).fill(credentials.client_secret);
    await page.getByRole("button", { name: "Generate application token" }).click();
    await expect(page.locator("#auth-status")).toContainText("Application token ready");
    await expect(page.getByLabel("Client secret", { exact: true })).toHaveValue("");
    const token = await page.locator("#api-access-token").inputValue();
    expect(await page.evaluate(() => window.ui.authSelectors.authorized().toJS())).toMatchObject({ BffBearer: { value: token } });
    const context = await browser.newContext();
    try {
        const response = await context.request.post("http://127.0.0.1:8079/e2e_app/classcall/e2e_data/E2EData/sync_call", {
            headers: { Authorization: `Bearer ${token}` }, data: { value: 73 },
        });
        expect(response.status()).toBe(200);
        expect(await response.json()).toEqual({ kind: "sync", value: 73, email: "" });
        const denied = await context.request.post("http://127.0.0.1:8079/e2e_app/classcall/e2e_data/E2EData/async_call", {
            headers: { Authorization: `Bearer ${token}` }, data: { value: 73 },
        });
        expect(denied.status()).toBe(403);
        expect(await context.cookies()).toEqual([]);
    } finally { await context.close(); }
    // Execute must use the application token, without a browser login.
    const operation = page.locator(".opblock").filter({ has: page.locator('[data-path="/E2EData/sync_call"]') });
    await operation.locator(".opblock-summary").click();
    await operation.getByRole("button", { name: "Try it out" }).click();
    await operation.locator("textarea").fill('{"value":73}');
    await operation.getByRole("button", { name: "Execute", exact: true }).click();
    await expect(operation.locator(".responses-wrapper .response-col_status").filter({ hasText: /^200$/ }).first()).toBeVisible();
    await expect(operation.locator(".live-responses-table")).toContainText('"value": 73');
    await page.getByRole("button", { name: "Clear token", exact: true }).click();
    await expect(page.locator("#api-token-result")).toBeHidden();
    await page.reload();
    await expect(page.locator("#api-token-result")).toBeHidden();
});

test("Swagger signs in directly and delegates an application-scoped API token", async ({ page, browser }) => {
    await page.goto("/e2e_app/e2e_data/bff-docs");
    await expect(page.getByRole("heading", { name: "Pytincture E2E API access" })).toBeVisible();
    await expect(page.locator("#api-login")).toBeVisible();
    await page.getByLabel("Email", { exact: true }).fill("e2e@example.com");
    await page.getByLabel("Password", { exact: true }).fill("demo-password");
    await page.getByRole("button", { name: "Sign in here" }).click();
    await expect(page.locator("#auth-status")).toContainText("Signed in as e2e@example.com");
    await expect(page).toHaveURL("/e2e_app/e2e_data/bff-docs");
    await page.locator("#api-token-scope").selectOption("external");
    await page.getByRole("button", { name: "Generate API token" }).click();
    await expect(page.locator("#api-token-expiry")).toContainText("Ready for Execute");
    const token = await page.locator("#api-access-token").inputValue();
    expect(token.length).toBeGreaterThan(30);
    // A fresh cookie-free client can use the copied credential.
    const context = await browser.newContext();
    try {
        const response = await context.request.post("http://127.0.0.1:8079/e2e_app/classcall/e2e_data.py/E2EData/sync_call", {
            headers: { Authorization: `Bearer ${token}` }, data: { value: 42 },
        });
        expect(response.status()).toBe(200);
        expect(await response.json()).toMatchObject({ kind: "sync", value: 42, email: "e2e@example.com" });
        const denied = await context.request.post("http://127.0.0.1:8079/e2e_app/classcall/e2e_data/E2EData/async_call", {
            headers: { Authorization: `Bearer ${token}` }, data: { value: 42 },
        });
        expect(denied.status()).toBe(403);
    } finally { await context.close(); }
    const authorized = await page.evaluate(() => window.ui.authSelectors.authorized().toJS());
    expect(authorized.BffBearer.value).toBe(token);
    await page.getByRole("button", { name: "Clear token", exact: true }).click();
    await expect(page.locator("#api-token-result")).toBeHidden();
    expect(await page.evaluate(() => window.ui.authSelectors.authorized().toJS())).not.toHaveProperty("BffBearer");
});
