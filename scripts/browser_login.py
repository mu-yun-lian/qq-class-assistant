"""打开带持久化登录态的浏览器窗口，供用户扫码登录常用表单/学习平台。
登录态保存在 data/browser_profiles/main，供后续 Playwright 自动填表适配器复用。
"""
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
profile = ROOT / "data" / "browser_profiles" / "main"
status_file = ROOT / "data" / "browser_login_status.txt"
done_file = ROOT / "data" / "browser_login_done"
qr_shot = ROOT / "data" / "browser_login_qr.png"

TARGETS = [
    ("问卷星", "https://www.wjx.cn/login.aspx"),
    ("学习通", "https://passport2.chaoxing.com/login?fid=&tabNum=1"),
    ("腾讯文档", "https://docs.qq.com/desktop"),
]

profile.mkdir(parents=True, exist_ok=True)
if done_file.exists():
    done_file.unlink()

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        str(profile), channel="msedge", headless=False,
        viewport={"width": 1280, "height": 820}, args=["--start-maximized"],
    )
    pages = []
    for name, url in TARGETS:
        pg = ctx.pages[0] if (not pages and ctx.pages) else ctx.new_page()
        try:
            pg.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:
            status_file.write_text(f"OPEN_FAIL {name}: {exc}", encoding="utf-8")
        pages.append(pg)
    try:
        pages[0].bring_to_front()
    except Exception:
        pass
    start = time.time()
    while time.time() - start < 900:
        if done_file.exists():
            break
        lines = []
        for (name, _), pg in zip(TARGETS, pages):
            try:
                lines.append(f"{name}: title={pg.title()} url={pg.url}")
            except Exception as exc:
                lines.append(f"{name}: ERR {exc}")
        try:
            lines.append(f"cookies={len(ctx.cookies())}")
        except Exception:
            pass
        status_file.write_text("\n".join(lines), encoding="utf-8")
        try:
            pages[0].screenshot(path=str(qr_shot))
        except Exception:
            pass
        time.sleep(5)
    try:
        ctx.close()
    except Exception:
        pass
