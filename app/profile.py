"""个人档案与资格判定：用 profile.yaml 对照事项的硬性条件给出 符合/不符合/待确认。"""
from __future__ import annotations

import copy
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .config import ROOT

DEFAULT_PROFILE: dict[str, Any] = {
    "name": "",
    "student_id": "",
    "gender": "",
    "college": "",
    "major": "",
    "class_name": "",
    "grade": "",  # 入学年份，如 "2024" 或 "2024级"
    "degree": "本科",
    "political_status": "",
    "gpa": None,
    "rank_percent": None,
    "english_level": "",
    "awards": [],
    "certificates": [],
    "volunteer_hours": None,
    "skills": [],
    "interests": ["人工智能", "数学建模", "编程", "写作", "诗词", "志愿服务"],
    "auto_submit": {"online_task": True, "qualification": True, "competition": False, "online_event": False},
    "contact": {"phone": "", "email": "", "qq": ""},
}

REQUIRED_FIELDS = [
    ("name", "姓名"), ("student_id", "学号"), ("gender", "性别"), ("college", "学院"),
    ("major", "专业"), ("grade", "入学年级"), ("political_status", "政治面貌"),
    ("gpa", "绩点"), ("rank_percent", "成绩排名百分比"), ("volunteer_hours", "志愿时长"),
]

GRADE_CHARS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}


class Profile:
    def __init__(self, data: dict[str, Any]):
        self.data = data

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Profile":
        p = Path(path) if path else ROOT / "profile.yaml"
        raw: dict[str, Any] = {}
        if p.exists():
            try:
                raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError:
                raw = {}
        merged = copy.deepcopy(DEFAULT_PROFILE)
        for k, v in raw.items():
            if isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k].update(v)
            else:
                merged[k] = v
        return cls(merged)

    @property
    def path_loaded(self) -> str:
        return "profile.yaml"

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def interests(self) -> list[str]:
        return [str(x) for x in (self.data.get("interests") or []) if x]

    def auto_enabled(self, kind: str) -> bool:
        auto = self.data.get("auto_submit") or {}
        if kind == "online_task":
            return bool(auto.get("online_task", True))
        if kind == "qualification":
            return bool(auto.get("qualification", True))
        if kind == "competition":
            return bool(auto.get("competition", False))
        if kind == "offline_event":
            return bool(auto.get("online_event", False))
        return False

    def completeness(self) -> dict:
        missing = [label for key, label in REQUIRED_FIELDS if self.data.get(key) in (None, "", [])]
        total = len(REQUIRED_FIELDS)
        return {"filled": total - len(missing), "total": total, "missing": missing}

    def enrollment_year(self) -> int | None:
        raw = str(self.data.get("grade") or "").strip()
        m = re.search(r"(20\d{2})", raw)
        if m:
            return int(m.group(1))
        return None

    def current_grade_level(self, now: datetime | None = None) -> int | None:
        year = self.enrollment_year()
        if not year:
            return None
        now = now or datetime.now()
        academic_start = now.year if now.month >= 9 else now.year - 1
        level = academic_start - year + 1
        return level if 1 <= level <= 8 else None


def _contains_any(text: str, words: list[str]) -> bool:
    return any(w in text for w in words)


def evaluate_eligibility(text: str, profile: Profile, now: datetime | None = None) -> dict:
    """对照档案判定资格。返回 verdict=eligible/ineligible/unknown 及理由。"""
    text = text or ""
    checked: list[str] = []
    reasons: list[str] = []
    missing: list[str] = []
    violations: list[str] = []
    data = profile.data

    def norm(value: Any) -> str:
        return str(value or "").strip()

    # 性别限制
    m = re.search(r"(?:仅限|限|只限|只招|面向)\s*(女生|男生)|(女生|男生)\s*(?:优先|专属)", text)
    if m:
        want = m.group(1) or m.group(2)
        have = norm(data.get("gender"))
        if not have:
            missing.append("性别")
        else:
            checked.append("性别")
            if want not in have and have not in want:
                violations.append(f"要求{want}，档案为{have}")
            else:
                reasons.append(f"性别符合（{have}）")

    # 年级限制：2024级 / 24级 / 大一..大四 / 研一..
    m = re.search(r"(20\d{2})\s*级", text)
    if m:
        want_year = int(m.group(1))
        have_year = profile.enrollment_year()
        if not have_year:
            missing.append("入学年级")
        else:
            checked.append("年级")
            if want_year == have_year:
                reasons.append(f"年级符合（{want_year}级）")
            else:
                violations.append(f"限{want_year}级，档案为{have_year}级")
    else:
        m = re.search(r"(?<!\d)(\d{2})\s*级", text)
        if m and int(m.group(1)) >= 15:
            want_year = 2000 + int(m.group(1))
            have_year = profile.enrollment_year()
            if not have_year:
                missing.append("入学年级")
            else:
                checked.append("年级")
                if want_year == have_year:
                    reasons.append(f"年级符合（{want_year}级）")
                else:
                    violations.append(f"限{want_year}级，档案为{have_year}级")
        else:
            m = re.search(r"(?:仅限|限|面向)?\s*(大一|大二|大三|大四|大五|研一|研二|研三|博士生|硕士生|本科生|专科生)", text)
            if m:
                token = m.group(1)
                if token in ("本科生", "硕士生", "博士生", "专科生"):
                    pass  # 学历在下面统一处理
                else:
                    want_level = GRADE_CHARS.get(token[-1])
                    have_level = profile.current_grade_level(now)
                    if have_level is None:
                        missing.append("入学年级")
                    elif want_level:
                        checked.append("年级")
                        if want_level == have_level:
                            reasons.append(f"年级符合（{token}）")
                        else:
                            violations.append(f"要求{token}，档案推算当前为第{have_level}学年")

    # 学历限制
    m = re.search(r"(全日制)?\s*(本科|专科|硕士|博士)(?:生|研究生|学历)?", text)
    if m and ("仅限" in text or "面向" in text or "全日制" in text or "在校" in text):
        want = m.group(2)
        have = norm(data.get("degree"))
        if not have:
            missing.append("学历")
        else:
            checked.append("学历")
            if want in have or have in want:
                reasons.append(f"学历符合（{have}）")
            else:
                violations.append(f"要求{have_want(want)}，档案为{have}")

    # 政治面貌
    if re.search(r"中共党员|正式党员", text) and "党员" in text:
        have = norm(data.get("political_status"))
        if not have:
            missing.append("政治面貌")
        else:
            checked.append("政治面貌")
            if have in ("中共党员", "预备党员"):
                reasons.append(f"政治面貌符合（{have}）")
            else:
                violations.append(f"要求中共党员，档案为{have}")
    elif re.search(r"共青团员|团员", text) and ("优先" not in text):
        have = norm(data.get("political_status"))
        if not have:
            missing.append("政治面貌")
        else:
            checked.append("政治面貌")
            if have in ("共青团员", "中共党员", "预备党员"):
                reasons.append(f"政治面貌符合（{have}）")
            else:
                violations.append(f"要求共青团员，档案为{have}")

    # 排名百分比
    m = re.search(r"(?:排名?|成绩|综合|学业)[^。；\n]{0,10}?前\s*(\d{1,2})\s*%|前\s*(\d{1,2})\s*%", text)
    if m:
        want_pct = int(m.group(1) or m.group(2))
        have_pct = data.get("rank_percent")
        if have_pct in (None, ""):
            missing.append("成绩排名百分比")
        else:
            checked.append("成绩排名")
            try:
                if float(have_pct) <= want_pct:
                    reasons.append(f"排名前{float(have_pct):g}%，满足前{want_pct}%")
                else:
                    violations.append(f"要求排名前{want_pct}%，档案为前{float(have_pct):g}%")
            except (TypeError, ValueError):
                missing.append("成绩排名百分比")

    # 绩点
    m = re.search(r"绩点\s*(?:不低于|达到|≥|>=|大于等于)?\s*(\d(?:\.\d{1,2})?)\s*(?:以上)?", text)
    if m:
        want_gpa = float(m.group(1))
        have_gpa = data.get("gpa")
        if have_gpa in (None, ""):
            missing.append("绩点")
        else:
            checked.append("绩点")
            try:
                if float(have_gpa) >= want_gpa:
                    reasons.append(f"绩点{float(have_gpa):g} ≥ {want_gpa:g}")
                else:
                    violations.append(f"要求绩点≥{want_gpa:g}，档案为{float(have_gpa):g}")
            except (TypeError, ValueError):
                missing.append("绩点")

    # 英语等级
    if re.search(r"四级|CET[-\s]?4", text, re.I):
        have = norm(data.get("english_level")).upper()
        if not have:
            missing.append("英语等级")
        else:
            checked.append("英语等级")
            if "4" in have or "六级" in have or "CET-6" in have or "CET6" in have or "雅思" in have:
                reasons.append(f"英语等级满足四级（{have}）")
            else:
                violations.append(f"要求英语四级，档案为{have}")
    elif re.search(r"六级|CET[-\s]?6", text, re.I):
        have = norm(data.get("english_level")).upper()
        if not have:
            missing.append("英语等级")
        else:
            checked.append("英语等级")
            if "6" in have or "雅思" in have or "托福" in have:
                reasons.append(f"英语等级满足六级（{have}）")
            else:
                violations.append(f"要求英语六级，档案为{have}")

    # 志愿时长
    m = re.search(r"志愿(?:服务)?时长[^。；\n]{0,8}?(\d{1,4})\s*小时|不少于\s*(\d{1,4})\s*小时", text)
    if m:
        want_h = float(m.group(1) or m.group(2))
        have_h = data.get("volunteer_hours")
        if have_h in (None, ""):
            missing.append("志愿时长")
        else:
            checked.append("志愿时长")
            try:
                if float(have_h) >= want_h:
                    reasons.append(f"志愿时长{float(have_h):g}小时 ≥ {want_h:g}小时")
                else:
                    violations.append(f"要求志愿时长≥{want_h:g}小时，档案为{float(have_h):g}小时")
            except (TypeError, ValueError):
                missing.append("志愿时长")

    # 获奖/荣誉类要求
    if re.search(r"(曾|获得过?|荣获|具备).{0,12}(获奖|荣誉|奖学金|奖项)|获奖\s*(?:经历|情况|者)", text):
        awards = data.get("awards") or []
        if not awards:
            missing.append("获奖经历")
        else:
            checked.append("获奖经历")
            reasons.append(f"档案有{len(awards)}项获奖/荣誉")

    if violations:
        return {"verdict": "ineligible", "reasons": violations + reasons, "missing": missing, "checked": checked}
    if missing:
        return {"verdict": "unknown", "reasons": ["档案缺少：" + "、".join(missing)], "missing": missing, "checked": checked}
    if not checked:
        return {"verdict": "unknown", "reasons": ["未识别到可核对的硬性条件，需人工确认"], "missing": [], "checked": []}
    return {"verdict": "eligible", "reasons": reasons, "missing": [], "checked": checked}


def have_want(want: str) -> str:
    return {"本科": "本科", "专科": "专科", "硕士": "硕士", "博士": "博士"}.get(want, want)
