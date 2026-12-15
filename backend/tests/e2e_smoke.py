"""Browser smoke test: draw a parade route, calculate, approve, and watch a mock Muster fill it.

Runs Detail and tools/mock_muster.py on local ports with the synthetic town, then drives
Chrome with Playwright. Map tiles and address search are stubbed, so no internet is needed.

    pip install playwright && python -m playwright install chromium
    python backend/tests/e2e_smoke.py            # screenshots go to ./e2e-shots
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "backend" / "tests" / "fixtures" / "town.json"
SHOTS = Path(os.environ.get("E2E_SHOTS", ROOT / "e2e-shots"))
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c63f8ffff3f0005fe02fea7d6a0d30000000049454e44ae426082")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_up(url: str, seconds: float = 20) -> None:
    import httpx
    end = time.time() + seconds
    while time.time() < end:
        try:
            if httpx.get(url, timeout=1).status_code < 500:
                return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise RuntimeError(f"{url} did not start")


def launch_browser(pw):
    """Playwright's own browsers if they have been downloaded (the small headless shell, or full Chromium,
    which works on its own when the headless shell's download failed), else Chrome or Edge already on
    the computer."""
    exe = os.environ.get("CHROME_PATH") or ("/usr/bin/google-chrome" if Path("/usr/bin/google-chrome").exists() else None)
    if exe:
        return pw.chromium.launch(executable_path=exe)
    tried = []
    for how in ({}, {"channel": "chromium"}, {"channel": "chrome"}, {"channel": "msedge"}):
        try:
            return pw.chromium.launch(**how)
        except Exception as exc:          # not installed: try the next one
            tried.append(f"{how.get('channel', 'playwright chromium')}: {str(exc).splitlines()[0][:120]}")
    raise SystemExit("No browser to test with. Run:  python -m playwright install chromium\n  " + "\n  ".join(tried))


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    port, mport = free_port(), free_port()
    db = Path(tempfile.mkdtemp()) / "e2e.db"
    env = {**os.environ, "DETAIL_DB_PATH": str(db), "DETAIL_OSM_FIXTURE": str(FIXTURE),
           "DETAIL_MUSTER_API_KEY": "e2e-key", "DETAIL_MUSTER_WEBHOOK_URL": f"http://127.0.0.1:{mport}/webhook",
           "DETAIL_MUSTER_WEBHOOK_SECRET": "e2e-secret", "DETAIL_URL": f"http://127.0.0.1:{port}",
           "MOCK_MUSTER_PORT": str(mport), "DETAIL_SOLVER_SECONDS": "3"}
    detail = subprocess.Popen([sys.executable, "-m", "uvicorn", "detail.main:app", "--port", str(port)],
                              cwd=ROOT / "backend", env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    mock = subprocess.Popen([sys.executable, str(ROOT / "tools" / "mock_muster.py")], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    errors: list[str] = []
    try:
        wait_up(f"http://127.0.0.1:{port}/api/health")
        wait_up(f"http://127.0.0.1:{mport}/")
        with sync_playwright() as pw:
            browser = launch_browser(pw)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("console", lambda m: m.type == "error" and errors.append(m.text))
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/*tile.openstreetmap.org/**", lambda r: r.fulfill(body=PNG, content_type="image/png"))
            page.route("**/*basemaps.cartocdn.com/**", lambda r: r.fulfill(body=PNG, content_type="image/png"))

            page.goto(f"http://127.0.0.1:{port}/")
            page.wait_for_selector("#featureList .muted")
            page.evaluate("detailMap.setView([41.4, -74.3285], 16)")
            page.wait_for_timeout(300)

            def px(lat, lng):
                p = page.evaluate(f"(() => {{ const p = detailMap.latLngToContainerPoint([{lat}, {lng}]); return [p.x, p.y]; }})()")
                box = page.locator("#map").bounding_box()
                return box["x"] + p[0], box["y"] + p[1]

            # parade route along Main Street (x metres east -> lng)
            pts = [(41.40003, -74.33359), (41.40002, -74.32880), (41.40004, -74.32353)]
            page.click('button[data-tool="route"]')
            for lat, lng in pts:
                x, y = px(lat, lng)
                page.mouse.click(x, y)
                page.wait_for_timeout(120)
            x, y = px(*pts[-1])
            page.mouse.click(x, y)  # finish on the last point
            page.wait_for_selector(".feature .kind:text('Route')")

            # a known post by the planner
            page.click('button[data-tool="post"]')
            x, y = px(41.40030, -74.33180)
            page.mouse.click(x, y)
            page.wait_for_selector(".feature .kind:text('Post')")

            page.fill('input[name="name"]', "Fourth of July Parade")
            page.fill('input[name="date"]', "2027-07-04")
            page.fill('input[name="start_time"]', "18:00")
            page.fill('input[name="end_time"]', "21:30")
            page.fill('input[name="expected_attendance"]', "3000")
            page.wait_for_function("document.querySelector('#dayInfo').textContent.includes('Independence')")
            page.wait_for_function("document.querySelector('#placesInfo').textContent.includes('places')")

            page.click("#btnCalc")
            page.wait_for_selector("#result .big")
            total = int(page.inner_text("#result .big"))
            posts = page.locator("#result .posts li[data-post]").count()
            print(f"calculated: {total} on duty, {posts} posts")
            assert total >= 5 and posts >= 8
            assert "Placement decides" in page.inner_text("#result .driver")
            page.locator("#result .posts li").first.click()
            page.wait_for_selector(".leaflet-popup-content")
            page.evaluate("detailMap.setView([41.4, -74.3295], 16)")
            page.wait_for_timeout(300)
            page.screenshot(path=str(SHOTS / "1-calculated.png"))

            # the department adds a pub OpenStreetMap is missing, and marks a bar closed
            page.click("#btnAddPlace")
            page.mouse.click(*px(41.40020, -74.33100))
            page.wait_for_selector("#placeEditor form")
            page.fill("#placeEditor input[name='name']", "Murphy's Pub")
            page.select_option("#placeEditor select[name='category']", "bar")
            page.click("#placeEditor button[type='submit']")
            page.wait_for_function("document.querySelector('#placesList').textContent.includes(\"Murphy's Pub\")")
            page.locator("#placesList li", has_text="Night Owl").locator("[data-edit]").click()
            page.select_option("#placeEditor select[name='category']", "closed")
            page.click("#placeEditor button[type='submit']")
            page.wait_for_function("document.querySelector('#placesList .closed-list')?.textContent.includes('Night Owl')")
            page.click("#btnCalc")
            page.wait_for_function("!document.querySelector('#staleNote') || document.querySelector('#staleNote').hidden")
            print("after places edit:", page.inner_text("#result .big"), "on duty")
            # keep a calculated foot post as the planner's own
            page.locator("#result .posts li", has_text="Foot post").first.click()
            page.wait_for_selector(".leaflet-popup-content .keep")
            page.click(".leaflet-popup-content .keep")
            page.wait_for_function("document.querySelectorAll('#featureList .feature').length === 3")
            print("features after keep:", page.locator("#featureList .kind").all_inner_texts())
            page.click("#btnCalc")
            page.wait_for_function("document.querySelector('#staleNote').hidden")
            page.screenshot(path=str(SHOTS / "1b-places.png"))

            # the sergeant leaves a note for the officers at a post
            page.locator("#result .posts li", has_text="Busy spot").locator("[data-note]").click()
            page.fill("#result .note-editor textarea", "Two officers at the Tavern's side door from 9 pm. Radio Sgt. on ch. 3.")
            page.click("#result .note-editor [data-act='save']")
            page.wait_for_selector("#result .posts .pnote")
            assert "side door" in page.inner_text("#result .posts .pnote")
            assert page.locator(".leaflet-marker-icon .pin.noted").count() == 1
            page.fill("textarea[name='notes']", "Radio channel 3. Park behind Village Hall.")
            page.click("#btnCalc")
            page.wait_for_function("document.querySelector('#staleNote').hidden && document.querySelector('#result .pnote')")
            print("note after recalculating:", page.inner_text("#result .pnote")[:60])
            page.locator("#result .pnote").scroll_into_view_if_needed()
            page.screenshot(path=str(SHOTS / "1c-note.png"))

            page.fill("#planName", "July 4th parade 2027")
            page.click("#btnSave")
            try:
                page.wait_for_function("document.querySelector('#toast').textContent.includes('Saved')", timeout=8000)
            except Exception:
                page.screenshot(path=str(SHOTS / "fail-save.png"))
                print("toast:", page.inner_text("#toast"), "| hidden:", page.get_attribute("#toast", "hidden"))
                raise
            page.fill("#approvedBy", "Chief A. Example")
            page.click("#btnApprove")
            page.wait_for_function("document.querySelector('#statusChip').textContent.includes('Approved')")
            page.wait_for_timeout(3500)  # mock Muster fills after ~2 s
            page.reload()
            page.wait_for_selector("#approveBody .fill", timeout=10000)
            fill_text = page.inner_text("#approveBody .fill")
            print("muster:", fill_text.splitlines()[0])
            assert "slots filled" in fill_text
            page.locator("#approveBlock").scroll_into_view_if_needed()
            page.screenshot(path=str(SHOTS / "2-approved.png"))

            page.click("#btnPayload")
            page.wait_for_selector("#dlgPayload[open]")
            payload_text = page.inner_text("#payloadView")
            assert "sentorin.detail.staffing_request/v1" in payload_text
            assert '"instructions": "Two officers at the Tavern' in payload_text and '"briefing": "Radio channel 3.' in payload_text
            page.click("#dlgPayload [data-close]")

            page.click("#btnSettings")
            page.wait_for_selector("#dlgSettings[open] input[name='attendees_per_officer']")
            page.screenshot(path=str(SHOTS / "3-settings.png"))
            page.fill("#settingsForm input[name='station_name']", "Village PD")
            page.click("#btnPickStation")                      # then click the station on the map
            page.evaluate("detailMap.setView([41.4, -74.3285], 16)")
            page.wait_for_timeout(300)
            page.mouse.click(*px(41.4012, -74.3301))
            page.wait_for_selector("#dlgSettings[open]")
            assert page.input_value("#settingsForm input[name='station_lat']").startswith("41.40")
            page.click("#btnSaveSettings")
            page.wait_for_selector(".pin.station")
            page.click("#btnCalc")
            page.wait_for_function("document.querySelector('#result').textContent.includes('Village PD')")
            print("backup:", [t for t in page.locator("#result table.breakdown tr").all_inner_texts() if "Backup" in t][0].replace("\n", " ")[:120])

            page.click("#btnPlans")
            page.wait_for_selector("#plansList [data-copy]")
            page.click("#plansList [data-copy]")
            page.wait_for_function("document.querySelector('#planName').value.endsWith('(copy)')")
            assert page.inner_text("#statusChip").startswith("Draft")
            print("copied:", page.input_value("#planName"))

            # several event areas: each is planned on its own and gets its own line
            page.evaluate("detailMap.setView([41.4, -74.3285], 16)")
            page.wait_for_timeout(300)
            for corners in ([(41.4012, -74.3330), (41.4012, -74.3300), (41.4022, -74.3300), (41.4022, -74.3330)],
                            [(41.4012, -74.3260), (41.4012, -74.3230), (41.4022, -74.3230), (41.4022, -74.3260)]):
                page.click('button[data-tool="area"]')
                for lat, lng in corners + corners[:1]:
                    page.mouse.click(*px(lat, lng))
                    page.wait_for_timeout(120)
            page.wait_for_function("document.querySelectorAll('#featureList .feature').length === 5")
            page.locator("#featureList .feature", has_text="Area").nth(1).locator("input[data-prop='crowd']").fill("800")
            page.click("#btnCalc")
            page.wait_for_function("document.querySelector('#staleNote').hidden && document.querySelector('#result').textContent.includes('Event area 2')")
            lines = [t for t in page.locator("#result table.breakdown tr").all_inner_texts() if "Foot posts" in t]
            print("area lines:", [l.split("\n")[0] for l in lines])
            assert any("Event area 2" in l for l in lines) and any("Event area\t" in l or l.startswith("Foot posts: Event area\n") for l in lines)
            page.screenshot(path=str(SHOTS / "7-two-areas.png"))

            mobile = browser.new_page(viewport={"width": 390, "height": 844})
            mobile.route("**/*tile.openstreetmap.org/**", lambda r: r.fulfill(body=PNG, content_type="image/png"))
            mobile.on("pageerror", lambda e: errors.append(str(e)))
            mobile.goto(page.url.split("#")[0] + "#plan-" + page.url.split("#plan-")[1].split("&")[0] if "#plan-" in page.url else page.url)
            mobile.wait_for_selector("#featureList .feature")
            width = mobile.evaluate("document.documentElement.scrollWidth")
            assert width <= 390, f"page wider than phone: {width}"
            mobile.screenshot(path=str(SHOTS / "4-phone.png"), full_page=False)
            browser.close()
    finally:
        detail.terminate()
        mock.terminate()
        out = mock.communicate(timeout=5)[0] if mock.stdout else ""
        print("--- mock Muster said ---")
        print("\n".join(line for line in out.splitlines() if "open shift" in line or "rev" in line or "fill" in line
                        or "note for this post" in line or "briefing" in line)[:2500])
    real = [e for e in errors if "favicon" not in e]
    if real:
        print("browser errors:", *real, sep="\n  ")
        return 1
    print(f"OK — screenshots in {SHOTS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
