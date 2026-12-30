"""规则抽取器：把一条群消息/群公告变成结构化「事项」。

产出字段对齐 items 表：kind/title/summary/organizer/deadline/deadline_text/event_time/
mode/materials/eligibility/benefits/links/priority/relevance/confidence/extractor/item_key。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .timeparse import DEFAULT_TZ, extract_deadline, extract_event_time, find_dates

KIND_LABELS = {
    "competition": "比赛竞赛",
    "qualification": "资格申请",
    "online_task": "线上任务",
    "offline_event": "线下活动",
    "admin": "教务·利益相关",
    "other": "其他信息",
}

# (正则, 权重)
KIND_PATTERNS: dict[str, list[tuple[re.Pattern, int]]] = {
    "qualification": [
        (re.compile(p), w)
        for p, w in [
            (r"最美大学生|大学生年度人物|自强之星|优秀大学生", 4),
            (r"奖学金|助学金|励志奖学金", 3),
            (r"三好学生|优秀学生干部|优秀团员|优秀团干|优秀共青团|先进个人|标兵|十佳", 3),
            (r"评优|评先|推优|评选|荣誉称号|称号", 2),
            (r"入党积极分子|发展对象|预备党员|党员发展", 3),
            (r"申报|资格认定|人员遴选|遴选", 1),
        ]
    ],
    "competition": [
        (re.compile(p), w)
        for p, w in [
            (r"比赛|竞赛|大赛|挑战赛|选拔赛|公开赛|邀请赛", 3),
            (r"数学建模|蓝桥杯|挑战杯|互联网\+|三创赛|学创杯|计算机设计|大创|创新创业|学科竞赛|电子设计|智能车|ACM|ICPC|数学竞赛|英语竞赛|外研社|NECCS|市场调查|统计建模|广告艺术", 2),
            (r"初赛|复赛|决赛|总决赛|参赛|赛题|赛程", 1),
        ]
    ],
    "online_task": [
        (re.compile(p), w)
        for p, w in [
            (r"线上学习|在线学习|网络学习|线上打卡|在线打卡|线上答题|在线答题|在线测试|云课堂|网课", 3),
            (r"诗词|古诗|诵读|朗读|征文|文稿|观后感|读后感|心得体会|学习心得|演讲稿|主题征文", 2),
            (r"打卡|学习通|雨课堂|慕课|MOOC|超星|智慧树|云班课|优学院|问卷|问卷星", 2),
            (r"线上|在线|投稿|征集作品|作品提交|电子版提交", 1),
        ]
    ],
    "offline_event": [
        (re.compile(p), w)
        for p, w in [
            (r"讲座|报告会|分享会|座谈会|沙龙|宣讲会|招聘会|展览|观影|晚会|运动会|文艺演出|演出|路演|班会|年级大会|团日活动|团组织生活|素拓|破冰|社会实践|三下乡|志愿服务|志愿活动|义工", 3),
            (r"线下|现场|到场|集合|签到|入场|观众|彩排|摆摊", 1),
        ]
    ],
    "admin": [
        (re.compile(p), w)
        for p, w in [
            (r"综测|综合素质测评|综合测评", 3),
            (r"学分|第二课堂|素拓分|创新创业学分|素质拓展学分", 3),
            (r"绩点|GPA|排名证明|成绩排名", 2),
            (r"选课|评教|体测|体能测试|缓考|补考|重修|四六级|准考证|考试安排|期末考试", 3),
            (r"缴费|学费|住宿费|医保|助学贷款|学信网|图像采集|信息核对|信息采集|学籍|注册|团员关系|转接|青年大学习|考勤|查课|请假|销假|返校|离校|放假|调课|停课|教材", 2),
            (r"材料提交|材料上交|提交材料|上交材料|报送材料|证明材料|盖章|签字确认|确认签字", 2),
            (r"核对|更正|如有出入|反馈至", 5),
            (r"期末材料|课程作业|结课|计划书|课程论文|平时成绩", 3),
        ]
    ],
}

ONLINE_CUES = re.compile(
    r"线上|在线|网络|云端|腾讯会议|钉钉会议|学习通|雨课堂|慕课|MOOC|超星|智慧树|云班课|优学院|"
    r"问卷星|问卷|小程序|扫码|链接|网址|投稿邮箱|发送至|提交至|电子版|word|Word|PDF|压缩包|"
    r"打卡|第二课堂|到梦空间|PU口袋|哔哩哔哩|微博|抖音|线上平台|公众号|邮件"
)
OFFLINE_CUES = re.compile(
    r"线下|现场|地点\s*[：:]|教室|报告厅|会议室|礼堂|体育馆|田径场|操场|运动场|集合|签到地点|"
    r"大学生活动中心|图书馆|行政楼|学院楼|实验楼|广场|摆摊|路演|入场|座位|到场"
)

EXPLICIT_ONLINE = re.compile(r"线上|在线|网络|云")
EXPLICIT_OFFLINE = re.compile(r"线下|现场|到场|实地")

BENEFIT_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"第二课堂学分|素拓学分|素质拓展学分|创新创业学分"), "学分"),
    (re.compile(r"综测|综合素质测评|综合测评"), "综测"),
    (re.compile(r"加分|操行分|德育分|素质分"), "加分"),
    (re.compile(r"绩点|GPA"), "绩点"),
    (re.compile(r"志愿时长|志愿服务时长|志愿汇|志愿北京|志愿四川|志愿时长录入"), "志愿时长"),
    (re.compile(r"荣誉证书|获奖证书|证书"), "证书"),
    (re.compile(r"实践证明|实习证明|志愿服务证明"), "实践证明"),
    (re.compile(r"奖金|奖品|奖励"), "奖励"),
    (re.compile(r"推优|优先推荐|保研|推免"), "发展机会"),
    (re.compile(r"学分"), "学分"),
]

MATERIAL_PATTERNS = [
    "报名表", "申请表", "个人简历", "简历", "成绩单", "证明材料", "获奖证书", "荣誉证书",
    "学生证", "身份证", "一寸照片", "证件照", "作品", "文稿", "征文", "论文", "演讲稿",
    "读后感", "观后感", "心得体会", "总结", "报告", "PPT", "视频", "策划书", "承诺书",
    "推荐信", "盖章", "扫描件", "电子版", "纸质版", "截图", "音频", "朗诵视频",
]

URL_RE = re.compile(r"https?://[^\s，。；、）)】\]\"'<>]+")

# 通知里的加群信息：群号通常 5~12 位数字，必须带「群」语境，避免误抓手机号/学号
GROUP_JOIN_RE = re.compile(
    r"(?:QQ群|qq群|Q群|群号|群号码|群聊号|加群|进群|入群|加入群聊?|加入QQ群|进QQ群|申请加群)[^\d\n]{0,12}(?<!\d)(\d{5,12})(?!\d)"
)
GROUP_BEFORE_RE = re.compile(r"(?<!\d)(\d{5,12})(?!\d)\s*(?:（|\()?\s*(?:QQ|qq)?群(?:聊)?号?")
QR_JOIN_RE = re.compile(r"扫码进群|扫描.{0,8}二维码.{0,8}(?:进群|入群|加群)|群二维码|扫码入群")

NOISE_RE = re.compile(r"撤回了一条消息|^\[图片\]$|^\[表情\]$|^\[动画表情\]$|^收到$|^好的?$|^谢谢|^嗯+|^哈+|^6+$|^\+?1$|^\[OK\]$", re.I)

# 社交平台分享/纯宣传：没有报名截止等行动词时忽略
SOCIAL_SHARE_RE = re.compile(r"复制打开抖音|打开抖音|抖音账号|点击浏览|复制本条消息|复制整段|复制打开快手|打开小红书")
ACTION_WORDS_RE = re.compile(r"报名|截止|提交|申请|申报|征集|请于|时间|地点|参加|参与|填写|上传")
# 结果公示类：没有反馈/更正/截止语义时只是告知
RESULT_RE = re.compile(r"获奖结果公示|结果公示|获奖名单|名单公示|结果公布|评选结果公示|获奖结果|喜报")
FEEDBACK_RE = re.compile(r"反馈|更正|核对|如有出入|异议")

# 课堂/寝室签到类：必须本人当场完成，归为教务待办而不是可自动完成的线上任务
ATTENDANCE_RE = re.compile(r"上课打卡|在寝打卡|查寝|晚点名|签到打卡|课堂签到|定位签到|寝室打卡|早操打卡|早读打卡|上课签到|签到链接|考勤打卡")

# 看起来像通知/事务消息（用于决定无规则命中时是否值得调用 LLM）
NOTICE_HINT_RE = re.compile(
    r"通知|公告|报名|截止|申请|申报|评选|评优|举办|开展|组织|活动|比赛|竞赛|大赛|讲座|提交|上交|材料|"
    r"学分|综测|绩点|评教|选课|体测|缴费|打卡|志愿|招募|奖学金|助学金|团员|党员|@全体成员|请各位|请同学们|各位同学|班长|团支部"
)

ORGANIZER_RE = [
    re.compile(r"(?:主办|承办|举办|组织)(?:单位|方|部门)?\s*[：:]\s*([^\n，。；,;]{2,30})"),
    re.compile(r"由\s*([^\n，。；,;]{2,24}?)\s*(?:主办|承办|举办|组织)"),
]

ELIGIBILITY_SENT_RE = re.compile(r"[^。\n；;]*(?:面向|对象|资格|条件|要求|仅限|限[于在]?|须|需|均可|凡|优先)[^。\n；;]*")


def _tz(tz_name: str):
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo(DEFAULT_TZ)


def clean_text(text: str) -> str:
    text = text or ""
    text = re.sub(r"\[CQ:[^\]]+\]", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u200b", "").replace("\ufeff", "")
    return text.strip()


def classify(text: str) -> tuple[str | None, float]:
    """返回 (kind, confidence)；不属于任何事项返回 (None, 0)。"""
    if not text or NOISE_RE.search(text.strip()):
        return None, 0.0
    if SOCIAL_SHARE_RE.search(text) and not ACTION_WORDS_RE.search(text):
        return None, 0.0
    if RESULT_RE.search(text) and not FEEDBACK_RE.search(text) and not re.search(r"截止|请于|之前|前完成|前反馈|前提交", text):
        return None, 0.0
    if ATTENDANCE_RE.search(text) and len(text) < 200:
        return "admin", 0.9
    scores: dict[str, int] = {}
    for kind, patterns in KIND_PATTERNS.items():
        total = 0
        for pat, weight in patterns:
            if pat.search(text):
                total += weight
        if total:
            scores[kind] = total
    if not scores:
        return None, 0.0
    order = ["qualification", "competition", "online_task", "offline_event", "admin"]
    best = max(scores.values())
    kind = next(k for k in order if scores.get(k) == best)
    total_hits = sum(scores.values())
    conf = min(0.92, 0.56 + 0.05 * len(scores) + 0.01 * min(total_hits, 12))
    return kind, round(conf, 2)


def detect_mode(text: str, kind: str) -> str:
    ex_on = bool(EXPLICIT_ONLINE.search(text))
    ex_off = bool(EXPLICIT_OFFLINE.search(text))
    if ex_on and ex_off:
        return "hybrid"
    if ex_on:
        return "online"
    if ex_off:
        return "offline"
    if kind == "online_task":
        return "online"
    if kind == "offline_event":
        return "offline"
    if ONLINE_CUES.search(text):
        return "online"
    if OFFLINE_CUES.search(text):
        return "offline"
    return "unknown"


def extract_benefits(text: str) -> list[str]:
    out: list[str] = []
    for pat, label in BENEFIT_PATTERNS:
        if pat.search(text) and label not in out:
            out.append(label)
    return out


def extract_materials(text: str) -> list[str]:
    out = [m for m in MATERIAL_PATTERNS if m in text]
    return out


def extract_links(text: str) -> list[str]:
    seen: list[str] = []
    for m in URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(".,;，。；")
        if url not in seen:
            seen.append(url)
    return seen


def extract_join_groups(text: str) -> list[dict]:
    """抽取通知里的 QQ 群号/扫码进群提示，返回 [{"group_id": "...", "context": "..."}]。"""
    out: list[dict] = []
    seen: set[str] = set()
    for pat in (GROUP_JOIN_RE, GROUP_BEFORE_RE):
        for m in pat.finditer(text or ""):
            gid = m.group(1)
            if gid in seen:
                continue
            # 5~12 位；过滤明显不是群号的年份/短号
            if len(gid) < 5:
                continue
            if len(gid) == 11 and gid.startswith("1") and re.search(r"手机|电话", text[max(0, m.start() - 8):m.end() + 8]):
                continue
            seen.add(gid)
            ctx = text[max(0, m.start() - 10):min(len(text), m.end() + 8)].replace("\n", " ").strip()
            out.append({"group_id": gid, "context": ctx[:80]})
    if not out and QR_JOIN_RE.search(text or ""):
        out.append({"group_id": "", "context": "需扫码进群（原通知中的二维码/图片，暂不支持自动识别）"})
    return out


def extract_organizer(text: str) -> str | None:
    for pat in ORGANIZER_RE:
        m = pat.search(text)
        if m:
            name = m.group(1).strip(" ：:，,。")
            if 1 < len(name) <= 30:
                return name
    return None


def extract_eligibility_text(text: str) -> str | None:
    hits = []
    for m in ELIGIBILITY_SENT_RE.finditer(text):
        s = m.group(0).strip()
        if 4 <= len(s) <= 160 and s not in hits:
            hits.append(s)
        if sum(len(h) for h in hits) > 320:
            break
    return "；".join(hits)[:320] if hits else None


GENERIC_TITLE_WORDS = {
    "通知", "重要通知", "紧急通知", "公告", "各位同学", "各位班长", "全体学生", "全体同学",
    "同学们", "大家好", "各位", "班长", "团支书", "温馨提示", "@全体成员", "各位同学大家好",
}


def _is_generic_line(line: str) -> bool:
    raw = re.sub(r"^[【\[][^】\]]{1,10}[】\]]\s*", "", line).strip()
    if not raw:
        return True
    if raw in GENERIC_TITLE_WORDS:
        return True
    tokens = [t for t in re.split(r"[：:，,。.!！\s]+", raw) if t]
    return bool(tokens) and all(t in GENERIC_TITLE_WORDS for t in tokens)


def make_title(text: str, kind: str) -> str:
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    first = lines[0] if lines else text.strip()
    candidate = ""
    for ln in lines:
        if not _is_generic_line(ln):
            candidate = ln
            break
    if not candidate:
        candidate = first
    # 去掉开头常见的【通知】/emoji 装饰，保留正文
    stripped = re.sub(r"^[【\[][^】\]]{1,8}[】\]]\s*", "", candidate).strip()
    candidate = stripped or candidate
    if len(candidate) > 44:
        cut = candidate[:44]
        for sep in ("。", "；", "，", "：", " "):
            idx = cut.rfind(sep)
            if idx >= 20:
                cut = cut[:idx]
                break
        candidate = cut + "…"
    return candidate or f"{KIND_LABELS.get(kind, kind)}通知"


def summarize(text: str, limit: int = 220) -> str:
    flat = re.sub(r"\s+", " ", text).strip()
    if len(flat) <= limit:
        return flat
    return flat[:limit].rstrip() + "…"


def compute_priority(kind: str, benefits: list[str], deadline_iso: str | None, interests_hit: int, now: datetime) -> int:
    base = {"qualification": 82, "competition": 78, "admin": 80, "online_task": 68, "offline_event": 58, "other": 30}.get(kind, 50)
    score = base
    if benefits:
        score += 6
        if any(b in benefits for b in ("学分", "综测", "加分", "绩点", "志愿时长")):
            score += 8
    if deadline_iso:
        try:
            dl = datetime.fromisoformat(deadline_iso)
            if dl.tzinfo is None:
                dl = dl.replace(tzinfo=now.tzinfo)
            hours = (dl - now).total_seconds() / 3600
            if hours <= 24:
                score += 12
            elif hours <= 72:
                score += 8
            elif hours <= 168:
                score += 4
        except ValueError:
            pass
    score += min(interests_hit * 2, 6)
    return max(0, min(100, score))


def item_key_for(kind: str, title: str, deadline_iso: str | None) -> str:
    norm_title = re.sub(r"[\s\W_]+", "", (title or "").lower())
    dl = (deadline_iso or "")[:16]
    raw = f"{kind}|{norm_title[:60]}|{dl}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def extract_items(
    text: str,
    *,
    now: datetime | None = None,
    tz_name: str = DEFAULT_TZ,
    interests: list[str] | None = None,
    source_group: str = "",
    source_msg_id: str = "",
    source_sender_id: str = "",
    sender_name: str = "",
    extra_links: list[str] | None = None,
    min_length: int = 6,
) -> list[dict[str, Any]]:
    """从一条消息正文抽取事项列表（当前每条消息最多产出一个主事项）。"""
    text = clean_text(text)
    if not text or len(text) < min_length:
        return []
    kind, conf = classify(text)
    if not kind:
        return []

    tz = _tz(tz_name)
    now = now or datetime.now(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)

    deadline = extract_deadline(text, now, tz_name)
    deadline_iso = deadline["iso"] if deadline else None
    event_time = extract_event_time(text, now, tz_name, deadline_iso)
    mode = detect_mode(text, kind)
    benefits = extract_benefits(text)
    materials = extract_materials(text)
    links = extract_links(text)
    for url in extra_links or []:
        if url and url not in links:
            links.append(url)
    title = make_title(text, kind)
    summary = summarize(text)

    interests = interests or []
    interests_hit = sum(1 for kw in interests if kw and kw in text)
    priority = compute_priority(kind, benefits, deadline_iso, interests_hit, now)
    relevance = round(min(1.0, 0.5 + 0.12 * interests_hit + (0.15 if benefits else 0.0)), 2)
    organizer = extract_organizer(text)
    eligibility = extract_eligibility_text(text)
    join_groups = extract_join_groups(text)

    return [
        {
            "item_key": item_key_for(kind, title, deadline_iso),
            "kind": kind,
            "title": title,
            "summary": summary,
            "organizer": organizer,
            "deadline": deadline_iso,
            "deadline_text": deadline["phrase"] if deadline else None,
            "event_time": event_time,
            "mode": mode,
            "materials": materials,
            "eligibility": eligibility,
            "join_groups": join_groups,
            "benefits": benefits,
            "links": links,
            "source_group": source_group,
            "source_msg_id": str(source_msg_id or ""),
            "source_sender_id": str(source_sender_id or ""),
            "sender_name": sender_name,
            "raw_excerpt": text[:600],
            "priority": priority,
            "relevance": relevance,
            "confidence": conf,
            "extractor": "rule",
        }
    ]


def looks_like_notice(text: str) -> bool:
    return bool(text) and bool(NOTICE_HINT_RE.search(text))


def fallback_event_time(text: str, now: datetime | None = None, tz_name: str = DEFAULT_TZ) -> str | None:
    """无截止语义时，取第一个未来日期用于展示/提醒参考。"""
    tz = _tz(tz_name)
    now = now or datetime.now(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    for c in find_dates(text, now, tz_name):
        if c.dt >= now:
            return c.dt.isoformat(timespec="seconds")
    return None
