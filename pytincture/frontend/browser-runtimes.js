/* Experimental portable browser applications. Pyodide's existing package path
 * remains in pytincture.js; these adapters use an explicit client-only bundle. */
import { readBffStream } from "./microapps.js";

export const BROWSER_RUNTIMES = Object.freeze(["pyodide", "micropython"]);

function relativePath(value) {
    if (typeof value !== "string" || !/^[A-Za-z0-9_@./-]+$/.test(value)
        || value.split("/").some(part => !part || part.startsWith("."))) {
        throw new Error(`Invalid browser bundle path: ${value}`);
    }
    return value;
}

export function sameOriginUrl(value, base) {
    const url = new URL(value, base);
    if (url.origin !== new URL(base).origin || url.username || url.password
        || !["http:", "https:"].includes(url.protocol)) {
        throw new Error("Browser runtime assets must use the application origin");
    }
    return url.href;
}

export function validateRuntimeManifest(manifest, engine) {
    if (!BROWSER_RUNTIMES.includes(engine)) throw new Error(`Unknown browser runtime: ${engine}`);
    if (manifest?.schema !== 2 || !Array.isArray(manifest.runtimes)
        || !manifest.runtimes.length || new Set(manifest.runtimes).size !== manifest.runtimes.length
        || manifest.runtimes.some(name => !BROWSER_RUNTIMES.includes(name))) {
        throw new Error("Invalid browser runtime manifest");
    }
    if (!manifest.runtimes.includes(engine)) throw new Error(`Application does not support ${engine}`);
    if (manifest.runtimeRequirements?.[engine] !== (engine === 'pyodide' ? '0.29.3' : '1.29.0-6')) throw new Error('Unsupported runtime version requirement');
    if (!Array.isArray(manifest.requiredBrowserApis) || manifest.requiredBrowserApis.some(name => typeof name !== 'string' || !/^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$/.test(name))) throw new Error('Invalid browser API requirements');
    relativePath(manifest.host);
    for (const kind of ["scripts", "styles"]) {
        if (!Array.isArray(manifest[kind]) || manifest[kind].length > 64) {
            throw new Error(`Manifest ${kind} must be an array of at most 64 paths`);
        }
        manifest[kind].forEach(relativePath);
    }
    if (manifest.styleIds && (typeof manifest.styleIds !== 'object' || Array.isArray(manifest.styleIds)
        || Object.entries(manifest.styleIds).some(([path, id]) => !manifest.styles.includes(path) || typeof id !== 'string' || !/^[A-Za-z][\w-]*$/.test(id)))) throw new Error('Invalid stylesheet identifiers');
    if (!/^[a-f0-9]{64}$/.test(manifest.bundleId || "") || manifest.assetBase !== `releases/${manifest.bundleId}/`) throw new Error("Invalid immutable bundle identifier");
    if (!["pytincture-portable-1", "pytincture-portable-2"].includes(manifest.profile)) throw new Error("Unsupported portable Python profile");
    const target = manifest.targets?.[engine];
    relativePath(target?.sources);
    relativePath(manifest.resources);
    const inventory = manifest.integrity;
    if (!inventory || Array.isArray(inventory) || Object.keys(inventory).length > 4096) throw new Error("Invalid bundle integrity inventory");
    let size = 0;
    for (const [path, entry] of Object.entries(inventory)) {
        relativePath(path);
        if (!/^[a-f0-9]{64}$/.test(entry.sha256 || "") || !Number.isSafeInteger(entry.bytes) || entry.bytes < 0 || entry.bytes > 33554432) throw new Error("Invalid bundle integrity entry");
        size += entry.bytes;
    }
    if (size > 134217728) throw new Error("Bundle exceeds 128 MiB");
    for (const path of [manifest.host, target.sources, manifest.resources, ...manifest.scripts, ...manifest.styles,
        ...(engine === "micropython" ? [manifest.micropython?.module, manifest.micropython?.wasm] : [])]) {
        if (!Object.hasOwn(inventory, path)) throw new Error(`Missing integrity lock: ${path}`);
    }
    relativePath(manifest.sources);
    if (!/^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$/.test(manifest.entrypoint || "")) {
        throw new Error("Manifest entrypoint must be a Python module name");
    }
    if (engine === "micropython") {
        relativePath(manifest.micropython?.module);
        relativePath(manifest.micropython?.wasm);
        const heap = manifest.micropython.heapBytes ?? 8 * 1024 * 1024;
        if (!Number.isInteger(heap) || heap < 1024 * 1024 || heap > 128 * 1024 * 1024) {
            throw new Error("MicroPython heapBytes must be between 1 and 128 MiB");
        }
    }
    return manifest;
}

async function fetchBytes(url, limit) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 35000);
    try {
        const response = await fetch(url, {credentials: "same-origin", signal: controller.signal});
        if (!response.ok) throw new Error(`Browser bundle request failed (${response.status}): ${url}`);
        const declared = response.headers.get('content-length');
        if (declared !== null && (!/^\d+$/.test(declared) || Number(declared) > limit)) throw new Error("Browser bundle response exceeds byte limit");
        // Native consumption completes the original network body. A bounded clone
        // monitors decoded bytes too, including responses compressed by a proxy.
        const reader = response.clone().body.getReader();
        const monitor = async () => {
            let size = 0;
            try {
                while (true) {
                    const {done, value} = await reader.read();
                    if (done) return;
                    size += value.byteLength;
                    if (size > limit) {
                        controller.abort();
                        throw new Error("Browser bundle response exceeds byte limit");
                    }
                }
            } finally { reader.releaseLock(); }
        };
        const [bytes] = await Promise.all([response.arrayBuffer(), monitor()]);
        return new Uint8Array(bytes);
    } catch (error) {
        controller.abort();
        throw error;
    } finally { clearTimeout(timer); }
}

const decodeJson = bytes => JSON.parse(new TextDecoder().decode(bytes));
const digest = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), b => b.toString(16).padStart(2, "0")).join("");
function canonical(value) {
    if (Array.isArray(value)) return value.map(canonical);
    if (value && typeof value === "object") return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
    return value;
}

export async function verifyBundle(manifest, asset, engine = null) {
    const {bundleId, assetBase, ...identity} = manifest;
    if (await digest(new TextEncoder().encode(JSON.stringify(canonical(identity))+"\n")) !== bundleId) throw new Error("Bundle identifier does not match manifest contents");
    const excluded = new Set(engine ? ['build.json', 'compatibility.json'] : []);
    if (engine) {
        for (const [target, options] of Object.entries(manifest.targets || {})) {
            if (target !== engine) excluded.add(options.sources);
        }
        if (engine === 'pyodide') {
            excluded.add(manifest.micropython?.module);
            excluded.add(manifest.micropython?.wasm);
        }
    }
    const entries = Object.entries(manifest.integrity).filter(([path]) => !excluded.has(path));
    const contents = new Map();
    let cursor = 0;
    await Promise.all(Array.from({length: 4}, async () => {
        while (cursor < entries.length) {
            const [path, entry] = entries[cursor++];
            const bytes = await fetchBytes(asset(path), entry.bytes);
            if (bytes.length !== entry.bytes || await digest(bytes) !== entry.sha256) throw new Error(`Bundle integrity mismatch: ${path}`);
            contents.set(path, bytes);
        }
    }));
    return contents;
}

function sri(entry) {
    return "sha256-" + btoa(String.fromCharCode(...entry.sha256.match(/../g).map(byte => parseInt(byte, 16))));
}

export function publishLoadedAssets(manifest, asset) {
    const records = [...manifest.scripts, ...manifest.styles].map(path => Object.freeze({
        path, url: asset(path), sha256: manifest.integrity[path].sha256,
    }));
    const packages = Object.freeze([...(manifest.widgetPackages || [])]);
    globalThis.pytinctureAssets = Object.freeze({
        isPackageReady: name => packages.includes(name),
        isLoaded: (path, hash) => records.some(record => (record.path === path || record.url === path) && (!hash || hash === record.sha256)),
        getInfo: () => Object.freeze({owner: 'portable-bundle', bundleId: manifest.bundleId, packages, assets: Object.freeze([...records])}),
    });
}

// New bundles reference bytes already downloaded and integrity-checked as assets.
// Keep legacy base64 bundles readable; only encode on demand for Python resources.
export function preparePackageResources(bundle, contents) {
    if (!bundle || !bundle.files || typeof bundle.files !== "object" || Array.isArray(bundle.files)
        || (bundle.format !== undefined && bundle.format !== 'asset-references-v1')) throw new Error("Invalid package resources");
    const files = new Map();
    for (const [path, entry] of Object.entries(bundle.files)) {
        relativePath(path);
        if (path.endsWith('.py') || path.endsWith('.pyc')) throw new Error("Invalid package resource");
        if (typeof entry === 'string' && bundle.format === undefined) files.set(path, entry);
        else if (bundle.format === 'asset-references-v1' && entry && typeof entry === 'object'
            && !Array.isArray(entry) && Object.keys(entry).length === 1 && entry.asset === 'vendor/' + path
            && contents.get(entry.asset) instanceof Uint8Array) files.set(path, contents.get(entry.asset));
        else throw new Error(`Invalid or unverified package resource: ${path}`);
    }
    const get = path => {
        if (!files.has(path)) throw new Error(`Unknown package resource: ${path}`);
        return files.get(path);
    };
    return {
        paths: [...files.keys()],
        readBytes(path) {
            const value = get(path);
            return typeof value === 'string' ? Uint8Array.from(atob(value), ch => ch.charCodeAt(0)) : value;
        },
        readBase64(path) {
            const value = get(path);
            if (typeof value === 'string') return value;
            const chunks = [];
            for (let start = 0; start < value.length; start += 32768) chunks.push(String.fromCharCode(...value.subarray(start, start + 32768)));
            return btoa(chunks.join(''));
        },
    };
}

export function installResources(runtime, resources) {
    for (const path of resources.paths) {
        const directory = path.slice(0, path.lastIndexOf('/'));
        if (path.includes('/')) runtime.FS.mkdirTree('/'+directory);
        runtime.FS.writeFile('/'+path, resources.readBytes(path));
    }
}

function loadAsset(url, stylesheet = false, integrity = null, id = null) {
    return new Promise((resolve, reject) => {
        const node = document.createElement(stylesheet ? "link" : "script");
        if (stylesheet) { node.rel = "stylesheet"; node.href = url; }
        else { node.src = url; node.async = false; }
        if (integrity) { node.integrity = integrity; node.crossOrigin = "anonymous"; }
        if (id) node.id = id;
        node.onload = () => resolve();
        node.onerror = () => reject(new Error(`Unable to load browser asset: ${url}`));
        document.head.appendChild(node);
    });
}

function bffRequest(config, module, className, method, args, options = {}) {
    if (!/^[A-Za-z_]\w*$/.test(config.application || "")) throw new Error("A BFF application is required");
    if (!/^[A-Za-z_]\w*(\/[A-Za-z_]\w*)*$/.test(module)
        || !/^[A-Za-z_]\w*$/.test(className) || !/^[A-Za-z_]\w*$/.test(method)) {
        throw new Error("Invalid BFF target");
    }
    const cookies = document.cookie.split(";").map(value => value.trim());
    const cookieName = config.csrfCookieName || "pytincture-dev-csrf";
    const cookie = cookies.find(value => value.startsWith(`${cookieName}=`));
    const csrf = cookie ? decodeURIComponent(cookie.slice(cookieName.length + 1)) : "";
    const httpMethod = options.method || "POST";
    if (!["POST", "GET", "PUT", "PATCH", "DELETE"].includes(httpMethod)) throw new Error("Unsupported browser BFF HTTP method");
    return {
        url: `/${config.application}/classcall/${module}/${className}/${method}`,
        init: {
            method: httpMethod, credentials: "same-origin",
            headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
            ...(httpMethod === "GET" ? {} : {body: JSON.stringify(args)}),
        },
    };
}

function bffError(status, className, method, getHeader) {
    const setting = String(getHeader('X-Pytincture-Limit') || '');
    const value = String(getHeader('X-Pytincture-Limit-Value') || '');
    const observed = String(getHeader('X-Pytincture-Limit-Observed') || '');
    let message = `BFF ${className}.${method} failed (${status})`;
    const valid = /^(?:BFF_[A-Z0-9_]{1,124}|MAX_REQUEST_BODY_BYTES)$/.test(setting)
        && /^[0-9]{1,24}(?:\.[0-9]{1,6})?$/.test(value);
    if (valid) {
        message += `: ${setting}=${value}`;
        if (/^[0-9]{1,24}(?:\.[0-9]{1,6})?$/.test(observed)) message += `; observed at least ${observed}`;
    }
    const error = new Error(message);
    error.status_code = status;
    error.limit_setting = valid ? setting : null;
    error.limit_value = valid ? value : null;
    return error;
}

// An expired session goes to the application's login page, as it does for
// generated clients. The path comes from the bound application, never from the
// page URL, which may carry a query or fragment. The error is still raised, so
// the caller doesn't mistake the call for one that returned data, and nothing
// waits on a navigation the user may cancel.
function bffFailure(config, status, className, method, getHeader) {
    const error = bffError(status, className, method, getHeader);
    if (status === 401) {
        error.sign_in_required = true;
        try { if (globalThis.location) globalThis.location.href = `/${config.application}/login`; } catch { /* no page to navigate */ }
    }
    return error;
}

// Outwait the server so its typed timeout error arrives. A method's declared
// timeout wins over the deployment value the page supplied at load.
export function bffTimeoutMs(config, declaredSeconds) {
    const seconds = [declaredSeconds, config.bffTimeouts?.callSeconds, 30]
        .find(value => Number.isFinite(value) && value > 0);
    return Math.min(Math.max(35, seconds + 5) * 1000, 2147483647);
}

export function createBffCaller(config) {
    if (!/^[A-Za-z_]\w*$/.test(config.application || "")) throw new Error("A BFF application is required");
    return async (module, className, method, args = {}, options = {}) => {
        const request = bffRequest(config, module, className, method, args, options);
        const response = await fetch(request.url, {...request.init, signal: AbortSignal.timeout(Math.ceil(bffTimeoutMs(config, options.timeoutSeconds)))});
        if (!response.ok) throw bffFailure(config, response.status, className, method, name => response.headers?.get(name));
        return response.json();
    };
}

export function createBffSyncCaller(config) {
    return (module, className, method, args = {}, options = {}) => {
        const {url, init} = bffRequest(config, module, className, method, args, options);
        const request = new XMLHttpRequest();
        request.open(init.method, url, false);
        for (const [name, value] of Object.entries(init.headers)) request.setRequestHeader(name, value);
        request.send(init.body ?? null);
        if (request.status < 200 || request.status >= 300) throw bffFailure(config, request.status, className, method, name => request.getResponseHeader(name));
        return JSON.parse(request.responseText);
    };
}

export function createBffStreamCaller(config) {
    return async (module, className, method, args = {}, options = {}) => {
        const {url, init} = bffRequest(config, module, className, method, args, options);
        const controller = new AbortController();
        const response = await fetch(url, {...init, signal: controller.signal});
        if (!response.ok) { controller.abort(); throw bffFailure(config, response.status, className, method, name => response.headers?.get(name)); }
        return readBffStream(response, {raw: options.raw}, () => controller.abort());
    };
}

const DOWNLOAD_WRITE_BYTES = 1024 * 1024;
const DOWNLOAD_ERROR_BODY_BYTES = 64 * 1024;
const MEDIA_TYPE = /^[a-z0-9!#$&^_.+-]+\/[a-z0-9!#$&^_.+-]+$/;

// The name is offered to the save dialog as it is, so a doubtful one is refused, not repaired.
export function validDownloadFilename(name) {
    return typeof name === "string" && name.length >= 1 && name.length <= 200
        && !/[\\/:*?"<>|\u0000-\u001f\u007f-\u009f\u200e\u200f\u202a-\u202e\u2066-\u2069]/.test(name)
        && !/^[. ]|[. ]$/.test(name)
        && !/^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(name);
}

// One read, given up when no data comes in time or the request is aborted.
function readWithin(reader, milliseconds, signal) {
    let timer, onAbort;
    return Promise.race([reader.read(), new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error("BFF download stalled")), milliseconds);
        onAbort = () => reject(new Error("BFF download aborted"));
        if (signal.aborted) onAbort(); else signal.addEventListener("abort", onAbort);
    })]).finally(() => { clearTimeout(timer); signal.removeEventListener("abort", onAbort); });
}

// Only a short code leaves an error body: never its message or anything else.
async function downloadErrorCode(reader, idleMs, signal) {
    const chunks = [];
    let size = 0;
    try {
        while (true) {
            const {done, value} = await readWithin(reader, idleMs, signal);
            if (done) break;
            size += value.byteLength;
            if (size > DOWNLOAD_ERROR_BODY_BYTES) return null;
            chunks.push(value);
        }
        const bytes = new Uint8Array(size);
        let offset = 0;
        for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
        const body = JSON.parse(new TextDecoder("utf-8", {fatal: true}).decode(bytes));
        if (!body || typeof body !== "object" || Array.isArray(body)) return null;
        for (const key of ["error_code", "code"]) {
            if (typeof body[key] === "string" && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(body[key])) return body[key];
        }
    } catch { /* An unreadable error body has no code. */ }
    return null;
}

/* Save a BFF method's binary response to a file the user picks, without
 * holding it in memory. Returns {result, cancel} at once; result never
 * rejects. Call it directly from the click handler: the save dialog opens
 * before the first await, and the request is only sent once a file is chosen. */
export function createBffDownloadCaller(config) {
    if (!/^[A-Za-z_]\w*$/.test(config.application || "")) throw new Error("A BFF application is required");
    return (module, className, method, args = {}, options = {}) => {
        const outcome = (status, code = null, extra = {}) => Object.freeze(
            {status, code, appCode: null, httpStatus: null, bytes: 0, cleanedUp: true, ...extra});
        const settled = (status, code) => ({result: Promise.resolve(outcome(status, code)), cancel: () => false});
        let request, expectedType, idleMs;
        try {
            options = options || {};
            request = bffRequest(config, module, className, method, args, options);
            expectedType = String(options.contentType ?? "").trim().toLowerCase();
            const idleSeconds = options.idleTimeoutSeconds ?? 60;
            if (!validDownloadFilename(options.filename) || !MEDIA_TYPE.test(expectedType)
                || !(Number.isFinite(idleSeconds) && idleSeconds > 0)
                || (options.onProgress != null && typeof options.onProgress !== "function")) throw new Error("Invalid download");
            idleMs = Math.min(idleSeconds * 1000, 2147483647);
        } catch { return settled("failed", "invalid-request"); }
        if (globalThis.isSecureContext !== true || typeof globalThis.showSaveFilePicker !== "function") {
            return settled("failed", "unsupported");
        }
        let picking;
        try { picking = Promise.resolve(globalThis.showSaveFilePicker({suggestedName: options.filename})); }
        catch (error) { picking = Promise.reject(error); }

        const controller = new AbortController();
        let state = "active", received = 0, lastProgress = -Infinity;
        const cancelled = () => state === "cancelled";
        const progress = (total, force = false) => {
            if (!options.onProgress) return;
            const now = Date.now();
            if (!force && now - lastProgress < 100) return;
            lastProgress = now;
            try { Promise.resolve(options.onProgress(received, total)).catch(() => {}); } catch { /* Progress is advisory. */ }
        };
        const run = async () => {
            let handle;
            try { handle = await picking; }
            catch (error) { return error?.name === "AbortError" ? outcome("cancelled") : outcome("failed", "save-failed"); }
            if (cancelled()) return outcome("cancelled");
            let response, reader = null, writable = null;
            // Stop the request and discard the partial file; cleanedUp says whether that worked.
            const stop = async (status, code, extra = {}) => {
                controller.abort();
                if (reader) await reader.cancel().catch(() => {});
                let cleanedUp = true;
                if (writable) await writable.abort().catch(() => { cleanedUp = false; });
                return cancelled() ? outcome("cancelled", null, {bytes: received, cleanedUp})
                    : outcome(status, code, {bytes: received, cleanedUp, ...extra});
            };
            const headerTimer = setTimeout(() => controller.abort(), bffTimeoutMs(config, options.timeoutSeconds));
            try {
                response = await fetch(request.url, {...request.init, redirect: "error", cache: "no-store", signal: controller.signal});
            } catch { return stop("failed", "interrupted"); }
            finally { clearTimeout(headerTimer); }
            const httpStatus = response.status;
            const header = name => response.headers.get(name) ?? "";
            if (httpStatus !== 200) {
                const code = {401: "sign-in-required", 403: "permission-denied", 404: "not-found", 410: "expired"}[httpStatus] || "server-error";
                return stop("failed", code, {httpStatus});
            }
            const type = header("content-type").split(";")[0].trim().toLowerCase();
            const json = value => value === "application/json" || value.endsWith("+json");
            const attachment = /^\s*attachment\s*(;|$)/i.test(header("content-disposition"));
            if (json(type) && !(json(expectedType) && attachment)) {
                reader = response.body?.getReader() ?? null;
                const appCode = reader ? await downloadErrorCode(reader, idleMs, controller.signal) : null;
                return stop("failed", "app-error", {httpStatus, appCode});
            }
            const encoding = header("content-encoding").trim().toLowerCase();
            const declared = header("content-length").trim();
            const total = Number(declared);
            if (type !== expectedType || (encoding && encoding !== "identity")
                || !/^\d{1,16}$/.test(declared) || !Number.isSafeInteger(total) || !response.body) {
                return stop("failed", "invalid-response", {httpStatus});
            }
            reader = response.body.getReader();
            try { writable = await handle.createWritable(); }
            catch { return stop("failed", "save-failed", {httpStatus}); }
            while (true) {
                let chunk;
                try { chunk = await readWithin(reader, idleMs, controller.signal); }
                catch { return stop("failed", "interrupted", {httpStatus}); }
                if (chunk.done) break;
                received += chunk.value.byteLength;
                if (received > total) return stop("failed", "size-mismatch", {httpStatus});
                try {
                    for (let start = 0; start < chunk.value.byteLength; start += DOWNLOAD_WRITE_BYTES) {
                        await writable.write(chunk.value.subarray(start, start + DOWNLOAD_WRITE_BYTES));
                    }
                } catch { return stop("failed", "save-failed", {httpStatus}); }
                progress(total);
            }
            if (cancelled()) return stop("cancelled");
            if (received !== total) return stop("failed", "size-mismatch", {httpStatus});
            // Past this point the file is being committed and can't be called back.
            state = "committing";
            try { await writable.close(); }
            catch { return stop("failed", "save-failed", {httpStatus}); }
            progress(total, true);
            return outcome("completed", null, {httpStatus, bytes: received});
        };
        const result = run().catch(() => outcome("failed", "interrupted", {bytes: received, cleanedUp: false}))
            .finally(() => { state = "done"; });
        return {
            result,
            cancel() {
                if (state !== "active") return false;
                state = "cancelled";
                controller.abort();
                return true;
            },
        };
    };
}

// The build enforces the same two numbers (MAX_SOURCE_FILES and
// MAX_SOURCE_BYTES in browser_sources.py); change them together.
const MAX_SOURCE_FILES = 1024;
const MAX_SOURCE_BYTES = 8 * 1024 * 1024;

export function installSources(runtime, bundle) {
    const files = bundle?.files;
    if (!files || typeof files !== "object" || Array.isArray(files)) throw new Error("Invalid Python source bundle");
    const count = Object.keys(files).length;
    if (count > MAX_SOURCE_FILES) throw new Error(`Python source bundle exceeds ${MAX_SOURCE_FILES} files: it has ${count}`);
    let size = 0;
    for (const [path, source] of Object.entries(files)) {
        relativePath(path);
        if (!path.endsWith(".py") || typeof source !== "string") throw new Error("Invalid Python source file");
        size += new TextEncoder().encode(source).length;
        if (size > MAX_SOURCE_BYTES) throw new Error("Python source bundle exceeds 8 MiB");
        const directory = path.slice(0, path.lastIndexOf("/"));
        if (path.includes("/")) runtime.FS.mkdirTree(`/${directory}`);
        runtime.FS.writeFile(`/${path}`, source);
    }
}

export function createOnceCallable(callback) {
    if (typeof callback !== 'function') throw new TypeError('Expected a callable');
    const once = (...args) => {
        if (callback === null) throw new Error('Once callable has already been called or destroyed');
        const invoke = callback;
        callback = null;
        return invoke(...args);
    };
    once.destroy = () => { callback = null; };
    return once;
}

export function createEventCallback(callback) {
    if (typeof callback !== 'function') throw new TypeError('Expected a callable');
    const listener = (...args) => callback === null ? undefined : callback(...args);
    listener.destroy = () => { callback = null; };
    return listener;
}

export function evaluatePythonJavascript(code, widget = false) {
    try {
        if (typeof code !== 'string') throw new TypeError('run_js requires a string');
        const scope = widget ? globalThis.pytinctureWidgetBridge : globalThis;
        return {ok: true, value: scope.eval(code)};
    } catch (error) {
        // A thrown JS exception can bypass Python handlers in MicroPython's FFI.
        // Return an envelope so Python can raise an ordinary catchable exception.
        return {ok: false, error: String(error)};
    }
}

export async function runBrowserApplication(config, status = () => {}) {
    globalThis.pytinctureRunJavascript = evaluatePythonJavascript;
    globalThis.pytinctureCreateOnceCallable = createOnceCallable;
    globalThis.pytinctureCreateEventCallback = createEventCallback;
    const engine = config.runtime || "pyodide";
    if (config.deliveryMode !== "portable-bundle") throw new Error("Portable loader requires deliveryMode=portable-bundle");
    const phase = config._measurePhase || (async (_stage, _resource, callback) => callback());
    if (!config.runtimeManifestUrl) throw new Error(`${engine} requires an application runtime manifest`);
    const manifestUrl = sameOriginUrl(config.runtimeManifestUrl, location.href);
    status(`Preparing ${engine}…`);
    const manifest = validateRuntimeManifest(decodeJson(await phase("bundle-manifest", manifestUrl, () => fetchBytes(manifestUrl, 1048576))), engine);
    for (const name of manifest.requiredBrowserApis) {
        let value = globalThis;
        for (const part of name.split('.')) value = value?.[part];
        if (value == null) throw new Error(`Required browser API unavailable: ${name}`);
    }
    const assetBase = new URL(manifest.assetBase, manifestUrl).href;
    const asset = path => sameOriginUrl(relativePath(path), assetBase);
    config._runtimeInfo?.({bundleId: manifest.bundleId, compatibilityProfile: manifest.profile});
    const contents = await phase("bundle-download", assetBase, () => verifyBundle(manifest, asset, engine));
    status("Loading application assets…");
    await phase("asset-loading", assetBase, async () => {
        await Promise.all(manifest.styles.map(path => loadAsset(asset(path), true, sri(manifest.integrity[path]), manifest.styleIds?.[path])));
        for (const path of manifest.scripts) await loadAsset(asset(path), false, sri(manifest.integrity[path]));
    });
    // Publish only after every asset succeeded; widget hooks must not infer readiness from a partial load.
    publishLoadedAssets(manifest, asset);
    const {createWidgetAssetBridge} = await import('./widget-assets.js');
    globalThis.pytinctureWidgetBridge = createWidgetAssetBridge(globalThis,
        [...manifest.scripts.map(path => ({path, type: 'script'})),
            ...manifest.styles.map(path => ({path, type: 'style'}))].map(item => ({
                ...item, url: asset(item.path), text: new TextDecoder().decode(contents.get(item.path)),
            })));

    let invoke;
    let capturedOutput = null;
    let consoleOutput = [];
    let queue = Promise.resolve();
    const handle = {
        engine, runtime: null,
        call(name, payload) {
            if (!/^[A-Za-z_]\w*$/.test(name)) return Promise.reject(new Error("Invalid client function name"));
            queue = queue.catch(() => {}).then(() => {
                if (!invoke) throw new Error("Browser runtime is not ready");
                return invoke(name, payload);
            });
            return queue;
        },
    };
    const host = await phase("host-import", asset(manifest.host), () => import(asset(manifest.host)));
    if (typeof host.setup !== "function") throw new Error("Browser host must export setup(context)");
    await host.setup({
        engine, runtimes: [...manifest.runtimes], application: config.application,
        callBff: createBffCaller(config), callBffSync: createBffSyncCaller(config),
        streamBff: createBffStreamCaller(config), downloadBff: createBffDownloadCaller(config),
        invoke: handle.call, assetUrl: asset,
    });
    const resourceBundle = preparePackageResources(decodeJson(contents.get(manifest.resources)), contents);
    globalThis.pytinctureResourcePaths = JSON.stringify(resourceBundle.paths);
    globalThis.pytinctureReadResourceBytes = path => resourceBundle.readBase64(path);

    status(`Loading ${engine}…`);
    let runtime;
    if (engine === "micropython") {
        const { loadMicroPython } = await phase("runtime-download", asset(manifest.micropython.module), () => import(asset(manifest.micropython.module)));
        runtime = await phase("runtime-initialization", asset(manifest.micropython.wasm), () => loadMicroPython({
            url: asset(manifest.micropython.wasm),
            heapsize: manifest.micropython.heapBytes ?? 8 * 1024 * 1024,
            linebuffer: false,
            stdout: bytes => {
                if (capturedOutput !== null) {
                    if (capturedOutput.length <= 1024 * 1024) capturedOutput.push(...bytes);
                } else {
                    for (const byte of bytes) {
                        if (byte === 10) {
                            console.log(new TextDecoder().decode(Uint8Array.from(consoleOutput)));
                            consoleOutput = [];
                        } else consoleOutput.push(byte);
                    }
                }
            },
        }));
    } else {
        const base = sameOriginUrl(config.pyodideBaseUrl, location.href);
        if (typeof globalThis.loadPyodide !== "function") await phase("runtime-download", new URL("pyodide.js", base).href, () => loadAsset(new URL("pyodide.js", base).href));
        runtime = await phase("runtime-initialization", base, () => globalThis.loadPyodide({ indexURL: base }));
    }
    if (engine === 'pyodide' && runtime.version !== manifest.runtimeRequirements.pyodide) throw new Error('Pyodide version does not match the portable profile');
    handle.runtime = runtime;
    // Widgets can run short synchronous Python snippets without loading a second interpreter.
    handle.captureOutput = source => {
        if (typeof source !== "string" || source.length > 1024 * 1024) throw new Error("Invalid Python snippet");
        if (engine === "micropython") {
            if (capturedOutput !== null) throw new Error("Nested output capture is not supported");
            capturedOutput = [];
            try {
                runtime.runPython(`exec(${JSON.stringify(source)}, {})`);
                if (capturedOutput.length > 1024 * 1024) throw new Error("Python output exceeds 1 MiB");
                return new TextDecoder().decode(Uint8Array.from(capturedOutput));
            } finally { capturedOutput = null; }
        }
        const program = `import io, contextlib\nwith contextlib.redirect_stdout(io.StringIO()) as output:\n    exec(${JSON.stringify(source)}, {})\noutput.getvalue()`;
        return runtime.runPython(program);
    };
    globalThis.pytinctureBrowserRuntime = handle;
    status("Installing application bundle…");
    await phase("bundle-installation", asset(manifest.targets[engine].sources), async () => {
        installSources(runtime, decodeJson(contents.get(manifest.targets[engine].sources)));
        installResources(runtime, resourceBundle);
    });
    status("Importing application…");
    if (config.environmentCatalogUrl) {
        if (engine !== 'pyodide') throw new Error('Environment bundles require Pyodide');
        const {bootstrapEnvironment} = await import('./microapps.js');
        await bootstrapEnvironment(runtime, {catalogUrl: config.environmentCatalogUrl,
                                             assetOrigins: config.environmentAssetOrigins});
    }
    await phase("module-import", manifest.entrypoint, () => runtime.runPythonAsync(`import sys\nsys.path.insert(0, '/')\nimport ${manifest.entrypoint} as _pytincture_client`));
    invoke = async (name, payload) => {
        if (payload !== undefined && typeof payload !== "string") throw new Error("Interpreter callback payload must be a JSON string");
        runtime.globals.set("_pytincture_payload", payload ?? "");
        await runtime.runPythonAsync(`await _pytincture_client.${name}(${payload === undefined ? "" : "_pytincture_payload"})`);
    };
    status("Running application entrypoint…");
    await phase("application-entrypoint", manifest.entrypoint, () => handle.call("main"));
    return handle;
}
