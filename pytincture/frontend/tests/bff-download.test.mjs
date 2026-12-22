import assert from 'node:assert/strict';
import test from 'node:test';
import {readFile} from 'node:fs/promises';
import {createBffDownloadCaller, validDownloadFilename} from '../browser-runtimes.js';

const BINARY = Uint8Array.from({length: 256}, (_, index) => index);

function body(chunks, {fail = false, hang = false} = {}) {
    let index = 0;
    return new ReadableStream({pull(controller) {
        if (index < chunks.length) return controller.enqueue(chunks[index++]);
        if (fail) return controller.error(new TypeError('network error'));
        if (!hang) controller.close();
    }});
}

function binaryResponse(chunks = [BINARY], headers = {}, options = {}) {
    const size = chunks.reduce((total, chunk) => total + chunk.byteLength, 0);
    return new Response(body(chunks, options), {headers: {
        'Content-Type': 'application/octet-stream', 'Content-Length': String(size), ...headers}});
}

/* Fakes the save dialog and its writable file. */
async function withBrowser(respond, run, {secure = true, picker = 'ok', write = 'ok', close = 'ok', abort = 'ok'} = {}) {
    const prior = {fetch: globalThis.fetch, document: globalThis.document,
        secure: globalThis.isSecureContext, picker: globalThis.showSaveFilePicker};
    const seen = {requests: [], picked: [], writes: [], closed: 0, aborted: 0, events: []};
    seen.saved = () => Buffer.concat(seen.writes.map(part => Buffer.from(part)));
    const writable = {
        async write(part) { if (write === 'fail') throw new Error('disk full'); seen.writes.push(part.slice()); },
        async close() { seen.events.push('close'); if (close === 'fail') throw new Error('commit failed'); if (close === 'slow') await seen.release; seen.closed++; },
        async abort() { seen.aborted++; if (abort === 'fail') throw new Error('locked'); },
    };
    seen.release = new Promise(resolve => { seen.finishClose = resolve; });
    globalThis.document = {cookie: 'pytincture-dev-csrf=token%201'};
    globalThis.isSecureContext = secure;
    if (picker === 'missing') delete globalThis.showSaveFilePicker;
    else globalThis.showSaveFilePicker = options => {
        seen.events.push('picker');
        seen.picked.push(options);
        if (picker === 'throws') throw new DOMException('no user gesture', 'SecurityError');
        if (picker === 'dismissed') return Promise.reject(new DOMException('dismissed', 'AbortError'));
        if (picker === 'pending') return new Promise(resolve => { seen.pick = () => resolve({createWritable: async () => writable}); });
        if (picker === 'readonly') return Promise.resolve({createWritable: async () => { throw new Error('denied'); }});
        return Promise.resolve({createWritable: async () => writable});
    };
    globalThis.fetch = (url, init) => {
        seen.events.push('fetch');
        seen.requests.push({url, init});
        return new Promise((resolve, reject) => {
            init.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
            if (init.signal.aborted) return reject(new DOMException('aborted', 'AbortError'));
            Promise.resolve(respond(init, seen)).then(value => value && resolve(value), reject);
        });
    };
    try {
        const download = (options = {}, args = {export_id: 7}) => createBffDownloadCaller({application: 'reports'})(
            'api/exports', 'Exports', 'download', args,
            {filename: 'export.xlsx', contentType: 'application/octet-stream', ...options});
        await run(download, seen);
    } finally {
        globalThis.fetch = prior.fetch;
        for (const [name, key] of [['document', 'document'], ['isSecureContext', 'secure'], ['showSaveFilePicker', 'picker']]) {
            if (prior[key] === undefined) delete globalThis[name]; else globalThis[name] = prior[key];
        }
    }
}

test('a full transfer is saved byte for byte through the authenticated BFF request', async () => {
    const progress = [];
    const chunks = [BINARY.subarray(0, 100), BINARY.subarray(100)];
    await withBrowser(() => binaryResponse(chunks, {'Content-Disposition': 'attachment; filename="../evil.exe"'}), async (download, seen) => {
        const operation = download({onProgress: (received, total) => progress.push([received, total])});
        // The save dialog opened inside the call itself, before anything was awaited or sent.
        assert.deepEqual(seen.events, ['picker']);
        assert.deepEqual(await operation.result, {status: 'completed', code: null, appCode: null,
            httpStatus: 200, bytes: 256, cleanedUp: true});
        assert.deepEqual(seen.picked, [{suggestedName: 'export.xlsx'}]);
        assert.deepEqual([...seen.saved()], [...BINARY]);
        assert.equal(seen.closed, 1);
        assert.equal(seen.aborted, 0);
        const {url, init} = seen.requests[0];
        assert.equal(url, '/reports/classcall/api/exports/Exports/download');
        assert.equal(init.credentials, 'same-origin');
        assert.equal(init.redirect, 'error');
        assert.equal(init.headers['X-CSRF-Token'], 'token 1');
        assert.deepEqual(JSON.parse(init.body), {export_id: 7});
        assert.deepEqual(progress.at(-1), [256, 256]);
        assert.equal(operation.cancel(), false);
    });
});

test('large chunks are written in pieces of at most 1 MiB', async () => {
    const large = new Uint8Array(2 * 1024 * 1024 + 5).fill(7);
    await withBrowser(() => binaryResponse([large]), async (download, seen) => {
        assert.equal((await download().result).status, 'completed');
        assert.deepEqual(seen.writes.map(part => part.byteLength), [1048576, 1048576, 5]);
    });
});

test('a progress callback that throws or rejects does not stop the transfer', async () => {
    await withBrowser(() => binaryResponse(), async download => {
        assert.equal((await download({onProgress: () => { throw new Error('ui gone'); }}).result).status, 'completed');
        assert.equal((await download({onProgress: async () => { throw new Error('ui gone'); }}).result).status, 'completed');
    });
});

test('without the save dialog or a secure context nothing is requested', async () => {
    for (const environment of [{picker: 'missing'}, {secure: false}]) {
        await withBrowser(() => binaryResponse(), async (download, seen) => {
            const operation = download();
            assert.equal(operation.cancel(), false);
            assert.deepEqual(await operation.result, {status: 'failed', code: 'unsupported', appCode: null,
                httpStatus: null, bytes: 0, cleanedUp: true});
            assert.equal(seen.requests.length, 0);
        }, environment);
    }
});

test('invalid requests are refused before the dialog opens', async () => {
    await withBrowser(() => binaryResponse(), async (download, seen) => {
        for (const options of [{filename: '../a.csv'}, {filename: ''}, {filename: 'a\u202egnp.exe'}, {filename: 'CON.txt'},
            {filename: 'a.csv '}, {filename: '.hidden'}, {filename: 'a'.repeat(201)}, {filename: 7}, {contentType: 'csv'},
            {contentType: undefined}, {method: 'TRACE'}, {onProgress: 'yes'}, {idleTimeoutSeconds: 0}]) {
            const result = await download(options).result;
            assert.equal(result.code, 'invalid-request', JSON.stringify(options));
        }
        const badTarget = createBffDownloadCaller({application: 'reports'})('../x', 'Exports', 'download', {},
            {filename: 'a.csv', contentType: 'text/csv'});
        assert.equal((await badTarget.result).code, 'invalid-request');
        assert.deepEqual(seen.events, []);
    });
    assert.ok(validDownloadFilename('Q3 export (final).xlsx'));
    assert.ok(validDownloadFilename('données.csv'));
});

test('HTTP failures map to safe codes and save nothing', async () => {
    const expected = {401: 'sign-in-required', 403: 'permission-denied', 404: 'not-found', 410: 'expired',
        409: 'server-error', 413: 'server-error', 500: 'server-error', 206: 'server-error'};
    for (const [status, code] of Object.entries(expected)) {
        await withBrowser(() => new Response(JSON.stringify({detail: 'secret detail', error_code: 'leak'}),
            {status: Number(status), headers: {'Content-Type': 'application/json'}}), async (download, seen) => {
            const result = await download().result;
            assert.deepEqual(result, {status: 'failed', code, appCode: null, httpStatus: Number(status), bytes: 0, cleanedUp: true});
            assert.equal(seen.writes.length + seen.closed, 0);
            assert.ok(seen.requests[0].init.signal.aborted);
        });
    }
});

test('a JSON error with status 200 yields only its code', async () => {
    const cases = [
        [{error_code: 'export_expired', message: 'Traceback: secret'}, 'export_expired'],
        [{code: 'access-denied', message: 'x'}, 'access-denied'],
        [{error_code: 'first', code: 'second'}, 'first'],
        [{error_code: 'has spaces <script>'}, null],
        [{error_code: 'x'.repeat(65)}, null],
        [{error_code: 42}, null],
        [['export_expired'], null],
    ];
    for (const [payload, appCode] of cases) {
        await withBrowser(() => new Response(JSON.stringify(payload), {headers: {'Content-Type': 'application/json; charset=utf-8'}}),
            async (download, seen) => {
                const result = await download().result;
                assert.deepEqual(result, {status: 'failed', code: 'app-error', appCode, httpStatus: 200, bytes: 0, cleanedUp: true});
                assert.equal(JSON.stringify(result).includes('secret'), false);
                assert.equal(seen.writes.length + seen.closed, 0);
            });
    }
});

test('an error body is read only up to 64 KiB, and bad JSON has no code', async () => {
    const huge = new TextEncoder().encode(JSON.stringify({error_code: 'late', padding: 'x'.repeat(70000)}));
    let pulled = 0;
    const endless = () => new Response(new ReadableStream({pull(controller) { pulled++; controller.enqueue(huge); }}),
        {headers: {'Content-Type': 'application/json'}});
    await withBrowser(endless, async download => {
        assert.deepEqual(await download().result, {status: 'failed', code: 'app-error', appCode: null, httpStatus: 200, bytes: 0, cleanedUp: true});
        assert.ok(pulled <= 3);
    });
    await withBrowser(() => new Response('{not json', {headers: {'Content-Type': 'application/json'}}), async download => {
        assert.equal((await download().result).appCode, null);
    });
});

test('a JSON export needs an attachment disposition to count as a file', async () => {
    const text = new TextEncoder().encode('{"error_code":"denied","rows":[]}');
    const json = disposition => new Response(body([text]), {headers: {'Content-Type': 'application/json',
        'Content-Length': String(text.byteLength), ...(disposition ? {'Content-Disposition': disposition} : {})}});
    await withBrowser(() => json('attachment; filename="rows.json"'), async (download, seen) => {
        const result = await download({filename: 'rows.json', contentType: 'application/json'}).result;
        assert.equal(result.status, 'completed');
        assert.equal(seen.saved().toString(), '{"error_code":"denied","rows":[]}');
    });
    for (const disposition of [null, 'inline', 'attachmentx']) {
        await withBrowser(() => json(disposition), async (download, seen) => {
            const result = await download({filename: 'rows.json', contentType: 'application/json'}).result;
            assert.equal(result.code, 'app-error');
            assert.equal(result.appCode, 'denied');
            assert.equal(seen.writes.length, 0);
        });
    }
});

test('responses with doubtful headers are refused before the file is opened', async () => {
    const cases = [{'Content-Type': 'text/html'}, {'Content-Type': 'text/csv'}, {'Content-Encoding': 'gzip'},
        {'Content-Length': '-1'}, {'Content-Length': '1e3'}, {'Content-Length': '256, 256'},
        {'Content-Length': '99999999999999999999'}, {'Content-Length': ''}];
    for (const headers of cases) {
        await withBrowser(() => {
            const response = binaryResponse([BINARY], headers);
            if (headers['Content-Length'] === '') response.headers.delete('Content-Length');
            return response;
        }, async (download, seen) => {
            assert.deepEqual(await download().result, {status: 'failed', code: 'invalid-response', appCode: null,
                httpStatus: 200, bytes: 0, cleanedUp: true}, JSON.stringify(headers));
            assert.equal(seen.writes.length + seen.closed + seen.aborted, 0);
            assert.ok(seen.requests[0].init.signal.aborted);
        });
    }
    await withBrowser(() => binaryResponse([BINARY], {'Content-Encoding': 'identity', 'Content-Type': 'Application/Octet-Stream; x=1'}),
        async download => assert.equal((await download().result).status, 'completed'));
});

test('a body one byte short or one byte over is never committed', async () => {
    for (const [declared, bytes] of [['257', 256], ['255', 256]]) {
        await withBrowser(() => binaryResponse([BINARY.subarray(0, 200), BINARY.subarray(200)], {'Content-Length': declared}),
            async (download, seen) => {
                const result = await download().result;
                assert.deepEqual(result, {status: 'failed', code: 'size-mismatch', appCode: null, httpStatus: 200, bytes, cleanedUp: true});
                assert.equal(seen.closed, 0);
                assert.equal(seen.aborted, 1);
            });
    }
});

test('a stream that breaks or stalls is interrupted, and the partial file discarded', async () => {
    await withBrowser(() => binaryResponse([BINARY.subarray(0, 10)], {'Content-Length': '256'}, {fail: true}), async (download, seen) => {
        assert.deepEqual(await download().result, {status: 'failed', code: 'interrupted', appCode: null, httpStatus: 200, bytes: 10, cleanedUp: true});
        assert.equal(seen.closed, 0);
        assert.equal(seen.aborted, 1);
    });
    await withBrowser(() => binaryResponse([BINARY.subarray(0, 10)], {'Content-Length': '256'}, {hang: true}), async (download, seen) => {
        const result = await download({idleTimeoutSeconds: 0.05}).result;
        assert.equal(result.code, 'interrupted');
        assert.equal(seen.closed, 0);
        assert.ok(seen.requests[0].init.signal.aborted);
    });
    await withBrowser(() => { throw new TypeError('Failed to fetch'); }, async (download, seen) => {
        assert.deepEqual(await download().result, {status: 'failed', code: 'interrupted', appCode: null, httpStatus: null, bytes: 0, cleanedUp: true});
        assert.equal(seen.aborted, 0);
    });
});

test('cleanup failure is reported and still not a success', async () => {
    await withBrowser(() => binaryResponse([BINARY.subarray(0, 10)], {'Content-Length': '256'}, {fail: true}), async download => {
        assert.deepEqual(await download().result, {status: 'failed', code: 'interrupted', appCode: null, httpStatus: 200, bytes: 10, cleanedUp: false});
    }, {abort: 'fail'});
});

test('file errors while opening, writing or committing are save failures', async () => {
    await withBrowser(() => binaryResponse(), async (download, seen) => {
        assert.equal((await download().result).code, 'save-failed');
        assert.ok(seen.requests[0].init.signal.aborted);
    }, {picker: 'readonly'});
    await withBrowser(() => binaryResponse(), async (download, seen) => {
        assert.deepEqual(await download().result, {status: 'failed', code: 'save-failed', appCode: null, httpStatus: 200, bytes: 256, cleanedUp: true});
        assert.equal(seen.aborted, 1);
    }, {write: 'fail'});
    await withBrowser(() => binaryResponse(), async download => {
        const result = await download().result;
        assert.equal(result.status, 'failed');
        assert.equal(result.code, 'save-failed');
    }, {close: 'fail'});
});

test('a dismissed or refused dialog sends no request', async () => {
    await withBrowser(() => binaryResponse(), async (download, seen) => {
        assert.deepEqual(await download().result, {status: 'cancelled', code: null, appCode: null, httpStatus: null, bytes: 0, cleanedUp: true});
        assert.equal(seen.requests.length, 0);
    }, {picker: 'dismissed'});
    await withBrowser(() => binaryResponse(), async (download, seen) => {
        assert.equal((await download().result).code, 'save-failed');
        assert.equal(seen.requests.length, 0);
    }, {picker: 'throws'});
});

test('cancelling works while choosing, before headers and mid-body', async () => {
    await withBrowser(() => binaryResponse(), async (download, seen) => {
        const operation = download();
        assert.equal(operation.cancel(), true);
        assert.equal(operation.cancel(), false);
        seen.pick();
        assert.equal((await operation.result).status, 'cancelled');
        assert.equal(seen.requests.length, 0);
    }, {picker: 'pending'});
    await withBrowser(() => null, async (download, seen) => {
        const operation = download();
        while (!seen.requests.length) await new Promise(resolve => setTimeout(resolve, 1));
        assert.equal(operation.cancel(), true);
        assert.deepEqual(await operation.result, {status: 'cancelled', code: null, appCode: null, httpStatus: null, bytes: 0, cleanedUp: true});
        assert.ok(seen.requests[0].init.signal.aborted);
    });
    await withBrowser(() => binaryResponse([BINARY.subarray(0, 10)], {'Content-Length': '256'}, {hang: true}), async (download, seen) => {
        const operation = download();
        while (!seen.writes.length) await new Promise(resolve => setTimeout(resolve, 1));
        assert.equal(operation.cancel(), true);
        assert.deepEqual(await operation.result, {status: 'cancelled', code: null, appCode: null, httpStatus: null, bytes: 10, cleanedUp: true});
        assert.equal(seen.closed, 0);
        assert.equal(seen.aborted, 1);
    });
});

test('once the file is being committed, cancel is refused and the save completes', async () => {
    await withBrowser(() => binaryResponse(), async (download, seen) => {
        const operation = download();
        while (!seen.events.includes('close')) await new Promise(resolve => setTimeout(resolve, 1));
        assert.equal(operation.cancel(), false);
        seen.finishClose();
        assert.equal((await operation.result).status, 'completed');
        assert.equal(seen.aborted, 0);
    }, {close: 'slow'});
});

test('the host bridge parses JSON arguments and never throws', async () => {
    const source = (await readFile(new URL('../../browser_templates/host.js.txt', import.meta.url), 'utf8'))
        .replace('__PYTINCTURE_APP_TITLE__', '"t"');
    const host = await import('data:text/javascript,' + encodeURIComponent(source));
    const prior = globalThis.document;
    const calls = [];
    globalThis.document = {body: {style: {}, dataset: {}}};
    try {
        await host.setup({engine: 'pyodide', assetUrl: () => '', downloadBff: (...received) => { calls.push(received); return 'operation'; }});
        const onProgress = () => {};
        assert.equal(globalThis.pytinctureBrowserBffDownload('api/x', 'X', 'get', '{"id":1}',
            '{"filename":"a.csv","contentType":"text/csv"}', onProgress), 'operation');
        assert.deepEqual(calls[0], ['api/x', 'X', 'get', {id: 1}, {filename: 'a.csv', contentType: 'text/csv', onProgress}]);
        globalThis.pytinctureBrowserBffDownload('api/x', 'X', 'get', '{"id":1}', '{bad');
        globalThis.pytinctureBrowserBffDownload('api/x', 'X', 'get', '{bad', '{"filename":"a.csv","contentType":"text/csv"}');
        // Unparseable input reaches the caller with no filename, which it refuses as invalid-request.
        assert.deepEqual(calls[1][4], {});
        assert.deepEqual(calls[2][4], {});
        // A browser can hold an older cached runtime that has no download caller.
        await host.setup({engine: 'pyodide', assetUrl: () => ''});
        const stale = globalThis.pytinctureBrowserBffDownload('api/x', 'X', 'get', '{}', '{"filename":"a.csv","contentType":"text/csv"}');
        assert.deepEqual(await stale.result, {status: 'failed', code: 'unsupported', appCode: null, httpStatus: null, bytes: 0, cleanedUp: true});
        assert.equal(stale.cancel(), false);
    } finally {
        for (const name of ['pytinctureAssetUrl', 'pytinctureBrowserBff', 'pytinctureBrowserBffSync', 'pytinctureBrowserBffStream', 'pytinctureBrowserBffDownload']) delete globalThis[name];
        if (prior === undefined) delete globalThis.document; else globalThis.document = prior;
    }
});
