"""Run from backend with python -m tests.run_outpatient_browser. Loopback only."""
import asyncio
import os

from playwright.async_api import async_playwright, expect

from outpatient.__main__ import run


async def verify(rollout=False):
    codes = {}
    stop = asyncio.Event()
    server = asyncio.create_task(run(lambda alias, code: codes.update({alias:code}), stop, rollout=rollout))
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, channel=os.getenv("TEST_BROWSER_CHANNEL") or None)
            context = None
            try:
                context = await browser.new_context(ignore_https_errors=True, viewport={"width":1280,"height":800})
                blocked, errors = [], []
                origin = "https://127.0.0.1:8443"

                async def local_only(route):
                    if route.request.url.startswith(origin+"/"):
                        await route.continue_()
                    else:
                        blocked.append(route.request.url)
                        await route.abort()

                await context.route("**/*", local_only)
                context.on("page", lambda pg: pg.on("pageerror", lambda err: errors.append(str(err))))
                page = await context.new_page()
                for _ in range(100):
                    if server.done():
                        await server
                    try:
                        await page.goto(origin, timeout=3000)
                        break
                    except Exception:
                        await asyncio.sleep(.1)

                def click(label):
                    return page.get_by_role("button", name=label, exact=True).click()

                async def sign_in(alias):
                    await page.locator("#start select").select_option(alias)
                    await click("Request training code")
                    await page.locator("#verify input").wait_for()
                    await page.locator("#verify input").fill(codes.pop(alias))
                    await click("Sign in")
                    await expect(page.locator("#who")).to_contain_text(alias)
                    assert await page.evaluate("!localStorage.length && !sessionStorage.length && !document.cookie")

                await sign_in("desk")
                await page.locator("[name=patient]").select_option("P100")
                await page.locator("[name=consent]").check()
                await click("Create request")
                await expect(page.locator("article")).to_contain_text("Owner · schedule")
                await click("Waitlist")
                await expect(page.locator(".state")).to_have_text("waitlist")
                other = await context.new_page()
                await other.goto(origin)
                await expect(other.locator("#cases")).to_contain_text("P100")
                await click("Sign out")
                await expect(other.locator("#login")).to_be_visible()
                await expect(other.locator("#cases")).to_be_empty()
                await other.close()
                await sign_in("schedule")
                await expect(page.locator("#cases")).not_to_contain_text("P100")
                if rollout:
                    await expect(page.locator("#rollout")).to_contain_text("Shadow schedule")
                    await expect(page.get_by_role("button",name="Book visit")).to_have_count(0)
                    await click("Confirm fallback coverage")
                await click("Book visit")
                await expect(page.locator(".state")).to_have_text("booked")
                await page.reload()
                await expect(page.locator(".state")).to_have_text("booked")
                await page.set_viewport_size({"width":375,"height":820})
                assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                await click("Urgent handoff")
                await expect(page.locator(".tasks")).to_contain_text("Owner · nurse")
                await click("Sign out")
                await sign_in("nurse")
                page.once("dialog", lambda dialog: dialog.accept())
                await click("Confirm live handoff")
                await expect(page.locator(".tasks")).not_to_contain_text("Owner · nurse")
                if rollout:
                    async def switch(alias):
                        await click("Sign out")
                        await sign_in(alias)

                    await switch("lead")
                    await page.locator("[name=fault]").select_option("delivery_lost")
                    await click("Simulate discrepancy")
                    await expect(page.locator("#rollout")).to_contain_text("Scheduling stopped")
                    await page.reload()
                    await expect(page.locator("#rollout")).to_contain_text("Missing delivery receipt")
                    await switch("schedule")
                    await expect(page.get_by_role("button",name="Move visit")).to_have_count(0)
                    await click("Take over previous schedule")
                    await expect(page.locator("#rollout")).to_contain_text("Previous schedule")
                    await expect(page.locator("#rollout")).not_to_contain_text("P100")
                    for text in ("Record fallback cancellation","Apply registered cancellation"):
                        page.once("dialog", lambda dialog: dialog.accept())
                        await click(text)
                    await expect(page.locator(".state")).to_have_text("cancelled")
                    await switch("audit")
                    await expect(page.locator("#desk")).not_to_contain_text("P100")
                    await click("Verify reconciliation")
                    await expect(page.locator("#rollout")).to_contain_text("Auditor confirmed")
                    await switch("lead")
                    await click("Resume shadow mode")
                    await expect(page.locator("#rollout")).to_contain_text("Cycle 2")
                    await expect(page.locator("#rollout")).to_contain_text("Shadow schedule")
                    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    print("PASS shadow, coverage, stop, takeover, reconciliation, review and return")
                assert not errors and not blocked, (errors, blocked)
                print("PASS desk, waitlist, cross-tab logout, booking, scoped view, reload, mobile and live handoff")
            finally:
                try:
                    if context:
                        await context.close()
                finally:
                    await browser.close()
    finally:
        stop.set()
        await asyncio.wait_for(server, timeout=20)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(verify(os.getenv("PHASE4_DRILL") == "1"), timeout=300))
