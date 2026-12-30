"""Click every control in every combination and assert nothing breaks.

Run with the server up:
    PYTHONPATH=. python3 -m uvicorn app.main:app --port 8077 &
    python3 tests/test_ui.py
"""

import json
import sys
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8077"
PANELS = ["hours", "cleaning", "waiting", "late"]
problems: list[str] = []


def fail(msg: str) -> None:
    problems.append(msg)
    print(f"  FAIL  {msg}")


def api(crews: int) -> dict:
    with urllib.request.urlopen(f"{BASE}/api/plan?crews={crews}") as r:
        return json.load(r)


def blocks_ok(page, label: str) -> None:
    n = page.locator(".blk").count()
    if n != 22:
        fail(f"{label}: {n} blocks on the chart, expected 22")
    rows = page.locator(".row").count()
    if rows != 3:
        fail(f"{label}: {rows} booth rows, expected 3")


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 1000})
        errors: list[str] = []
        page.on("console", lambda m: errors.append(f"console: {m.text}") if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_timeout(600)

        # 1. every rule x crew x panel combination
        print("rule / crew / panel combinations")
        for crews in (1, 2):
            page.click(f"button[data-c='{crews}']")
            page.wait_for_timeout(900)
            expected = api(crews)
            for rule in ("deadline", "material"):
                page.click(f"button[data-r='{rule}']")
                page.wait_for_timeout(350)
                blocks_ok(page, f"{rule}/{crews}")

                # headline late count must match the API
                shown = page.locator(".stat[data-b='late'] .v").inner_text().strip()
                want = str(expected["strategies"][rule]["summary"]["late"])
                if shown != want:
                    fail(f"{rule}/{crews}: header says {shown} late, API says {want}")

                for panel in PANELS:
                    page.click(f".stat.click[data-b='{panel}']")
                    page.wait_for_timeout(250)
                    el = page.locator("#breakdown")
                    if el.is_hidden():
                        fail(f"{rule}/{crews}/{panel}: panel did not open")
                    elif len(el.inner_text().strip()) < 20:
                        fail(f"{rule}/{crews}/{panel}: panel opened empty")
                    page.click(f".stat.click[data-b='{panel}']")
                    page.wait_for_timeout(150)
                    if page.locator("#breakdown").is_visible():
                        fail(f"{rule}/{crews}/{panel}: panel did not close again")
                print(f"  ok    {rule}, {crews} crew(s) — 4 panels open and close")

        # 2. the line key
        print("line key")
        page.click("#keybtn")
        page.wait_for_timeout(300)
        key = page.locator("#keypanel")
        if key.is_hidden():
            fail("key panel did not open")
        else:
            text = key.inner_text()
            for code in ("B1", "B2", "B3", "P1", "P2", "P3", "I1", "I2", "Bond Cell"):
                if code not in text:
                    fail(f"key panel missing {code}")
            print("  ok    all eight lines and their names present")
        page.click("#keybtn")
        page.wait_for_timeout(200)

        # 3. click every block, detail must name that order
        print("clicking all 22 blocks")
        count = page.locator(".blk").count()
        for i in range(count):
            blk = page.locator(".blk").nth(i)
            oid = blk.get_attribute("data-id")
            blk.click()
            page.wait_for_timeout(90)
            detail = page.locator("#detail").inner_text()
            if oid not in detail:
                fail(f"block {oid}: detail panel does not mention it")
            if "undefined" in detail or "NaN" in detail:
                fail(f"block {oid}: detail shows undefined/NaN")
        print(f"  ok    {count} blocks open a correct detail panel")

        # 4. click every row in the risk list
        print("clicking all risk rows")
        rows = page.locator(".risk").count()
        for i in range(rows):
            row = page.locator(".risk").nth(i)
            oid = row.get_attribute("data-id")
            row.click()
            page.wait_for_timeout(80)
            detail = page.locator("#detail").inner_text()
            if oid not in detail and "Not scheduled" not in detail:
                fail(f"risk row {oid}: detail panel does not mention it")
        print(f"  ok    {rows} risk rows open a correct detail panel")

        # 5. hammer the toggles
        print("rapid toggling")
        for _ in range(6):
            page.click("button[data-r='material']")
            page.click("button[data-r='deadline']")
            page.click(".stat.click[data-b='cleaning']")
            page.click(".stat.click[data-b='hours']")
        page.wait_for_timeout(700)
        blocks_ok(page, "after rapid toggling")
        print("  ok    survives rapid clicking")

        # 6. crew switch while a panel is open
        print("switching crews with a panel open")
        page.click(".stat.click[data-b='waiting']")
        page.wait_for_timeout(200)
        page.click("button[data-c='1']")
        page.wait_for_timeout(1100)
        if page.locator("#breakdown").is_visible():
            if len(page.locator("#breakdown").inner_text().strip()) < 20:
                fail("panel went empty after switching crews")
        blocks_ok(page, "after crew switch with panel open")
        print("  ok    panel survives a crew switch")

        # 6b. overtime toggle: the note must report hours consumed, not permitted
        print("overtime toggle")
        page.click("button[data-c='1']")
        page.wait_for_timeout(1100)
        page.click("button[data-o='0']")
        page.wait_for_timeout(900)
        off = page.locator("#overtime-note").inner_text()
        if "20:00" not in off:
            fail(f"overtime off should say the day ends at 20:00, said: {off!r}")
        page.click("button[data-o='1']")
        page.wait_for_timeout(1100)
        on = page.locator("#overtime-note").inner_text()
        if on == off:
            fail("overtime note did not change when overtime was switched on")
        if "h of overtime" not in on and "Not needed" not in on:
            fail(f"overtime note should name the hours it spends, said: {on!r}")
        blocks_ok(page, "overtime on")
        page.click("button[data-o='0']")
        page.wait_for_timeout(1100)
        crew = page.locator("#crew-note").inner_text()
        if "crew" not in crew.lower():
            fail(f"crew note should explain the crew count, said: {crew!r}")
        if crew == page.locator("#overtime-note").inner_text():
            fail("crew note and overtime note render the same text")
        blocks_ok(page, "overtime back off")
        print(f"  ok    note reports consumed overtime ({on[:48]}...)")

        # 7. phone
        print("phone viewport")
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(400)
        blocks_ok(page, "phone")
        if page.locator(".chartwrap").bounding_box()["y"] > page.locator("aside").bounding_box()["y"]:
            fail("phone: the risk list sits above the plan")
        else:
            print("  ok    plan appears above the risk list")

        if errors:
            for e in errors:
                fail(e)
        browser.close()

    print()
    if problems:
        print(f"{len(problems)} problem(s)")
        return 1
    print("no problems")
    return 0


if __name__ == "__main__":
    sys.exit(main())
