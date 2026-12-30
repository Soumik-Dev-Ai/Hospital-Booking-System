"""Measure local, signed-out layouts and decoded script bytes. Block external traffic."""
import json
import os
import threading
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from tests.run_phase5_playwright_e2e import DIST_DIR, StaticPortalHandler

ROUTES = ("/", "/home", "/services", "/physicians", "/patient/", "/doctor/", "/admin/", "/privacy", "/terms")
SAMPLE = """() => ({
    main: document.querySelectorAll('main,[role="main"]').length,
    overflow: document.documentElement.scrollWidth - window.innerWidth,
    buttonsWithoutName: [...document.querySelectorAll('button')].filter(b =>
        b.offsetWidth && !b.innerText.trim() && !b.ariaLabel && !b.title && !b.getAttribute('aria-labelledby')
    ).length,
    bytes: performance.getEntriesByType('resource')
        .filter(r => r.name.split('?')[0].endsWith('.js'))
        .reduce((a,r) => a + r.decodedBodySize, 0)
})"""


def measure(browser, origin):
    def local(route):
        url = urlsplit(route.request.url)
        if route.request.url.startswith(origin + "/"):
            route.continue_()
        elif url.netloc == "localhost:8000" and url.path.startswith("/api/v1/public/"):
            clock = {"today": "2026-12-07", "timezone": "UTC"}
            route.fulfill(json=clock if url.path.endswith("/clinic") else [], headers={
                "access-control-allow-origin": origin, "access-control-allow-credentials": "true"
            })
        else:
            route.abort()

    rows = []
    for width in (320, 390, 1280):
        context = browser.new_context(viewport={"width": width, "height": 844},
                                      reduced_motion="reduce", service_workers="block")
        context.route("**/*", local)
        for path in ROUTES:
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
            response = page.goto(origin + path, wait_until="load", timeout=40000)
            page.locator('main,[role="main"]').first.wait_for(state="attached")
            page.wait_for_load_state("networkidle")
            page.evaluate("document.fonts.ready.then(() => true)")
            rows.append(dict(width=width, path=path, status=response.status,
                             **page.evaluate(SAMPLE), errors=len(errors)))
            page.close()
        context.close()
    return rows


def main():
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(StaticPortalHandler, directory=str(DIST_DIR))) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, channel=os.getenv("TEST_BROWSER_CHANNEL") or None)
                rows = measure(browser, f"http://127.0.0.1:{server.server_port}")
                browser.close()
        finally:
            server.shutdown()
    Path("layout.json").write_text(json.dumps(rows, indent=2), encoding="utf8")
    for row in rows:
        assert row["status"] == 200 and row["main"] == 1 and not row["errors"], row
        assert not row["overflow"] and not row["buttonsWithoutName"], row
        assert 0 < row["bytes"] <= 700_000, row
    print(f"PASS {len(rows)} layouts, max decoded script bytes {max(r['bytes'] for r in rows)}")


if __name__ == "__main__":
    main()
