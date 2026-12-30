"""可选的 LLM 抽取器（OpenAI 兼容接口）。没有配置 key 时自动跳过，规则引擎兜底。"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any

import httpx

from . import extract as ex
from .config import Config

log = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "你是大学班级事务分析助手。把QQ班级群里的一条消息解析成班级事项。只输出 JSON，不要解释。\n"
    "输出格式：{\"items\":[{...}]}。每个 item 字段：\n"
    "kind: competition|qualification|online_task|offline_event|admin|other 之一；\n"
    "title: 简洁标题(≤40字)；summary: 一两句摘要；organizer: 主办方或空；\n"
    "deadline: 报名/提交截止时间，ISO 8601 带 +08:00，无法确定填空字符串；\n"
    "event_time: 活动举办时间，同样格式或空；mode: online|offline|hybrid|unknown；\n"
    "materials: 字符串数组；eligibility: 参与资格条件原文或概括；benefits: 字符串数组(学分/综测/加分/绩点/志愿时长/证书等)；\n"
    "links: 字符串数组；confidence: 0~1。\n"
    "判断说明：比赛竞赛=competition；奖学金/评优/最美大学生等评选=qualification；"
    "线上学习打卡、诗词学习、征文文稿等可线上完成的任务=online_task；"
    "讲座、晚会、运动会、线下志愿服务等需到场=offline_event；"
    "综测、学分认定、评教、选课、体测、缴费、材料上交等教务利益相关=admin。\n"
    "如果消息只是闲聊、问候、收到，返回 {\"items\":[]}。"
)

ALLOWED_KINDS = set(ex.KIND_LABELS.keys())


class LLMExtractor:
    def __init__(self, config: Config):
        self.config = config

    def available(self) -> bool:
        return self.config.llm_should_run() and bool(self.config.llm_api_key())

    async def extract(self, text: str, *, now: datetime | None = None, tz_name: str = "Asia/Shanghai") -> list[dict[str, Any]] | None:
        """成功返回规范化后的 items；不可用或失败返回 None。"""
        if not self.available():
            return None
        ext = self.config.data["extraction"]
        api_key = self.config.llm_api_key()
        url = str(ext.get("llm_base_url") or "").rstrip("/") + "/chat/completions"
        now = now or datetime.now()
        user_prompt = (
            f"当前时间：{now.isoformat()}（时区 {tz_name}）。\n"
            f"消息正文：\n{text[:6000]}"
        )
        payload = {
            "model": ext.get("llm_model") or "deepseek-chat",
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        try:
            async with httpx.AsyncClient(timeout=float(ext.get("llm_timeout_sec") or 45)) as client:
                resp = await client.post(url, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, json=payload)
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
        except Exception as exc:  # 网络/鉴权/格式异常统一降级到规则
            log.warning("LLM 抽取失败，回退规则结果: %s", exc)
            return None

        try:
            data = _parse_json_content(content)
        except Exception as exc:
            log.warning("LLM 输出不是合法 JSON: %s", exc)
            return None
        raw_items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(raw_items, list):
            return None

        out: list[dict[str, Any]] = []
        for raw in raw_items[:5]:
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get("kind") or "").strip()
            title = str(raw.get("title") or "").strip()
            if kind not in ALLOWED_KINDS or not title or kind == "other":
                continue
            deadline = _norm_iso(raw.get("deadline"), tz_name)
            event_time = _norm_iso(raw.get("event_time"), tz_name)
            mode = str(raw.get("mode") or "").strip().lower()
            if mode not in ("online", "offline", "hybrid", "unknown"):
                mode = ex.detect_mode(text, kind)
            benefits = _str_list(raw.get("benefits"))
            links = _str_list(raw.get("links"))
            for url_ in ex.extract_links(text):
                if url_ not in links:
                    links.append(url_)
            materials = _str_list(raw.get("materials"))
            try:
                conf = float(raw.get("confidence") or 0.78)
            except (TypeError, ValueError):
                conf = 0.78
            out.append(
                {
                    "item_key": ex.item_key_for(kind, title, deadline),
                    "kind": kind,
                    "title": title[:80],
                    "summary": str(raw.get("summary") or ex.summarize(text))[:300],
                    "organizer": (str(raw.get("organizer") or "").strip() or ex.extract_organizer(text)),
                    "deadline": deadline,
                    "deadline_text": deadline and deadline[:16],
                    "event_time": event_time,
                    "mode": mode,
                    "materials": materials,
                    "eligibility": (str(raw.get("eligibility") or "").strip() or ex.extract_eligibility_text(text)),
                    "join_groups": ex.extract_join_groups(text),
                    "benefits": benefits,
                    "links": links,
                    "source_group": "",
                    "source_msg_id": "",
                    "source_sender_id": "",
                    "sender_name": "",
                    "raw_excerpt": ex.clean_text(text)[:600],
                    "priority": 60,
                    "relevance": 0.6,
                    "confidence": max(0.0, min(1.0, conf)),
                    "extractor": "llm",
                }
            )
        return out


def _parse_json_content(content: str) -> Any:
    content = (content or "").strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    return json.loads(content)


def _str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def _norm_iso(value: Any, tz_name: str) -> str | None:
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        from zoneinfo import ZoneInfo

        try:
            dt = dt.replace(tzinfo=ZoneInfo(tz_name))
        except Exception:
            return None
    return dt.isoformat(timespec="seconds")
