import {test, expect} from '@playwright/test';

test('an open platform installs a later microapp into the same real Pyodide runtime and calls its BFF', async ({page, request}) => {
    const wasm = []; const navigations = [];
    page.on('request', request => { if (request.url().endsWith('.wasm')) wasm.push(request.url()); });
    page.on('framenavigated', frame => { if (frame === page.mainFrame()) navigations.push(frame.url()); });
    await page.goto('/');
    await expect(page.locator('#status')).toHaveText('Platform ready');
    expect(await page.evaluate(() => client.available.size)).toBe(0);
    const initialWasm = wasm.length;
    expect(initialWasm).toBeGreaterThan(0);
    expect((await request.post('/test-only-install')).ok()).toBeTruthy();
    await expect(page.getByRole('button', {name: 'Open orders'})).toBeVisible();
    await page.getByRole('button', {name: 'Open orders'}).click();
    await expect(page.locator('#microapp')).toHaveText('Live value: 42');
    expect(await page.evaluate(() => window.failure)).toBeUndefined();
    expect(await page.evaluate(() => runtime.runPython('platform_startup_marker'))).toBe('original bundle still running');
    expect(wasm.length).toBe(initialWasm);
    expect(navigations).toHaveLength(1);
    await page.evaluate(async () => { await client.unmount('orders'); client.stop(); });
    await expect(page.locator('#microapp')).toBeEmpty();
});

test('a sandboxed microapp streams its BFF into real Pyodide and stops the child when closed early', async ({page, request}) => {
    const state = async () => (await request.get('/test-only-stream-state')).json();
    await page.goto('/sandboxed');
    await expect(page.locator('#status')).toHaveText('Platform ready');
    // 1. Install while the page is open.
    const installed = await request.post('/test-only-install-stream');
    expect(installed.ok(), await installed.text()).toBeTruthy();
    expect((await state()).landlock_abi, 'this test needs the sandbox (Linux with Landlock)').toBeGreaterThan(0);
    await page.getByRole('button', {name: 'Open feed'}).click();
    await expect(page.locator('#microapp')).toHaveText('Feed ready');

    // 2. The first item is on screen while the BFF is still waiting for "go".
    const finished = page.evaluate(() => feedFull());
    await expect(page.locator('#microapp')).toHaveText('Stream: first');
    await expect.poll(async () => (await state()).waiting).toBe(true);
    expect((await state()).go).toBe(false);
    await expect(page.locator('#microapp')).toHaveText('Stream: first');
    // 3 and 4. Releasing the gate delivers the second item and ends the stream.
    await request.post('/test-only-stream-go');
    await finished;
    await expect(page.locator('#microapp')).toHaveText('Stream: first second (done)');
    expect((await state()).running).toEqual([]);

    // 5. Early close: after "first" the child is stopped within 2 s.
    await request.post('/test-only-stream-reset');
    await page.evaluate(() => feedEarly());
    await expect(page.locator('#microapp')).toHaveText('Closed after first');
    const children = (await state()).children;
    expect(children).toHaveLength(2);
    await expect.poll(async () => (await state()).running, {timeout: 2000}).toEqual([]);
    expect((await state()).go).toBe(false);

    // 6. An ordinary JSON call from the same release still works.
    await page.evaluate(() => feedOrdinary());
    await expect(page.locator('#microapp')).toHaveText('Value: 7');
    expect(await page.evaluate(() => window.failure)).toBeUndefined();
    await page.evaluate(async () => { await client.unmount('feed'); client.stop(); });
});
