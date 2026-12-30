"""通用网页表单识别与档案自动试填引擎（Playwright，复用已登录的持久化浏览器目录）。

默认只填写、不提交，并保存截图供用户确认；传入 submit=True 才会点击提交按钮。
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE = ROOT / "data" / "browser_profiles" / "main"
OUT_DIR = ROOT / "data" / "formfill"

# 标签关键词 → 档案字段（顺序重要：更具体的放前面）
FIELD_RULES: list[tuple[str, list[str]]] = [
    ("student_id", ["学号", "学生编号", "student id"]),
    ("name", ["姓名", "名字", "真实姓名"]),
    ("college", ["学院", "院系", "所在单位"]),
    ("major", ["专业方向", "专业名称", "专业"]),
    ("class_name", ["班级", "行政班"]),
    ("grade", ["入学年级", "年级", "入学年份"]),
    ("gender", ["性别"]),
    ("phone", ["联系电话", "手机号码", "手机号", "手机", "电话"]),
    ("email", ["电子邮箱", "邮箱", "email", "e-mail"]),
    ("qq", ["qq号", "qq"]),
    ("political_status", ["政治面貌"]),
    ("gpa", ["绩点", "gpa"]),
    ("rank_percent", ["排名百分比", "成绩排名", "专业排名", "排名"]),
    ("english_level", ["英语等级", "英语水平", "四级", "六级", "cet"]),
    ("volunteer_hours", ["志愿时长", "志愿服务时长", "志愿小时"]),
    ("awards", ["获奖情况", "获奖经历", "荣誉", "奖项", "获奖"]),
    ("skills", ["技能", "特长"]),
    ("interests", ["兴趣", "爱好"]),
]


def _field_values(profile: dict) -> dict[str, str]:
    contact = profile.get("contact") or {}
    grade = str(profile.get("grade") or "")
    return {
        "name": str(profile.get("name") or ""),
        "student_id": str(profile.get("student_id") or ""),
        "college": str(profile.get("college") or ""),
        "major": str(profile.get("major") or ""),
        "class_name": str(profile.get("class_name") or ""),
        "grade": (grade + "级") if grade and not grade.endswith("级") else grade,
        "gender": str(profile.get("gender") or ""),
        "phone": str(contact.get("phone") or ""),
        "email": str(contact.get("email") or ""),
        "qq": str(contact.get("qq") or ""),
        "political_status": str(profile.get("political_status") or ""),
        "gpa": "" if profile.get("gpa") in (None, "") else str(profile.get("gpa")),
        "rank_percent": "" if profile.get("rank_percent") in (None, "") else (str(profile.get("rank_percent")) + "%"),
        "english_level": str(profile.get("english_level") or ""),
        "volunteer_hours": "" if profile.get("volunteer_hours") in (None, "") else str(profile.get("volunteer_hours")),
        "awards": "、".join(str(x) for x in (profile.get("awards") or [])),
        "skills": "、".join(str(x) for x in (profile.get("skills") or [])),
        "interests": "、".join(str(x) for x in (profile.get("interests") or [])),
    }


def match_field(label: str, profile: dict) -> tuple[str | None, str | None]:
    """按标签文本匹配档案字段，返回 (字段名, 值)；没匹配/值为空返回 (None, None)。"""
    norm = re.sub(r"\s+", "", (label or "").lower())
    if not norm:
        return None, None
    # 含“排名/绩点/政治面貌”等缺失项时，避免把“专业排名”误当“专业”
    values = _field_values(profile)
    for key, keywords in FIELD_RULES:
        for kw in keywords:
            if kw.lower() in norm:
                val = values.get(key, "")
                if val:
                    return key, val
                return key, None
    return None, None


SCAN_JS = r"""
() => {
  const vis = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const labelOf = el => {
    const parts = [];
    try { if (el.labels) for (const l of el.labels) parts.push(l.innerText || l.textContent || ''); } catch(e) {}
    for (const a of ['aria-label','placeholder','name','id','data-placeholder']) {
      const v = el.getAttribute && el.getAttribute(a); if (v) parts.push(v);
    }
    let cont = null;
    try { cont = el.closest('label, .question, .form-item, .field, [class*=question], [class*=form-item], [class*=field-item], tr, li'); } catch(e) {}
    if (cont) parts.push((cont.innerText || '').slice(0, 160));
    return parts.join(' ').replace(/\s+/g, ' ').trim().slice(0, 220);
  };
  const out = [];
  const els = Array.from(document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=file]), textarea, select, [contenteditable="true"], [role="textbox"]'));
  els.forEach((el, i) => {
    if (!vis(el)) return;
    const tag = el.tagName.toLowerCase();
    let type = tag === 'input' ? (el.type || 'text').toLowerCase() : tag;
    if (type === 'radio') return;
    const idx = 'ff-' + i + '-' + Math.random().toString(36).slice(2, 7);
    el.setAttribute('data-formfill-id', idx);
    out.push({ id: idx, type, label: labelOf(el), value: (el.value !== undefined ? el.value : (el.innerText || '')).slice(0, 120), placeholder: el.getAttribute('placeholder') || '' });
  });
  const radios = {};
  document.querySelectorAll('input[type=radio]').forEach(el => {
    if (!vis(el)) return;
    const name = el.name || ('__radio_' + Math.random().toString(36).slice(2, 7));
    const idx = 'ffr-' + Math.random().toString(36).slice(2, 9);
    el.setAttribute('data-formfill-id', idx);
    const lbl = (el.labels && el.labels[0] ? el.labels[0].innerText : '') || (el.parentElement ? el.parentElement.innerText : '') || '';
    const cont = el.closest('.question, [class*=question], .form-item, .field');
    const q = cont ? (cont.innerText || '').slice(0, 120).replace(/\s+/g, ' ') : name;
    (radios[name] = radios[name] || { question: q, options: [] }).options.push({ id: idx, value: el.value || '', label: lbl.replace(/\s+/g, ' ').trim().slice(0, 60) });
  });
  const selects = Array.from(document.querySelectorAll('select')).filter(vis).map(el => {
    return { id: el.getAttribute('data-formfill-id'), options: Array.from(el.options).map(o => o.textContent.trim()) };
  });
  return { fields: out, radios, selects };
}
"""


def fill_form(url: str, profile: dict, *, profile_dir: str | Path = DEFAULT_PROFILE, headless: bool = True, submit: bool = False, timeout_ms: int = 45000) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    prof = Path(profile_dir)
    prof.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    shots: list[str] = []
    result: dict[str, Any] = {"url": url, "title": "", "fields": [], "filled": 0, "skipped": [], "unresolved_required": [], "screenshot": None, "submitted": False}
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(prof), channel="msedge", headless=headless, viewport={"width": 1280, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(2500)
            result["title"] = page.title()
            data = page.evaluate(SCAN_JS)
            # 填写文本/文本域/下拉/contenteditable
            for f in data["fields"]:
                label = (f.get("label") or "") + " " + (f.get("placeholder") or "")
                key, val = match_field(label, profile)
                item = {"label": (f.get("label") or "")[:80], "type": f.get("type"), "key": key, "value": val, "status": "unmatched"}
                if key is None:
                    if "同意" in label or "承诺" in label or "我已阅读" in label:
                        item["status"] = "skipped_consent"
                    result["fields"].append(item)
                    continue
                if not val:
                    item["status"] = "profile_missing"
                    result["unresolved_required"].append({"label": item["label"], "missing": key})
                    result["fields"].append(item)
                    continue
                try:
                    loc = page.locator(f'[data-formfill-id="{f["id"]}"]').first
                    cur = f.get("value") or ""
                    if cur.strip():
                        item["status"] = "already_filled"
                    elif f["type"] == "select":
                        try:
                            loc.select_option(label=val)
                        except Exception:
                            loc.select_option(index=1)
                        item["status"] = "filled"
                        result["filled"] += 1
                    else:
                        loc.fill(val)
                        item["status"] = "filled"
                        result["filled"] += 1
                except Exception as exc:
                    item["status"] = f"error: {str(exc)[:60]}"
                result["fields"].append(item)
            # 单选组
            for name, grp in data["radios"].items():
                key, val = match_field(grp.get("question", "") + " " + name, profile)
                item = {"label": (grp.get("question") or name)[:80], "type": "radio", "key": key, "value": val, "status": "unmatched"}
                if key and val:
                    picked = None
                    for opt in grp.get("options", []):
                        if val in (opt.get("label") or "") or val in (opt.get("value") or ""):
                            picked = opt
                            break
                    if picked:
                        try:
                            page.locator(f'[data-formfill-id="{picked["id"]}"]').first.check()
                            item["status"] = "filled"
                            result["filled"] += 1
                        except Exception as exc:
                            item["status"] = f"error: {str(exc)[:60]}"
                    else:
                        item["status"] = "no_matching_option"
                elif key:
                    item["status"] = "profile_missing"
                result["fields"].append(item)
            page.wait_for_timeout(800)
            shot = OUT_DIR / f"filled_{stamp}.png"
            try:
                page.screenshot(path=str(shot), full_page=True)
                shots.append(str(shot))
            except Exception:
                pass
            if submit:
                btn = page.locator('button[type=submit], input[type=submit], button:has-text("提交"), button:has-text("确认提交")').first
                btn.click(timeout=8000)
                page.wait_for_timeout(2500)
                result["submitted"] = True
                shot2 = OUT_DIR / f"submitted_{stamp}.png"
                try:
                    page.screenshot(path=str(shot2), full_page=True)
                    shots.append(str(shot2))
                except Exception:
                    pass
        finally:
            try:
                ctx.close()
            except Exception:
                pass
    result["screenshot"] = shots[-1] if shots else None
    result["screenshots"] = shots
    return result
