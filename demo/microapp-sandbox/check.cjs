// Drive the demo in a real browser: open the page, install a standard and then a
// system microapp while it is open, and run each probe through a normal BFF call.
//   NODE_PATH=pytincture/frontend/node_modules node demo/microapp-sandbox/check.cjs [screenshot.png]
// Uses CONTAINER_ENGINE (default docker) and DEMO_PORT (default 8765).
const { execFileSync } = require("node:child_process");
const { chromium } = require("@playwright/test");

const engine = process.env.CONTAINER_ENGINE || "docker";
const url = `http://127.0.0.1:${process.env.DEMO_PORT || 8765}/`;
const screenshot = process.argv[2];

(async () => {
    const browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    const calls = [];
    page.on("response", response => {
        if (response.url().includes("/classcall/")) {
            calls.push(`${response.request().method()} ${new URL(response.url()).pathname} -> ${response.status()}`);
        }
    });
    try {
        await page.goto(url);
        await page.getByText("Platform ready").waitFor({ timeout: 120_000 });
        let failed = false;
        let previous = null;
        for (const [profile, appId] of [["standard", "sandbox-probe"], ["system", "system-probe"]]) {
            const installed = execFileSync(engine, ["exec", "pytincture-sandbox-demo", "python", "/demo/install.py", profile]);
            console.log(`\ninstalled while the page was open: ${installed.toString().trim()}`);
            if (previous) await page.evaluate(id => window.client.unmount(id), previous);
            previous = appId;
            calls.length = 0;
            await page.locator(`#open-${appId}`).click({ timeout: 30_000 });
            await page.locator("#run-probe").click({ timeout: 60_000 });
            await page.locator("#probe-summary").waitFor({ timeout: 60_000 });
            const failure = await page.evaluate(() => window.failure || null);
            const summary = await page.locator("#probe-summary").innerText();
            const rows = await page.locator("#probe-result tbody tr").evaluateAll(trs => trs.map(tr => ({
                ok: tr.className === "ok",
                cells: [...tr.children].map(td => td.innerText),
            })));
            console.log(`browser BFF calls: ${calls.join("; ")}`);
            console.log(summary);
            for (const row of rows) {
                console.log(`${row.ok ? "as expected" : "UNEXPECTED "}  ${row.cells[0].padEnd(48)} ${row.cells[2]}`);
            }
            if (screenshot) await page.screenshot({ path: screenshot.replace(/(\.png)?$/, `-${profile}.png`), fullPage: true });
            if (failure) console.log(`page error: ${failure}`);
            failed ||= Boolean(failure) || rows.length === 0 || rows.some(row => !row.ok);
        }
        const status = await page.evaluate(() => fetch("/demo/status").then(r => r.json()));
        if (status.mode === "on") {
            // An app that declares nothing, offered the system app's grant.
            let refusal = "";
            try {
                execFileSync(engine, ["exec", "pytincture-sandbox-demo", "python", "/demo/install.py", "overgrant"]);
            } catch (error) {
                refusal = error.stdout.toString().trim();
            }
            const refused = refusal.includes('"refused": 400') && refusal.includes("is granted access it doesn't declare");
            console.log(`\n${refused ? "as expected" : "UNEXPECTED "}  ${"a grant the app doesn't declare is refused".padEnd(48)} ${refusal || "installed"}`);
            failed ||= !refused;
        }
        process.exitCode = failed ? 1 : 0;
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
