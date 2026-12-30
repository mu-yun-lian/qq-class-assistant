from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "dashboard.png"

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(viewport={"width": 1280, "height": 860}, locale="zh-CN")
    page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
    page.wait_for_timeout(1200)
    page.screenshot(path=str(OUT), full_page=False)
    print("title:", page.title())
    print("stats:", page.locator(".stat .num").all_inner_texts())
    print("cards:", page.locator(".item").count())
    print("screenshot:", OUT, OUT.stat().st_size)
    browser.close()
