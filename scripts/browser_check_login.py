"""用持久化浏览器目录检查 学习通/腾讯文档/金山文档 登录状态。"""
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PROFILE = ROOT / "data" / "browser_profiles" / "main"
TARGETS = [
    ("学习通", "https://i.mooc.chaoxing.com/space/index"),
    ("腾讯文档", "https://docs.qq.com/desktop"),
    ("金山文档", "https://www.kdocs.cn/"),
]

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(str(PROFILE), channel="msedge", headless=True, viewport={"width": 1280, "height": 800})
    for name, url in TARGETS:
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(5000)
            title = page.title()
            final = page.url
            text = page.locator("body").inner_text()[:200].replace("\n", " ")
            logged = not any(k in final for k in ["passport", "login", "account.kdocs.cn/passport"]) and "登录" not in title
            print(f"{name}: LOGGED_IN={logged} | title={title} | url={final[:120]}")
            print("   preview:", text[:120])
        except Exception as exc:
            print(f"{name}: ERR {exc}")
        finally:
            page.close()
    ctx.close()
