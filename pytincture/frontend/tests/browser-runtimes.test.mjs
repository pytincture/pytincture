import assert from 'node:assert/strict';
import test from 'node:test';
import {createHash} from 'node:crypto';
import {BROWSER_RUNTIMES, createBffCaller, createBffSyncCaller, createBffStreamCaller, createOnceCallable, createEventCallback, sameOriginUrl, validateRuntimeManifest} from '../browser-runtimes.js';

test('managed event callbacks remain callable until released', () => {
    let calls = 0;
    const listener = createEventCallback(value => { calls++; return value + 1; });
    assert.equal(listener(1), 2);
    assert.equal(listener(2), 3);
    listener.destroy();
    assert.equal(listener(3), undefined);
    assert.equal(calls, 2);
});

test('once callables reject repeats, cancellation, reentry and exception retries', () => {
    let calls = 0;
    const once = createOnceCallable(value => { calls++; return value + 1; });
    assert.equal(once(41), 42);
    assert.throws(() => once(41), /already/);
    const cancelled = createOnceCallable(() => { calls++; });
    cancelled.destroy();
    assert.throws(() => cancelled(), /already/);
    const failed = createOnceCallable(() => { calls++; throw new Error('callback failed'); });
    assert.throws(() => failed(), /callback failed/);
    assert.throws(() => failed(), /already/);
    const recursive = createOnceCallable(() => recursive());
    assert.throws(() => recursive(), /already/);
    assert.equal(calls, 2);
});

const manifest = {
    schema:2, runtimes:['pyodide','micropython'], host:'host.js',
    runtimeRequirements:{pyodide:'0.29.3',micropython:'1.29.0-6'},
    scripts:['suite.js'], styles:['suite.css'], sources:'sources.json',
    entrypoint:'client', resources:'resources.json', profile:'pytincture-portable-1',
    requiredBrowserApis:['fetch', 'WebAssembly', 'crypto.subtle'],
    bundleId:'a'.repeat(64), assetBase:'releases/'+ 'a'.repeat(64)+'/',
    targets:{pyodide:{sources:'sources.json'},micropython:{sources:'sources.json'}},
    integrity:Object.fromEntries(['host.js','suite.js','suite.css','sources.json','resources.json','micropython.mjs','micropython.wasm'].map(name=>[name,{sha256:'b'.repeat(64),bytes:0}])) ,
    micropython:{module:'micropython.mjs',wasm:'micropython.wasm'},
};

test('bundle verification rejects changed bytes and changed manifests before execution', async () => {
    const {verifyBundle} = await import('../browser-runtimes.js');
    const hash = value => createHash('sha256').update(value).digest('hex');
    const sorted = value => Array.isArray(value) ? value.map(sorted) : value && typeof value === 'object'
        ? Object.fromEntries(Object.keys(value).sort().map(key => [key,sorted(value[key])])) : value;
    const content = 'window.executionCount = 1;';
    const unsigned = {schema:2,integrity:{'app.js':{sha256:hash(content),bytes:content.length}}};
    const id = hash(JSON.stringify(sorted(unsigned))+'\n');
    const signed = {...unsigned,bundleId:id,assetBase:`releases/${id}/`};
    const priorFetch = globalThis.fetch;
    try {
        globalThis.fetch = async () => new Response(content);
        assert.equal((await verifyBundle(signed, path=>'https://app.test/'+path)).size, 1);
        globalThis.fetch = async () => new Response(content.replace('1','2'));
        await assert.rejects(verifyBundle(signed,path=>'https://app.test/'+path), /integrity mismatch/);
        await assert.rejects(verifyBundle({...signed,profile:'changed'},path=>path), /identifier/);
        globalThis.fetch = async () => new Response(content+'oversized');
        await assert.rejects(verifyBundle(signed,path=>'https://app.test/'+path), /byte limit/);
        globalThis.fetch = async () => new Response(content,{headers:{'content-length':'999999'}});
        await assert.rejects(verifyBundle(signed,path=>'https://app.test/'+path), /byte limit/);
    } finally {globalThis.fetch=priorFetch;}
});

test('widget asset ownership registry identifies exact successfully loaded assets', async () => {
    const {publishLoadedAssets} = await import('../browser-runtimes.js');
    publishLoadedAssets({...manifest,widgetPackages:['examplewidgets']},path=>'https://app.test/'+path);
    const registry = globalThis.pytinctureAssets;
    assert.equal(registry.isPackageReady('examplewidgets'), true);
    assert.equal(registry.isPackageReady('otherwidgets'), false);
    assert.equal(registry.isLoaded('suite.js','b'.repeat(64)),true);
    assert.equal(registry.isLoaded('suite.js','c'.repeat(64)),false);
    assert.equal(registry.getInfo().owner,'portable-bundle');
    assert.throws(()=>registry.getInfo().assets.push({}),TypeError);
    delete globalThis.pytinctureAssets;
});

test('each built-in runtime validates its required assets', () => {
    assert.deepEqual(BROWSER_RUNTIMES, ['pyodide', 'micropython']);
    for (const engine of manifest.runtimes) assert.equal(validateRuntimeManifest(manifest,engine),manifest);
    for (const profile of ['pytincture-portable-1', 'pytincture-portable-2']) {
        assert.equal(validateRuntimeManifest({...manifest, profile}, 'micropython').profile, profile);
    }
    assert.throws(()=>validateRuntimeManifest({...manifest,profile:'pytincture-portable-3'},'micropython'),/profile/);
    assert.throws(()=>validateRuntimeManifest(manifest,'other'),/Unknown/);
    assert.throws(()=>validateRuntimeManifest({...manifest,runtimes:['pyodide']},'micropython'),/does not support/);
    assert.throws(()=>validateRuntimeManifest(manifest,'transcrypt'),/Unknown/);
    assert.throws(()=>validateRuntimeManifest({...manifest,runtimes:['pyodide','transcrypt']},'pyodide'),/Invalid/);
    assert.throws(()=>validateRuntimeManifest({...manifest,sources:null},'pyodide'),/path/);
    assert.throws(()=>validateRuntimeManifest({...manifest,micropython:{...manifest.micropython,heapBytes:-1}},'micropython'),/heapBytes/);
});

test('manifest paths cannot escape or substitute external code', () => {
    for (const host of ['../secret.js','/secret.js','https://example.com/a.js','%2e%2e/a.js','a\\b.js','.hidden/a.js']) {
        assert.throws(()=>validateRuntimeManifest({...manifest,host},'pyodide'),/path/);
    }
    assert.throws(()=>validateRuntimeManifest({...manifest,entrypoint:'client; import os'},'pyodide'),/module name/);
    assert.throws(()=>sameOriginUrl('https://elsewhere.test/m.js','https://app.test/manifest.json'),/origin/);
    assert.throws(()=>sameOriginUrl('https://user:pass@app.test/m.js','https://app.test/manifest.json'),/origin/);
    assert.equal(sameOriginUrl('host.js','https://app.test/bundle/manifest.json'),'https://app.test/bundle/host.js');
});

test('BFF calls retain session credentials, named arguments and configured CSRF', async () => {
    const priorFetch = globalThis.fetch;
    const priorDocument = globalThis.document;
    try {
        globalThis.document = {cookie:'other=1; __Host-pytincture-csrf=csrf%20value'};
        let actual;
        globalThis.fetch = async(url, options) => {
            actual={url,options};
            return {ok:true,json:async()=>({ok:true})};
        };
        const call = createBffCaller({application:'books',csrfCookieName:'__Host-pytincture-csrf'});
        assert.deepEqual(await call('data/books','Library','update',{book_id:7}),{ok:true});
        assert.equal(actual.url,'/books/classcall/data/books/Library/update');
        assert.equal(actual.options.credentials,'same-origin');
        assert.equal(actual.options.headers['X-CSRF-Token'],'csrf value');
        assert.deepEqual(JSON.parse(actual.options.body),{book_id:7});
        await assert.rejects(call('../private','Library','read'),/Invalid BFF target/);
        globalThis.fetch = async()=>({ok:false,status:401});
        await assert.rejects(call('books','Library','read'),/401/);
    } finally {
        globalThis.fetch=priorFetch;
        if(priorDocument === undefined) delete globalThis.document;
        else globalThis.document=priorDocument;
    }
});

test('GET-only BFF requests omit the body and reject unexpected verbs', async () => {
    const priorFetch = globalThis.fetch;
    const priorDocument = globalThis.document;
    try {
        globalThis.document = {cookie:''};
        let options;
        globalThis.fetch = async (url, received) => {
            options = received;
            return {ok:true, json:async()=>({ready:true})};
        };
        const call = createBffCaller({application:'warehouse'});
        assert.deepEqual(await call('api/catalog', 'Catalog', 'ping', {}, {method:'GET'}), {ready:true});
        assert.equal(options.method, 'GET');
        assert.equal('body' in options, false);
        assert.ok(options.signal);
        await assert.rejects(call('api/catalog', 'Catalog', 'ping', {}, {method:'TRACE'}), /Unsupported/);
    } finally {
        globalThis.fetch = priorFetch;
        if (priorDocument === undefined) delete globalThis.document;
        else globalThis.document = priorDocument;
    }
});

test('streaming BFF decodes split UTF-8 JSON lines and releases readers', async () => {
    const {createBffStreamCaller} = await import('../browser-runtimes.js');
    const priorFetch = globalThis.fetch, priorDocument = globalThis.document;
    try {
        globalThis.document = {cookie:'pytincture-dev-csrf=stream-token'};
        const bytes = new TextEncoder().encode('{"text":"café"}\n\n{"last":true}');
        let signal;
        globalThis.fetch = async (url, init) => {
            assert.equal(init.headers['X-CSRF-Token'], 'stream-token');
            assert.equal(init.credentials, 'same-origin');
            signal = init.signal;
            return new Response(new ReadableStream({start(controller) {
                for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
                controller.close();
            }}));
        };
        const stream = await createBffStreamCaller({application:'chat'})('api/data','Data','events');
        assert.deepEqual(JSON.parse(await stream.next()), {done:false,value:{text:'café'}});
        assert.deepEqual(JSON.parse(await stream.next()), {done:false,value:{last:true}});
        assert.deepEqual(JSON.parse(await stream.next()), {done:true});
        assert.ok(signal.aborted);
        await stream.close();
    } finally { globalThis.fetch=priorFetch; globalThis.document=priorDocument; }
});

test('raw streams preserve content, cancellation and malformed JSON close the body', async () => {
    const {createBffStreamCaller} = await import('../browser-runtimes.js');
    const priorFetch = globalThis.fetch, priorDocument = globalThis.document;
    try {
        globalThis.document = {cookie:''};
        let cancelled = false, signal;
        globalThis.fetch = async (_, init) => {
            signal = init.signal;
            return new Response(new ReadableStream({start(controller) {
                controller.enqueue(new TextEncoder().encode('not JSON\n'));
            }, cancel() {cancelled=true;}}));
        };
        const caller = createBffStreamCaller({application:'chat'});
        const stream = await caller('data','Data','events',{}, {raw:true});
        assert.deepEqual(JSON.parse(await stream.next()), {done:false,value:'not JSON\n'});
        await stream.close();
        assert.ok(cancelled && signal.aborted);
        cancelled = false;
        const invalid = await caller('data','Data','events');
        await assert.rejects(invalid.next(), SyntaxError);
        assert.ok(cancelled && signal.aborted);
        globalThis.fetch=async()=>new Response('denied',{status:403});
        await assert.rejects(caller('data','Data','events'), /403/);
    } finally { globalThis.fetch=priorFetch; globalThis.document=priorDocument; }
});

test('synchronous compatibility requests enforce the same target, session and CSRF', async () => {
    const {createBffSyncCaller} = await import('../browser-runtimes.js');
    const priorXhr=globalThis.XMLHttpRequest, priorDocument=globalThis.document;
    try {
        globalThis.document={cookie:'pytincture-dev-csrf=token'};
        let request;
        globalThis.XMLHttpRequest=class {
            constructor() {request=this;this.headers={};this.status=200;this.responseText='{"ok":true}';}
            open(method,url,async) {Object.assign(this,{method,url,async});}
            setRequestHeader(name,value) {this.headers[name]=value;}
            send(body) {this.body=body;}
        };
        const call=createBffSyncCaller({application:'chat'});
        assert.deepEqual(call('data','Data','lookup',{id:7}),{ok:true});
        assert.equal(request.url,'/chat/classcall/data/Data/lookup');
        assert.equal(request.async,false);
        assert.equal(request.headers['X-CSRF-Token'],'token');
        assert.equal(request.body,'{"id":7}');
        assert.throws(()=>call('../data','Data','lookup'),/Invalid BFF target/);
    } finally {globalThis.XMLHttpRequest=priorXhr;globalThis.document=priorDocument;}
});

test('resources reuse verified asset bytes and preserve old base64 bundles', async () => {
    const {preparePackageResources, installResources} = await import('../browser-runtimes.js');
    const bytes = Uint8Array.from({length: 100000}, (_, index) => index % 256);
    const contents = new Map([['vendor/widget/font.bin', bytes]]);
    const resources = preparePackageResources({format:'asset-references-v1', files:{'widget/font.bin':{asset:'vendor/widget/font.bin'}}}, contents);
    assert.equal(resources.readBytes('widget/font.bin'), bytes);
    assert.equal(resources.readBase64('widget/font.bin'), Buffer.from(bytes).toString('base64'));
    const writes = [];
    installResources({FS:{mkdirTree:path => writes.push(path), writeFile:(path, value) => writes.push([path, value])}}, resources);
    assert.deepEqual(writes, ['/widget', ['/widget/font.bin', bytes]]);
    const legacy = preparePackageResources({files:{'app/data.txt':btoa('hello')}}, new Map());
    assert.equal(new TextDecoder().decode(legacy.readBytes('app/data.txt')), 'hello');
    assert.equal(legacy.readBase64('app/data.txt'), btoa('hello'));
    assert.throws(() => resources.readBytes('unknown'), /Unknown/);
    for (const [path, entry] of [
        ['widget/font.bin', {asset:'unverified'}],
        ['widget/font.bin', {asset:'vendor/widget/missing'}],
        ['widget/../secret', {asset:'vendor/widget/font.bin'}],
        ['widget/code.py', {asset:'vendor/widget/font.bin'}],
        ['widget/font.bin', {asset:'vendor/widget/font.bin', extra:true}],
    ]) assert.throws(() => preparePackageResources({format:'asset-references-v1', files:{[path]:entry}}, contents), /resource|path/);
    assert.throws(() => preparePackageResources({format:'future',files:{}}, contents), /resource/);
});

test('run_js keeps browser values and catches JS and CSP evaluation failures', async () => {
    const {evaluatePythonJavascript} = await import('../browser-runtimes.js');
    assert.deepEqual(evaluatePythonJavascript('6 * 7'), {ok:true, value:42});
    assert.deepEqual(evaluatePythonJavascript('({answer:42})').value, {answer:42});
    assert.equal(evaluatePythonJavascript('undefined').value, undefined);
    assert.equal(evaluatePythonJavascript('throw new Error("probe")').error, 'Error: probe');
    assert.equal(evaluatePythonJavascript(42).ok, false);
    const previous = globalThis.pytinctureWidgetBridge;
    try {
        globalThis.pytinctureWidgetBridge = {eval:() => {throw new EvalError('Blocked by CSP');}};
        assert.deepEqual(evaluatePythonJavascript('code', true), {ok:false, error:'EvalError: Blocked by CSP'});
    } finally { globalThis.pytinctureWidgetBridge = previous; }
});


test('all portable BFF clients expose bounded limit headers without reading error bodies', async () => {
    const original = {fetch:globalThis.fetch, document:globalThis.document, xhr:globalThis.XMLHttpRequest};
    const headers = new Headers({
        'X-Pytincture-Limit':'BFF_RESULT_MAX_BYTES',
        'X-Pytincture-Limit-Value':'52428800',
        'X-Pytincture-Limit-Observed':'52428801',
    });
    const neverRead = () => { throw new Error('error body must not be read'); };
    globalThis.document = {cookie:''};
    globalThis.fetch = async () => ({ok:false, status:413, headers, text:neverRead, json:neverRead});
    globalThis.XMLHttpRequest = class {
        constructor() { this.status = 413; }
        open() {}
        setRequestHeader() {}
        send() {}
        getResponseHeader(name) { return headers.get(name); }
        get responseText() { return neverRead(); }
    };
    try {
        const config = {application:'demo'};
        const expected = error => error.limit_setting === 'BFF_RESULT_MAX_BYTES'
            && /BFF_RESULT_MAX_BYTES=52428800; observed at least 52428801/.test(error.message);
        await assert.rejects(createBffCaller(config)('api','Service','rows'), expected);
        assert.throws(() => createBffSyncCaller(config)('api','Service','rows'), expected);
        await assert.rejects(createBffStreamCaller(config)('api','Service','rows'), expected);
        headers.set('X-Pytincture-Limit-Value', 'private-secret');
        await assert.rejects(createBffCaller(config)('api','Service','rows'), error =>
            error.limit_setting === null && !error.message.includes('private-secret'));
    } finally {
        globalThis.fetch = original.fetch;
        globalThis.document = original.document;
        globalThis.XMLHttpRequest = original.xhr;
    }
});

test('an expired session sends every portable BFF client to the application login', async () => {
    const original = {fetch:globalThis.fetch, document:globalThis.document, xhr:globalThis.XMLHttpRequest, location:globalThis.location};
    let status = 401;
    const headers = new Headers();
    const neverRead = () => { throw new Error('error body must not be read'); };
    globalThis.document = {cookie:''};
    globalThis.fetch = async () => ({ok:false, status, headers, text:neverRead, json:neverRead});
    globalThis.XMLHttpRequest = class {
        get status() { return status; }
        open() {}
        setRequestHeader() {}
        send() {}
        getResponseHeader(name) { return headers.get(name); }
        get responseText() { return neverRead(); }
    };
    const config = {application:'demo'};
    const callers = {
        async: () => createBffCaller(config)('api','Service','rows'),
        sync: async () => createBffSyncCaller(config)('api','Service','rows'),
        stream: () => createBffStreamCaller(config)('api','Service','rows'),
    };
    try {
        for (const [name, call] of Object.entries(callers)) {
            // The page URL carries a query and a fragment; the login path must not be built from it.
            globalThis.location = {href:'https://app.example/demo/?runtime=x#/orders'};
            await assert.rejects(call(), error => error.status_code === 401 && error.sign_in_required === true
                && error.message === 'BFF Service.rows failed (401)', name);
            assert.equal(globalThis.location.href, '/demo/login', name);
        }
        for (status of [403, 413, 500]) for (const [name, call] of Object.entries(callers)) {
            globalThis.location = {href:'https://app.example/demo/'};
            await assert.rejects(call(), error => error.status_code === status && error.sign_in_required === undefined, name);
            assert.equal(globalThis.location.href, 'https://app.example/demo/', `${name} ${status}`);
        }
        // Without a page to navigate (a worker, a test), the error is still raised.
        status = 401;
        delete globalThis.location;
        await assert.rejects(callers.async(), error => error.status_code === 401);
    } finally {
        globalThis.fetch = original.fetch;
        globalThis.document = original.document;
        globalThis.XMLHttpRequest = original.xhr;
        if (original.location === undefined) delete globalThis.location; else globalThis.location = original.location;
    }
});

test('mutation verbs retain bodies and CSRF in sync, async and stream transports', async () => {
    const {createBffSyncCaller, createBffStreamCaller} = await import('../browser-runtimes.js');
    const previous = {document: globalThis.document, fetch: globalThis.fetch, XMLHttpRequest: globalThis.XMLHttpRequest};
    const requests = [];
    try {
        globalThis.document = {cookie: 'pytincture-dev-csrf=token'};
        globalThis.fetch = async (url, init) => {
            requests.push({url, ...init});
            return new Response('"hello"\n');
        };
        globalThis.XMLHttpRequest = class {
            constructor() { this.headers = {}; this.status = 200; this.responseText = '"hello"'; }
            open(method, url, async) { assert.equal(async, false); this.method = method; this.url = url; }
            setRequestHeader(name, value) { this.headers[name] = value; }
            send(body) { requests.push({url: this.url, method: this.method, headers: this.headers, body}); }
        };
        const config = {application: 'demo'};
        for (const method of ['POST', 'PUT', 'PATCH', 'DELETE']) {
            const payload = {value: 'café'};
            assert.equal(await createBffCaller(config)('api/data', 'Data', 'update', payload, {method}), 'hello');
            assert.equal(createBffSyncCaller(config)('api/data', 'Data', 'update', payload, {method}), 'hello');
            const stream = await createBffStreamCaller(config)('api/data', 'Data', 'update', payload, {method});
            assert.deepEqual(JSON.parse(await stream.next()), {done: false, value: 'hello'});
            assert.deepEqual(JSON.parse(await stream.next()), {done: true});
            for (const request of requests.splice(0)) {
                assert.equal(request.url, '/demo/classcall/api/data/Data/update');
                assert.equal(request.method, method);
                assert.equal(request.headers['X-CSRF-Token'], 'token');
                assert.deepEqual(JSON.parse(request.body), payload);
            }
        }
    } finally {
        for (const [key, value] of Object.entries(previous)) {
            if (value === undefined) delete globalThis[key];
            else globalThis[key] = value;
        }
    }
});

test('async BFF calls outwait declared and deployment timeouts above 35 seconds', async t => {
    const {bffTimeoutMs} = await import('../browser-runtimes.js');
    const page = {bffTimeouts: {callSeconds: 120, streamIdleSeconds: 30}};
    assert.equal(bffTimeoutMs({}, undefined), 35000);
    assert.equal(bffTimeoutMs(page, undefined), 125000);
    assert.equal(bffTimeoutMs(page, 60), 65000);
    assert.equal(bffTimeoutMs(page, 5), 35000);
    assert.equal(bffTimeoutMs(page, Infinity), 125000);
    assert.equal(bffTimeoutMs({}, 1e12), 2147483647);

    const priorFetch = globalThis.fetch, priorDocument = globalThis.document;
    const requested = [];
    t.mock.method(AbortSignal, 'timeout', milliseconds => { requested.push(milliseconds); return new AbortController().signal; });
    try {
        globalThis.document = {cookie: ''};
        globalThis.fetch = async () => ({ok: true, json: async () => 1});
        await createBffCaller({application: 'demo', ...page})('demo', 'Demo', 'plain');
        await createBffCaller({application: 'demo', ...page})('demo', 'Demo', 'slow', {}, {timeoutSeconds: 200});
        assert.deepEqual(requested, [125000, 205000]);
    } finally {
        globalThis.fetch = priorFetch;
        if (priorDocument === undefined) delete globalThis.document;
        else globalThis.document = priorDocument;
    }
});

test('the bundled host passes a declared timeout to the BFF caller', async () => {
    const {readFile} = await import('node:fs/promises');
    const template = await readFile(new URL('../../browser_templates/host.js.txt', import.meta.url), 'utf8');
    const source = template.replace('__PYTINCTURE_APP_TITLE__', '"Demo"');
    const {setup} = await import('data:text/javascript,' + encodeURIComponent(source));
    const priorDocument = globalThis.document;
    const options = [];
    try {
        globalThis.document = {body: {style: {}, dataset: {}}};
        await setup({engine: 'micropython', callBff: async (...args) => { options.push(args[4]); return 1; }});
        await globalThis.pytinctureBrowserBff('demo', 'Demo', 'slow', '{}', 'POST', 100);
        await globalThis.pytinctureBrowserBff('demo', 'Demo', 'plain', '{}');
        assert.deepEqual(options, [{method: 'POST', timeoutSeconds: 100}, {method: 'POST', timeoutSeconds: undefined}]);
    } finally {
        for (const name of ['pytinctureBrowserBff', 'pytinctureBrowserBffSync', 'pytinctureBrowserBffStream', 'pytinctureAssetUrl']) delete globalThis[name];
        if (priorDocument === undefined) delete globalThis.document;
        else globalThis.document = priorDocument;
    }
});

test('the loader installs up to 1024 source files and names the count beyond that', async () => {
    const {installSources} = await import('../browser-runtimes.js');
    const bundle = count => ({files: Object.fromEntries(Array.from({length: count}, (_, index) => [`pkg/m${index}.py`, 'value = 1\n']))});
    for (const count of [257, 1024]) {
        const written = [];
        installSources({FS: {mkdirTree: () => {}, writeFile: path => written.push(path)}}, bundle(count));
        assert.equal(written.length, count);
        assert.equal(written[count - 1], `/pkg/m${count - 1}.py`);
    }
    const written = [];
    assert.throws(() => installSources({FS: {mkdirTree: () => {}, writeFile: path => written.push(path)}}, bundle(1025)),
        /exceeds 1024 files: it has 1025/);
    assert.equal(written.length, 0);
    for (const invalid of [null, {}, {files: []}, {files: 'x'}]) {
        assert.throws(() => installSources({FS: {}}, invalid), /Invalid Python source bundle/);
    }
});

test('MicroPython imports a 1024-file bundle installed by the loader', async () => {
    // The real pinned runtime, with the heap a bundle gets when its manifest names none.
    const {installSources} = await import('../browser-runtimes.js');
    const {loadMicroPython} = await import('../../browser_vendor/micropython.mjs');
    const output = [];
    const runtime = await loadMicroPython({heapsize: 8 * 1024 * 1024, pystack: 2 * 1024, linebuffer: true, stdout: line => output.push(line)});
    const methods = Array.from({length: 12}, (_, index) => `    def method_${index}(self, value=None):\n        self.children.append((value, ${index}))\n        return len(self.children) + ${index}\n`).join('');
    const files = {'app/__init__.py': ''};
    for (let index = 0; index < 1023; index++) {
        files[`app/m${index}.py`] = `TITLE = "Screen ${index}"\nclass Screen:\n    def __init__(self):\n        self.children = []\n${methods}`;
    }
    assert.equal(Object.keys(files).length, 1024);
    installSources(runtime, {files});
    runtime.runPython(`
import sys
sys.path.insert(0, '/')
total = 0
for index in range(1023):
    module = __import__('app.m%d' % index, None, None, ('Screen',))
    total += module.Screen().method_0(1)
print('imported', total, module.TITLE)
`);
    assert.deepEqual(output, ['imported 1023 Screen 1022']);
});
