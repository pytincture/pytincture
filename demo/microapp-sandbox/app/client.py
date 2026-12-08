"""Browser UI for the sandbox probe; runs in the page's Pyodide."""

import asyncio
import html
import json

import js
from pyodide.ffi import create_proxy

from probe import Probe


def _render(report):
    rows = []
    passed = 0
    for item in report["checks"]:
        ok = item["outcome"] == item["expected"]
        passed += ok
        rows.append(
            f'<tr class="{"ok" if ok else "bad"}"><td>{html.escape(item["check"])}</td>'
            f'<td>{item["expected"]}</td><td>{item["outcome"]}</td>'
            f'<td><code>{html.escape(item["detail"])}</code></td></tr>')
    imported = report["import_time_secret_read"]
    context = (
        '<p id="probe-context">Permissions from the platform: <code>'
        f'{html.escape(json.dumps(report["platform_permissions"]))}</code>. Sandbox grants: <code>'
        f'{html.escape(json.dumps(report["sandbox_grants"]))}</code>.</p>')
    return (
        f'<p id="probe-summary">{report["profile"].capitalize()} microapp: {passed} of {len(report["checks"])} checks as expected. '
        f'BFF child pid {report["pid"]}, parent {report["ppid"]}, working folder '
        f'<code>{html.escape(report["cwd"])}</code>. Reading the secret file when the module '
        f'was imported: <b>{imported["outcome"]}</b> (pid {imported["pid"]}).</p>'
        f'{context}<table><thead><tr><th>Check</th><th>Expected</th><th>Result</th><th>Detail</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table>')


async def mount(context):
    document = js.document
    root = context.root
    root.innerHTML = ""
    button = document.createElement("button")
    button.id = "run-probe"
    button.textContent = "Run checks through the BFF"
    output = document.createElement("div")
    output.id = "probe-result"
    root.append(button)
    root.append(output)

    async def run():
        output.textContent = "Calling the BFF..."
        try:
            report = await Probe().run_async()
            output.innerHTML = _render(report)
        except Exception as exc:  # noqa: BLE001 - show failures on the page
            output.textContent = f"BFF call failed: {exc}"

    proxy = create_proxy(lambda event: asyncio.ensure_future(run()))
    button.addEventListener("click", proxy)
    context.addCleanup(lambda: proxy.destroy())
