"""Real-browser check of the side drawers and the report panel: real mouse clicks on every control, at five window sizes.

It starts its own throwaway NeoCortex (scripted model, its own database, the test-only sign-ins from tests/conftest.py),
so nothing real is touched. Needs Playwright and Google Chrome:

    pip install playwright
    python scripts/ui_clicks.py

Exits 1 when a click does not do what it should. A drawer that ignores a click is the bug this exists to catch.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.conftest import ADMIN, PW, TEST_ENV  # noqa: E402

fails: list[str] = []


def ok(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        fails.append(what)


def on_top(page, locator):
    """True when a real click at the control's centre would land on it."""
    return locator.evaluate("""e => { e.scrollIntoView({block:'center'}); const r=e.getBoundingClientRect();
      const t=document.elementFromPoint(r.left+r.width/2, r.top+r.height/2); return t===e||e.contains(t); }""")


def serve() -> tuple[subprocess.Popen, str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, **TEST_ENV, "PORT": str(port)}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(80):
        try:
            if httpx.get(base + "/api/health", timeout=1).status_code == 200:
                return p, base
        except httpx.HTTPError:
            time.sleep(0.5)
    p.kill()
    raise RuntimeError("the server did not start")


def main() -> int:
    server, BASE = serve()
    try:
        api = httpx.Client(base_url=BASE, headers={"x-nc-csrf": "1"}, timeout=60)
        assert api.post("/api/auth/login", json={"email": ADMIN, "password": PW}).status_code == 200
        rid = api.post("/api/runs", json={"hypothesis": "Checkout drop-off is driven by shipping costs that appear too late in the flow."}).json()["id"]
        while api.get(f"/api/runs/{rid}").json()["status"] not in ("done", "failed"):
            time.sleep(0.5)
        check(BASE)
    finally:
        server.terminate()
    print("\nFAILED:" if fails else "\nAll clicks worked.", fails or "")
    return 1 if fails else 0


def check(BASE: str) -> None:
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        for (W, H) in ((1440, 900), (1280, 720), (1024, 768), (800, 700), (390, 800)):
            print(f"\n=== {W}x{H}")
            ctx = b.new_context(viewport={"width": W, "height": H})
            page = ctx.new_page()
            errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            page.request.post(BASE + "/api/auth/login", data=json.dumps({"email": ADMIN, "password": PW}),
                              headers={"content-type": "application/json", "x-nc-csrf": "1"})

            # ---------- Settings drawers
            page.goto(BASE + "/admin#connectors"); page.wait_for_timeout(1200)
            page.click("tr.click >> nth=0"); page.wait_for_timeout(600)
            d = page.locator("#drawer")
            ok(d.locator("[data-tab=scope]").is_visible() and on_top(page, d.locator("[data-tab=scope]")), "connection drawer: Data scope tab clickable")
            d.locator("[data-tab=scope]").click(); page.wait_for_timeout(500)
            ok(d.locator("#sc-all").is_visible(), "scope tab opened by a real click")
            d.locator("#sc-none").click(); page.wait_for_timeout(200)
            ok(d.locator("input[data-t]:checked").count() == 0, "Select none clears ticks")
            d.locator("#sc-all").click(); page.wait_for_timeout(200)
            ok(d.locator("input[data-t]:not([data-c]):checked").count() >= 1, "Select all ticks tables")
            sch = d.locator("details.sc-schema").first
            if sch.get_attribute("open") is None:
                sch.locator("> summary .chev").click(); page.wait_for_timeout(200)
            ok(sch.get_attribute("open") is not None, "schema row expands on click")
            tbl = d.locator("details.sc-table").first
            tbl.locator("> summary .tag").click(); page.wait_for_timeout(200)
            ok(tbl.get_attribute("open") is not None, "table row expands on click")
            col = tbl.locator("input[data-c]").first
            was = col.is_checked(); col.click(); page.wait_for_timeout(200)
            ok(d.locator("details.sc-table").first.locator("input[data-c]").first.is_checked() != was, "column checkbox toggles")
            d.locator("#sc-exclude").click(); d.locator("#sc-exclude").fill(f"^zzz{W}"); page.wait_for_timeout(700)
            ok("No table matches" in d.locator("#sc-match").inner_text(), "exclusion pattern box takes typing")
            d.locator("[data-tab=settings]").click(); page.wait_for_timeout(300)
            ok(page.locator("#toast.show.bad").count() == 1, "unsaved scope: tab click explains why it stays")
            d.locator("#sc-save").click(); page.wait_for_timeout(1200)
            ok(page.locator("#drawer .d-tabs [data-tab=scope].on").count() == 1, "save scope works")
            d.locator("#sc-exclude").fill(""); d.locator("#sc-all").click(); page.wait_for_timeout(300)
            d.locator("#sc-save").click(); page.wait_for_timeout(1200)
            d.locator("[data-tab=settings]").click(); page.wait_for_timeout(500)
            ok(d.locator("#c-test, #c-save, #c-del").count() > 0, "Settings tab opens after saving")
            d.locator("[data-act=close]").click(); page.wait_for_timeout(500)
            ok(not page.locator("#app.drawer-open").count(), "close button closes the drawer")

            page.goto(BASE + "/admin#dictionary"); page.wait_for_timeout(1200)
            page.click("tr.click >> nth=1"); page.wait_for_timeout(600)
            d = page.locator("#drawer")
            sel = d.locator("#dd-status")
            ok(sel.is_visible() and on_top(page, sel), "dictionary drawer: status select reachable")
            sel.select_option("Draft"); ok(sel.input_value() == "Draft", "status select changes")
            area = d.locator("#dd-desc"); area.click(); area.fill("Edited by a test"); ok(area.input_value() == "Edited by a test", "description takes typing")
            pii = d.locator(".coltable input[type=checkbox], input[type=checkbox]").first
            was = pii.is_checked(); pii.click(); ok(pii.is_checked() != was, "PII checkbox toggles")
            ok(d.locator("#dd-save").is_enabled(), "Save enabled after an edit")
            d.locator("#dd-scope-link").click(); page.wait_for_timeout(400)
            ok(page.locator("#toast.show.bad").count() == 1 and "Save your changes" in page.locator("#toast").text_content(), "unsaved edit: Change data scope link says why it waits")
            d.locator("#dd-save").click(); page.wait_for_timeout(1200)
            page.click("tr.click >> nth=1"); page.wait_for_timeout(700)
            page.locator("#drawer #dd-scope-link").click(); page.wait_for_timeout(1000)
            ok(page.url.endswith("#connectors") and page.locator("#drawer [data-tab=scope].on").count() == 1, "saved: Change data scope link opens the scope tab")
            page.keyboard.press("Escape"); page.wait_for_timeout(300)

            page.goto(BASE + "/admin#users"); page.wait_for_timeout(1200)
            page.click("tr.click >> nth=1"); page.wait_for_timeout(600)
            d = page.locator("#drawer")
            for tab in ("Access", "Source identity", "View as user", "Profile"):
                d.locator(".d-tabs button", has_text=tab).click(); page.wait_for_timeout(500)
                ok(d.locator(f".d-tabs button.on", has_text=tab).count() == 1, f"user drawer tab {tab}")
            d.locator(".d-tabs button", has_text="Access").click(); page.wait_for_timeout(400)
            seg = d.locator("button", has_text="Deny").first; seg.click(); page.wait_for_timeout(300)
            ok(d.locator("button.on, button.sel, button.deny", has_text="Deny").count() >= 1, "access toggle responds")
            page.keyboard.press("Escape"); page.wait_for_timeout(400)
            ok(not page.locator("#app.drawer-open").count(), "Escape closes the drawer")
            page.goto(BASE + "/admin#users"); page.wait_for_timeout(800)
            page.click("tr.click >> nth=0"); page.wait_for_timeout(600)
            page.mouse.click(8, H // 2); page.wait_for_timeout(500)
            ok(not page.locator("#app.drawer-open").count(), "click outside (scrim) closes the drawer")

            # ---------- Analysis: report panel
            page.goto(BASE + "/"); page.wait_for_timeout(1500)
            items = page.locator(".nc-ritem")
            if W <= 960:
                page.locator("button[aria-label='Toggle sidebar']").click(); page.wait_for_timeout(500)
            if items.count():
                items.first.click(); page.wait_for_timeout(1200)
                if W <= 960 and page.locator(".is-side-open").count():
                    page.mouse.click(W - 20, H // 2); page.wait_for_timeout(400)
                card = page.locator(".nc-report-card .main")
                ok(card.count() == 1, "report card present")
                card.click(); page.wait_for_timeout(700)
                panel = page.locator(".nc-panel.is-open")
                ok(panel.count() == 1, "Open report opens the panel")
                for name in ("Evidence", "Audit", "Report"):
                    t = panel.locator(".tabs button", has_text=name)
                    ok(on_top(page, t), f"panel tab {name} not covered")
                    t.click(); page.wait_for_timeout(400)
                    ok(panel.locator(".tabs button.on", has_text=name).count() == 1, f"panel tab {name} switches")
                panel.locator(".tabs button", has_text="Evidence").click(); page.wait_for_timeout(300)
                row = panel.locator(".bd button").first; row.click(); page.wait_for_timeout(300)
                ok(panel.locator("pre, code, table").count() > 0, "evidence row expands")
                cite_tab = panel.locator(".tabs button", has_text="Report"); cite_tab.click(); page.wait_for_timeout(300)
                cite = panel.locator(".nc-cite").first
                if cite.count():
                    cite.click(); page.wait_for_timeout(400)
                    ok(panel.locator(".tabs button.on", has_text="Evidence").count() == 1, "citation jumps to evidence")
                panel.locator("button[aria-label=Close]").click(); page.wait_for_timeout(500)
                ok(page.locator(".nc-panel.is-open").count() == 0, "panel close button")
                card.click(); page.wait_for_timeout(500); page.keyboard.press("Escape"); page.wait_for_timeout(400)
                ok(page.locator(".nc-panel.is-open").count() == 0, "Escape closes the panel")
            ok(not errs, f"no page errors {errs[:2]}")
            ctx.close()
        b.close()


if __name__ == "__main__":
    sys.exit(main())
