"""中文通知里的日期/截止时间解析（不依赖第三方库）。

支持：
- 2026年12月31日 / 2026-12-31 / 2026.12.31 / 2026/12/31
- 12月31日 / 12月31号（无年份按当前年，已过去超过 60 天则顺延到明年）
- 今天/明天/后天/大后天/今晚/明晚
- 本周五/下周三/周五/星期三
- 本月底/下月底
- 可选时间：17:00、下午5点、晚上7:30、17时30分
- 无具体时间默认 23:59（截止日按当天结束算）
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_TZ = "Asia/Shanghai"

ABS_RE = re.compile(r"(?P<y>20\d{2})\s*[年\-/.]\s*(?P<m>\d{1,2})\s*[月\-/.]\s*(?P<d>\d{1,2})\s*[日号]?")
MD_RE = re.compile(r"(?<!\d)(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*[日号]")
REL_RE = re.compile(r"(?P<w>大后天|今天|今日|明天|明日|后天|今晚|明晚)")
WEEK_RE = re.compile(r"(?P<prefix>下下|下个|下|本|这)?\s*(?:周|星期|礼拜)(?P<wd>[一二三四五六日天])")
MONTHEND_RE = re.compile(r"(?P<prefix>本月|这个月|下个月|下月)?\s*月(?:底|末)")
TIME_SUFFIX_RE = re.compile(
    r"^\s*(?P<ampm>上午|下午|晚上|中午|傍晚|凌晨)?\s*(?P<h>\d{1,2})\s*(?:[:：]|时|点)\s*(?P<mi>\d{1,2})?\s*分?"
)

# 截止语义关键词（出现在日期之前或附近）
DEADLINE_KW = re.compile(
    r"截止|截至|报名时间|提交时间|上交时间|上报时间|报送时间|申请时间|征集时间|投稿时间|打卡时间|"
    r"完成时间|结束时间|之前|前完成|前提交|前报名|前上交|前报送|前发送|前填写|前将|前需|前要|前发至|前上传|前打卡"
)
# 截止语义关键词（出现在日期之后）
DEADLINE_AFTER = re.compile(r"^\s*(?:之?前|截止|截至|为止|前完成|前提交|前报名|前上交|前报送|前发送|前填写|前将|前上传|前打卡)")
# 明显是活动发生时间而非截止时间的前置标签
EVENT_LABEL = re.compile(r"(活动|举办|举行|比赛|面试|笔试|培训|开始|考试|演出|讲座|晚会|集合|出发|开赛|决赛|初赛|复赛|面试|宣讲|会议)\s*(?:时间|日期)?\s*[：:为]?\s*$")


@dataclass
class DateCandidate:
    pos: int
    end: int
    dt: datetime
    phrase: str
    has_time: bool
    kind: str


def _tz(tz_name: str):
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("Asia/Shanghai")


def _apply_ampm(ampm: str | None, hour: int) -> int:
    if ampm in ("下午", "晚上", "傍晚") and hour < 12:
        return hour + 12
    if ampm == "中午" and hour < 12 and hour != 12:
        return hour + 12
    if ampm == "凌晨" and hour == 12:
        return 0
    return hour


def _consume_time(text: str, end: int) -> tuple[int, int, int, bool]:
    """尝试读取日期后面的时间；返回 (新 end, hour, minute, has_time)。"""
    m = TIME_SUFFIX_RE.match(text[end:end + 20])
    if not m:
        return end, 23, 59, False
    hour = int(m.group("h"))
    minute = int(m.group("mi") or 0)
    if hour == 24 and minute == 0:
        # "12月31日24:00前" 等价于当天 23:59
        return end + m.end(), 23, 59, True
    if hour > 23 or minute > 59:
        return end, 23, 59, False
    hour = _apply_ampm(m.group("ampm"), hour)
    if hour > 23:
        return end, 23, 59, False
    return end + m.end(), hour, minute, True


def _mk(tz, y: int, mo: int, d: int, h: int, mi: int) -> datetime | None:
    try:
        return datetime(y, mo, d, h, mi, tzinfo=tz)
    except ValueError:
        return None


def find_dates(text: str, now: datetime | None = None, tz_name: str = DEFAULT_TZ) -> list[DateCandidate]:
    tz = _tz(tz_name)
    if now is None:
        now = datetime.now(tz)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    else:
        now = now.astimezone(tz)

    out: list[DateCandidate] = []
    taken: list[tuple[int, int]] = []

    def overlaps(a: int, b: int) -> bool:
        return any(not (b <= s or a >= e) for s, e in taken)

    # 1) 完整年月日
    for m in ABS_RE.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        new_end, h, mi, has_time = _consume_time(text, m.end())
        dt = _mk(tz, int(m.group("y")), int(m.group("m")), int(m.group("d")), h, mi)
        if dt is None:
            continue
        taken.append((m.start(), new_end))
        out.append(DateCandidate(m.start(), new_end, dt, text[m.start():new_end].strip(), has_time, "abs"))

    # 2) 无年份月日
    for m in MD_RE.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        mo, d = int(m.group("m")), int(m.group("d"))
        new_end, h, mi, has_time = _consume_time(text, m.end())
        dt = _mk(tz, now.year, mo, d, h, mi)
        if dt is None:
            dt = _mk(tz, now.year + 1, mo, d, h, mi)
            if dt is None:
                continue
        elif dt < now - timedelta(days=60):
            nxt = _mk(tz, now.year + 1, mo, d, h, mi)
            if nxt is not None:
                dt = nxt
        taken.append((m.start(), new_end))
        out.append(DateCandidate(m.start(), new_end, dt, text[m.start():new_end].strip(), has_time, "md"))

    # 3) 相对日
    for m in REL_RE.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        word = m.group("w")
        delta = {"今天": 0, "今日": 0, "今晚": 0, "明天": 1, "明日": 1, "明晚": 1, "后天": 2, "大后天": 3}[word]
        new_end, h, mi, has_time = _consume_time(text, m.end())
        base = (now + timedelta(days=delta)).date()
        if not has_time and word in ("今晚", "明晚"):
            h, mi = 23, 59
        dt = _mk(tz, base.year, base.month, base.day, h, mi)
        if dt is None:
            continue
        taken.append((m.start(), new_end))
        out.append(DateCandidate(m.start(), new_end, dt, text[m.start():new_end].strip(), has_time, "rel"))

    # 4) 星期
    for m in WEEK_RE.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        prefix = m.group("prefix") or ""
        wd_char = m.group("wd")
        target = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}[wd_char]
        monday = (now - timedelta(days=now.weekday())).date()
        if prefix in ("下", "下个"):
            base = monday + timedelta(days=7 + target)
        elif prefix == "下下":
            base = monday + timedelta(days=14 + target)
        elif prefix in ("本", "这"):
            base = monday + timedelta(days=target)
        else:
            base = monday + timedelta(days=target)
            if base < now.date():
                base = base + timedelta(days=7)
        new_end, h, mi, has_time = _consume_time(text, m.end())
        dt = _mk(tz, base.year, base.month, base.day, h, mi)
        if dt is None:
            continue
        taken.append((m.start(), new_end))
        out.append(DateCandidate(m.start(), new_end, dt, text[m.start():new_end].strip(), has_time, "week"))

    # 5) 月底/月末
    for m in MONTHEND_RE.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        prefix = m.group("prefix") or ""
        y, mo = now.year, now.month
        if prefix in ("下个月", "下月"):
            mo += 1
            if mo > 12:
                mo, y = 1, y + 1
        last_day = calendar.monthrange(y, mo)[1]
        dt = _mk(tz, y, mo, last_day, 23, 59)
        if dt is None:
            continue
        taken.append((m.start(), m.end()))
        out.append(DateCandidate(m.start(), m.end(), dt, m.group(0).strip(), False, "monthend"))

    out.sort(key=lambda c: c.pos)
    return out


def extract_deadline(text: str, now: datetime | None = None, tz_name: str = DEFAULT_TZ) -> dict | None:
    """从通知正文中找最像「截止时间」的日期。找不到返回 None。"""
    if not text:
        return None
    tz = _tz(tz_name)
    if now is None:
        now = datetime.now(tz)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    else:
        now = now.astimezone(tz)

    cands = find_dates(text, now, tz_name)
    if not cands:
        return None

    scored: list[tuple[int, int, DateCandidate]] = []  # (tier, order, cand) tier 0=强, 1=弱
    for c in cands:
        before = text[max(0, c.pos - 40):c.pos]
        after = text[c.end:c.end + 14]
        kw_matches = list(DEADLINE_KW.finditer(before))
        strong = False
        is_event_label = False
        if kw_matches:
            k = kw_matches[-1]
            gap = len(before) - k.end()
            if gap <= 12:
                strong = True
        if DEADLINE_AFTER.match(after):
            strong = True
        # "即日起至12月31日"
        if re.search(r"至\s*$", before[-4:]):
            strong = True
        # 活动时间标签：如果前面紧挨着"活动时间/举办时间"等且没有截止关键词压过，则视为事件时间
        if EVENT_LABEL.search(before[-16:]) and not re.search(r"截止|截至|报名时间|提交时间|报送时间|申请时间", before[-16:]):
            is_event_label = True
        if strong and not is_event_label:
            scored.append((0, c.pos, c))
        elif not is_event_label:
            scored.append((1, c.pos, c))

    strong_list = [s for s in scored if s[0] == 0]
    pool = strong_list or []
    if not pool:
        # 没有任何截止语义线索：不猜
        return None

    # 未来的优先；其中同一截止语义覆盖多个日期（如"12月1日至12月31日"）取最晚的
    future = [s for s in pool if s[2].dt >= now - timedelta(days=1)]
    chosen_pool = future or pool
    chosen = max(chosen_pool, key=lambda s: s[2].dt)

    # 如果同时有强候选更早且更贴近关键词（例："12月20日截止报名，12月31日举行活动"），
    # 上面已通过 is_event_label 排除活动日期。再排除明显过去很久的日期。
    c = chosen[2]
    return {
        "iso": c.dt.isoformat(timespec="seconds"),
        "ts": int(c.dt.timestamp()),
        "phrase": c.phrase,
        "has_time": c.has_time,
        "kind": c.kind,
        "tz": tz_name,
    }


def extract_event_time(text: str, now: datetime | None = None, tz_name: str = DEFAULT_TZ, deadline_iso: str | None = None) -> str | None:
    """取通知里第一个不等于截止时间的未来日期，作为活动/事件时间（粗粒度）。"""
    tz = _tz(tz_name)
    if now is None:
        now = datetime.now(tz)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    else:
        now = now.astimezone(tz)
    cands = find_dates(text, now, tz_name)
    deadline_ts = None
    if deadline_iso:
        try:
            deadline_ts = int(datetime.fromisoformat(deadline_iso).timestamp())
        except ValueError:
            deadline_ts = None
    for c in cands:
        if int(c.dt.timestamp()) == deadline_ts:
            continue
        if c.dt < now - timedelta(hours=2):
            continue
        before = text[max(0, c.pos - 14):c.pos]
        if EVENT_LABEL.search(before) or re.search(r"时间\s*[：:]?\s*$", before):
            return c.dt.isoformat(timespec="seconds")
    for c in cands:
        if int(c.dt.timestamp()) != deadline_ts and c.dt >= now - timedelta(hours=2):
            return c.dt.isoformat(timespec="seconds")
    return None
