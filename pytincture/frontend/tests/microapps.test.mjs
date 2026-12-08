import assert from 'node:assert/strict';
import test from 'node:test';
import { MicroappClient, validateMicroappCatalog, PyodideMicroappAdapter } from '../microapps.js';
const wheel = new TextEncoder().encode('approved browser wheel');
const sha256 = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', wheel)), b => b.toString(16).padStart(2, '0')).join('');
function app(release = 'a'.repeat(64)) {
    return {id: 'orders', release, version: '0.1.0', application: 'orders',
        bff_base: `/_microapps/releases/orders/${release}/backend/orders`,
        browser: {url: `/_microapps/releases/orders/${release}/browser/ui.whl`, sha256,
            bytes: wheel.length, entrypoint: 'orders_ui:mount', top_modules: ['orders_ui'], runtime: 'pyodide', runtime_version: '0.29.3'}};
}
function fixture() {
    let catalog = {schema: 1, revision: 0, apps: []};
    const calls = [], installed = [];
    const adapter = {install: async (item, data) => installed.push([item, data]),
        invoke: async (item, hook, context) => {
            calls.push(hook);
            if (hook === 'mount') {
                context.root.textContent = String(await context.callBff('services.py', 'Data', 'read'));
                context.addCleanup(() => calls.push('cleanup'));
            }
        }};
    const fetch = async (url, options) => {
        if (url.endsWith('/catalog')) return new Response(JSON.stringify(catalog));
        if (url.endsWith('/ui.whl')) return new Response(wheel);
        assert.match(url, /\/backend\/orders\/classcall\/services.py\/Data\/read$/);
        assert.equal(options.credentials, 'same-origin');
        return new Response('42');
    };
    const client = new MicroappClient({adapter, fetch, baseUrl: 'https://platform.test/', onError: error => { throw error; }});
    return {client, installed, calls, setCatalog: value => { catalog = value; }};
}

test('open client discovers and mounts a later installation without startup/reload', async () => {
    const f = fixture(); await f.client.refresh(); assert.equal(f.client.available.size, 0);
    f.setCatalog({schema: 1, revision: 1, apps: [app()]}); await f.client.refresh();
    const root = {replaceChildren() { this.textContent = ''; }};
    await f.client.mount('orders', root);
    assert.equal(root.textContent, '42'); assert.equal(f.installed.length, 1);
    await f.client.unmount('orders');
    assert.deepEqual(f.calls, ['mount', 'unmount', 'cleanup']); assert.equal(root.textContent, '');
});
test('hash mismatch rejects code before adapter execution', async () => {
    const f = fixture(), item = app(); item.browser.sha256 = '0'.repeat(64);
    f.setCatalog({schema: 1, revision: 1, apps: [item]}); await f.client.refresh();
    await assert.rejects(f.client.install('orders'), /integrity/); assert.equal(f.installed.length, 0);
});
test('upgrade preserves old release without silent replacement', async () => {
    const f = fixture(); f.setCatalog({schema: 1, revision: 1, apps: [app()]}); await f.client.refresh(); await f.client.install('orders');
    f.setCatalog({schema: 1, revision: 2, apps: [app('b'.repeat(64))]}); await f.client.refresh();
    await assert.rejects(f.client.install('orders'), /reload/);
    assert.equal(f.client.installed.get('orders').release, 'a'.repeat(64));
});
test('identical bundled release needs no reinstallation', async () => {
    const f = fixture(); f.client.bundledApps = {orders: app().release};
    f.setCatalog({schema: 1, revision: 1, apps: [app()]}); await f.client.refresh(); await f.client.install('orders');
    assert.equal(f.installed.length, 0);
});
test('catalog cannot redirect assets off origin', () => {
    const item = app(); item.browser.url = 'https://evil.test/ui.whl';
    assert.throws(() => validateMicroappCatalog({schema: 1, revision: 1, apps: [item]}, 'https://platform.test/'), /origin/);
});
test('duplicate ids are rejected', () => {
    assert.throws(() => validateMicroappCatalog({schema: 1, revision: 1, apps: [app(), app()]}, 'https://platform.test/'), /Invalid/);
});
test('incompatible runtime rejects before extraction', async () => {
    let unpacked = false;
    const adapter = new PyodideMicroappAdapter({version: 'wrong', unpackArchive() { unpacked = true; }, pyimport() {}});
    await assert.rejects(adapter.install(app(), wheel), /runtime/); assert.equal(unpacked, false);
});
test('loaded module conflicts reject before extraction', async () => {
    let unpacked = false;
    const adapter = new PyodideMicroappAdapter({version: '0.29.3', runPython() { return '["orders_ui"]'; }, unpackArchive() { unpacked = true; }, pyimport() {}});
    await assert.rejects(adapter.install(app(), wheel), /conflict/); assert.equal(unpacked, false);
});

test('cleanup errors still clear UI and release the mounted slot', async () => {
    const f = fixture(); const ran = [];
    f.client.adapter.invoke = async (item, hook, context) => {
        if (hook === 'mount') {
            context.addCleanup(() => ran.push('last'));
            context.addCleanup(() => { throw new Error('cleanup failed'); });
            context.root.textContent = 'mounted';
        }
    };
    f.setCatalog({schema: 1, revision: 1, apps: [app()]}); await f.client.refresh();
    const root = {replaceChildren() { this.textContent = ''; }};
    await f.client.mount('orders', root);
    await assert.rejects(f.client.unmount('orders'), /cleanup/i);
    assert.deepEqual(ran, ['last']); assert.equal(root.textContent, '');
    assert.equal(f.client.mounted.size, 0);
});


test('legacy runtime source remains a classic script; live loading is opt-in', async () => {
    const {readFile} = await import('node:fs/promises');
    const {Script} = await import('node:vm');
    const source = await readFile(new URL('../pytincture.js', import.meta.url), 'utf8');
    assert.doesNotThrow(() => new Script(source));
    assert.match(source, /createPytinctureMicroappClient/);
});

test('snapshot inventory automatically skips individual wheel installation', async () => {
    const f = fixture(), item = app();
    f.client.adapter.installSnapshot = async () => ({schema: 1, apps: {orders: {release: item.release}}});
    f.client.fetch = async url => url.endsWith('/catalog')
        ? new Response(JSON.stringify({schema: 1, revision: 1, apps: [item], snapshot: {
            selection: 'c'.repeat(64), sha256, bytes: wheel.length,
            url: '/environment.zip', runtime: {engine: 'pyodide', version: '0.29.3'}}}))
        : (assert.ok(url.endsWith('/environment.zip')), new Response(wheel));
    await f.client.initializeSnapshot();
    await f.client.install('orders');
    assert.deepEqual(f.client.bundledApps, {orders: item.release});
    assert.equal(f.installed.length, 0);
});

test('S3 wheel URLs retain signatures and omit platform credentials', async () => {
    const f = fixture(), item = app();
    const signed = 'https://bucket.s3.us-east-1.amazonaws.com/ui.whl?X-Amz-Signature=abc';
    item.browser.url = signed;
    f.client.assetOrigins = ['https://bucket.s3.us-east-1.amazonaws.com'];
    f.client.fetch = async (url, options) => {
        if (url.endsWith('/catalog')) return new Response(JSON.stringify({schema: 1, revision: 1, apps: [item]}));
        assert.equal(url, signed); assert.equal(options.credentials, 'omit');
        return new Response(wheel);
    };
    await f.client.refresh(); await f.client.install('orders');
    assert.equal(f.installed.length, 1);
});

test('BFF revision loads missing app but preserves an already loaded upgrade', async () => {
    const f = fixture(); f.setCatalog({schema: 1, revision: 1, apps: [app()]});
    await f.client.refresh(); await f.client.install('orders');
    const reports = {...app(), id: 'reports'};
    const upgrades = []; f.client.autoSync = true;
    f.client.onUpdateRequired = (next, previous) => upgrades.push([next.release, previous.release]);
    f.setCatalog({schema: 1, revision: 2, apps: [app('b'.repeat(64)), reports]});
    const response = {url: 'https://platform.test/shell/classcall/ping.py/Ping/read', headers: new Headers({
        'x-pytincture-bundle': 'c'.repeat(64), 'x-pytincture-revision': '2'})};
    f.client.noticeBffResponse(response);
    await f.client.refreshing;
    assert.equal(f.client.installed.get('orders').release, 'a'.repeat(64));
    assert.equal(f.client.installed.get('reports').release, reports.release);
    assert.deepEqual(upgrades, [['b'.repeat(64), 'a'.repeat(64)]]);
    assert.equal(f.installed.length, 2);
});

test('off-origin BFF response cannot prompt catalog refresh', () => {
    const f = fixture(); f.client.autoSync = true;
    f.client.noticeBffResponse({url: 'https://other.test/classcall/a', headers: new Headers({
        'x-pytincture-bundle': 'c'.repeat(64), 'x-pytincture-revision': '99'})});
    assert.equal(f.client.refreshing, null);
});

test('an app named constructor is not mistaken for a bundled prototype property', async () => {
    const f = fixture(); f.setCatalog({schema: 1, revision: 1, apps: [{...app(), id: 'constructor'}]});
    await f.client.refresh(); await f.client.install('constructor');
    assert.equal(f.installed.length, 1);
});

test('streamBff splits NDJSON, passes raw text through, and aborts the fetch on close', async () => {
    const encoder = new TextEncoder();
    const requests = [];
    let cancelled = 0;
    // An open stream stays open, like a BFF waiting between items.
    const streamOf = (chunks, open = false) => new ReadableStream({
        start(controller) {
            for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
            if (!open) controller.close();
        },
        cancel() { cancelled += 1; },
    });
    const bodies = {
        feed: () => streamOf(['{"n":1}\n{"n"', ':2}\n\n']),
        text: () => streamOf(['ab', 'c']),
        slow: () => streamOf(['"first"\n'], true),
    };
    let catalog = {schema: 1, revision: 1, apps: [app()]};
    let context;
    const adapter = {install: async () => {}, invoke: async (item, hook, value) => { if (hook === 'mount') context = value; }};
    const fetch = async (url, options) => {
        if (url.endsWith('/catalog')) return new Response(JSON.stringify(catalog));
        if (url.endsWith('/ui.whl')) return new Response(wheel);
        const method = url.split('/').pop();
        requests.push({method, options});
        if (method === 'missing') return new Response('nope', {status: 404});
        return new Response(bodies[method]());
    };
    const client = new MicroappClient({adapter, fetch, baseUrl: 'https://platform.test/', onError: error => { throw error; }});
    await client.refresh();
    await client.mount('orders', {replaceChildren() {}});

    const drain = async reader => {
        const values = [];
        for (;;) {
            const packet = JSON.parse(await reader.next());
            if (packet.done) return values;
            values.push(packet.value);
        }
    };
    assert.deepEqual(await drain(await context.streamBff('services.py', 'Data', 'feed', [], {count: 2})), [{n: 1}, {n: 2}]);
    assert.equal((await drain(await context.streamBff('services.py', 'Data', 'text', [], {}, {raw: true}))).join(''), 'abc');

    const slow = await context.streamBff('services.py', 'Data', 'slow');
    assert.deepEqual(JSON.parse(await slow.next()), {done: false, value: 'first'});
    const signal = requests.at(-1).options.signal;
    assert.equal(signal.aborted, false);
    await slow.close();
    await slow.close();
    assert.equal(signal.aborted, true);
    assert.equal(cancelled, 1);
    assert.equal(JSON.parse(await slow.next()).done, true);

    // Same request as callBff: POST, same origin, JSON envelope.
    assert.equal(requests[0].options.method, 'POST');
    assert.equal(requests[0].options.credentials, 'same-origin');
    assert.deepEqual(JSON.parse(requests[0].options.body), {args: [], kwargs: {count: 2}});
    await assert.rejects(context.streamBff('services.py', 'Data', 'missing'), /\(404\)/);
    assert.equal(requests.at(-1).options.signal.aborted, true);
    await assert.rejects(context.streamBff('../x.py', 'Data', 'feed'), /Invalid BFF target/);
});
