"""服务编排：QQ 事件 → 落库 → 抽取 → 资格判定 → 分流 → 动作/提醒/通知。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import extract as ex
from . import attachments as attlib
from .config import Config
from .db import Store, utc_now
from .llm import LLMExtractor
from .profile import Profile, evaluate_eligibility

log = logging.getLogger(__name__)

ACTIVE_STATUSES_EXCLUDED_FROM_REMINDER = ("skipped", "done", "info", "archived", "expired")
MODE_LABELS = {"online": "线上", "offline": "线下", "hybrid": "线上线下", "unknown": "待确认"}
PUSH_PREFIX = "【班级事务管家"
WRITING_HINT_RE = re.compile(r"征文|文稿|心得|读后感|观后感|演讲稿|文章|作品征集|征集作品|投稿|诗词|诗歌|文案|总结|报告|论文|计划书|申报书|申请理由|个人事迹|作业|文档|Word|word")
DELIVER_HINT_RE = re.compile(r"交给我|发给我|发我|提交给我|发送给我|发给|交给|提交给|报送给|发送至|发至|报给|私聊发|私发")


def parse_command(text: str) -> tuple[str, int | None] | None:
    """解析手机 QQ 里发来的指令。返回 (动作, 事项编号) 或 None。"""
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^(?:管家|小助手)[\s,，:：]*", "", t).strip()
    compact = re.sub(r"\s+", "", t).replace("＃", "#").replace("：", ":")
    if compact in ("菜单", "列表", "待办", "全部待办"):
        return ("menu", None)
    if compact in ("状态",):
        return ("status", None)
    if compact.lower() in ("帮助", "help", "?", "？", "怎么用", "指令"):
        return ("help", None)
    m = re.match(r"^(?:加群|进群|入群|加入群|申请加群)(?:第|#)?(\d{5,12})$", compact)
    if m:
        return ("join_group", int(m.group(1)))
    m = re.match(r"^(?:草稿|查看草稿|看草稿|预览草稿)(?:第|#)?(\d+)(?:项|号|条)?$", compact)
    if m:
        return ("draft", int(m.group(1)))
    m = re.match(r"^(?:确认|确认提交|提交|可以提交|同意提交|确认无误|通过)(?:第|#)?(\d+)(?:项|号|条)?$", compact)
    if m:
        return ("confirm", int(m.group(1)))
    m = re.match(r"^(?:重写|重新生成)(?:第|#)?(\d+)(?:项|号|条)?$", compact)
    if m:
        return ("rewrite", int(m.group(1)))
    num = r"(?:第|#)?(\d+)(?:项|号|条)?"
    m = re.match(rf"^(?:去|参加|报名|帮我报名|帮我参加|确认办理|确认|我要参加|我要报名|要|冲){num}$", compact)
    if m:
        return ("go", int(m.group(1)))
    m = re.match(rf"^{num}(?:去|参加|报名|确认)$", compact) or re.match(rf"^(?:第|#)(\d+)(?:项|号|条)?(?:去|参加|报名|确认)$", compact)
    if m:
        return ("go", int(m.group(1)))
    m = re.match(rf"^(?:不去|不参加|不报名|忽略|跳过|放弃|取消参加|取消报名|不要|算了|不去了){num}$", compact)
    if m:
        return ("skip", int(m.group(1)))
    m = re.match(rf"^{num}(?:不去|不参加|忽略|跳过|放弃|取消)$", compact) or re.match(rf"^(?:第|#)(\d+)(?:项|号|条)?(?:不去|不参加|忽略|跳过|取消)$", compact)
    if m:
        return ("skip", int(m.group(1)))
    m = re.match(rf"^(?:详情|查看|看详情|信息|原文|详情查看){num}$", compact)
    if m:
        return ("detail", int(m.group(1)))
    m = re.match(rf"^{num}(?:详情|查看|原文)$", compact) or re.match(rf"^(?:第|#)(\d+)(?:项|号|条)?(?:详情|查看|原文)$", compact)
    if m:
        return ("detail", int(m.group(1)))
    return None


class AssistantService:
    def __init__(self, config: Config, store: Store, profile: Profile):
        self.config = config
        self.store = store
        self.profile = profile
        self.llm = LLMExtractor(config)
        self.client = None  # OneBotClient，由 main 注入
        self.started_at = time.time()
        self.runtime: dict[str, Any] = {"last_catchup": None, "last_llm_at": None}
        self._bg_tasks: set[asyncio.Task] = set()
        self._catching_up = False
        self._flushing = False
        try:
            self.tz = ZoneInfo(config["timezone"])
        except Exception:
            self.tz = ZoneInfo("Asia/Shanghai")

    # ------------------------------------------------------------------ 状态
    def status(self) -> dict:
        st = self.client.state if self.client is not None else {}
        return {
            "connected": bool(st.get("connected")),
            "self_id": st.get("self_id") or self.store.meta_get("self_id", "") or "",
            "nickname": st.get("nickname") or self.store.meta_get("nickname", "") or "",
            "last_event_at": st.get("last_event_at"),
            "last_connected_at": st.get("last_connected_at"),
            "last_error": st.get("last_error"),
            "last_catchup": self.runtime.get("last_catchup"),
            "llm": self.llm.available(),
            "profile": self.profile.completeness(),
            "started_at": self.started_at,
        }

    # ------------------------------------------------------------- OneBot 回调
    def on_login(self, info: dict) -> None:
        self.store.meta_set("self_id", str(info.get("user_id") or ""))
        self.store.meta_set("nickname", str(info.get("nickname") or ""))

    def on_groups(self, groups: Any) -> None:
        if not isinstance(groups, list):
            return
        cfg_ids = [str(x) for x in self.config["monitor"].get("group_ids") or []]
        hv_ids = {str(x) for x in (self.config["monitor"].get("high_value_groups") or {}).keys()}
        excluded = [str(x) for x in self.config["monitor"].get("exclude_group_name_keywords") or [] if x]
        for g in groups:
            if not isinstance(g, dict):
                continue
            gid = str(g.get("group_id") or "")
            name = str(g.get("group_name") or "")
            if not gid:
                continue
            if cfg_ids:
                monitored = gid in cfg_ids or gid in hv_ids
            else:
                monitored = not any(k in name for k in excluded)
            self.store.upsert_group(gid, name, int(g.get("member_count") or 0), 1 if monitored else 0)
            # 首次发现的群：给一条通知方便确认监控范围
            if self.store.meta_get(f"group_notified_{gid}") != "1" and monitored:
                self.store.meta_set(f"group_notified_{gid}", "1")
        log.info("已同步群列表：%d 个群", len(groups))

    async def on_ready(self) -> None:
        """连接成功后：拉群列表 → 补历史消息与群公告。"""
        try:
            info = await self.client.call("get_login_info")
            if isinstance(info, dict):
                self.on_login(info)
        except Exception as exc:
            log.warning("get_login_info 失败: %s", exc)
        try:
            groups = await self.client.call("get_group_list")
            self.on_groups(groups)
        except Exception as exc:
            log.warning("get_group_list 失败: %s", exc)
        await self.catch_up()

    def handle_event(self, payload: dict) -> None:
        post_type = payload.get("post_type")
        try:
            if post_type == "message":
                if payload.get("message_type") == "group":
                    self.handle_group_message(payload)
                elif payload.get("message_type") == "private":
                    self.handle_private_message(payload)
            elif post_type == "message_sent":
                self.handle_self_message(payload)
            elif post_type == "notice":
                notice_type = payload.get("notice_type")
                if notice_type == "group_upload":
                    self.handle_group_upload(payload)
        except Exception:
            log.exception("处理事件失败 post_type=%s", post_type)

    # ------------------------------------------------------------- QQ 指令
    def handle_self_message(self, payload: dict) -> None:
        """处理本账号在手机/电脑 QQ 自发消息里输入给管家的指令。"""
        if payload.get("message_type") != "private":
            return
        self_id = str(payload.get("self_id") or "")
        if str(payload.get("user_id") or "") != self_id:
            return
        message = payload.get("message")
        if isinstance(message, list):
            text = "".join(str((seg.get("data") or {}).get("text") or "") for seg in message if isinstance(seg, dict) and seg.get("type") == "text")
        else:
            text = str(message or payload.get("raw_message") or "")
        text = text.strip()
        if not text or text.startswith(PUSH_PREFIX):
            return
        km = re.match(r"^(?:管家[\s,，:：]*)?(?:查细则|细则|知识库|知识)[\s:：]*(.+)$", text)
        if km:
            self._spawn(self._handle_knowledge(km.group(1).strip()))
            return
        fm = re.match(r"^(?:管家[\s,，:：]*)?(?:试填|填表)\s+(https?://\S+)$", text)
        if fm:
            self._spawn(self._handle_formfill(fm.group(1)))
            return
        cmd = parse_command(text)
        if cmd is None:
            # 也允许「管家 …」后的任意文本进入帮助，普通自发笔记不回应
            if re.match(r"^(?:管家|小助手)", text):
                self._spawn(self._reply_qq("没看懂这条指令。\n" + self._help_text()))
            return
        self._spawn(self._handle_command(cmd[0], cmd[1]))

    async def _reply_qq(self, text: str) -> None:
        if self.client is None:
            return
        targets = (self.config.data.get("notify") or {}).get("qq_targets") or []
        if not targets:
            return
        target = targets[0]
        try:
            uid: Any = int(target) if str(target).isdigit() else target
            await self.client.call("send_private_msg", {"user_id": uid, "message": text[:2500], "auto_escape": True})
        except Exception as exc:
            log.warning("指令回复发送失败: %s", exc)

    @staticmethod
    def _help_text() -> str:
        return (
            "【班级事务管家｜指令说明】\n"
            "━━━━━━━━━━━━━━\n"
            "菜单 —— 查看全部待办与编号\n"
            "去4 / 帮我报名4 —— 确认参加或报名 #4\n"
            "不去4 / 忽略4 —— 不参加 #4，不再提醒\n"
            "详情4 —— 查看 #4 的截止、材料、原文与链接\n"
            "草稿4 —— 查看 #4 已生成的文稿草稿\n"
            "确认4 —— 确认草稿内容后提交（邮件/表单）\n"
            "重写4 —— 重新生成 #4 的草稿\n"
            "加群123456789 —— 查询群/获取加群链接\n"
            "细则 志愿时长 —— 查综测细则相关条款\n"
            "状态 —— 查看连接与统计\n"
            "帮助 —— 显示本说明\n"
            "━━━━━━━━━━━━━━\n"
            "也支持「管家 去4」「#4 详情」等写法。"
        )

    def _item_line(self, it: dict) -> str:
        dl = ""
        if it.get("deadline"):
            try:
                dl = "｜截止 " + datetime.fromisoformat(it["deadline"]).strftime("%m-%d %H:%M")
            except ValueError:
                dl = ""
        return f"#{it['id']} {ex.KIND_LABELS.get(it['kind'], it['kind'])}｜{it['title']}{dl}"

    async def _handle_knowledge(self, query: str) -> None:
        kdir = self.config.data_dir / "knowledge"
        chunks: list[str] = []
        for f in sorted(kdir.glob("*.txt")):
            try:
                raw = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for seg in re.split(r"[。\n；;]+", raw):
                seg = seg.strip()
                if seg and query in seg and seg not in chunks:
                    chunks.append(seg)
        if not chunks:
            # 精确匹配不到时退化为 2 字词模糊匹配（如「志愿时长」可命中含「志愿」「时长」的条款）
            grams = [query[i:i + 2] for i in range(max(0, len(query) - 1))] or [query]
            for f in sorted(kdir.glob("*.txt")):
                try:
                    raw = f.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for seg in re.split(r"[。\n；;]+", raw):
                    seg = seg.strip()
                    if seg and any(g in seg for g in grams) and seg not in chunks:
                        chunks.append(seg)
        if not chunks:
            await self._reply_qq(f"【班级事务管家｜知识库】\n━━━━━━━━━━━━━━\n没找到「{query}」相关内容。目前收录：综测细则。")
            return
        lines = ["【班级事务管家｜综测细则】", "━━━━━━━━━━━━━━"]
        for c in chunks[:4]:
            lines.append("• " + (c[:170] + ("…" if len(c) > 170 else "")))
        lines += ["━━━━━━━━━━━━━━", "完整原文：data/knowledge/综测细则_人工智能学院.txt"]
        await self._reply_qq("\n".join(lines))

    async def _handle_formfill(self, url: str) -> None:
        await self._reply_qq("【班级事务管家｜表单试填】\n━━━━━━━━━━━━━━\n正在用已登录浏览器打开表单、识别字段并试填（只填不提交），请稍候…")
        try:
            from . import formfill

            res = await asyncio.to_thread(formfill.fill_form, url, self.profile.data, profile_dir=formfill.DEFAULT_PROFILE, headless=True, submit=False)
        except Exception as exc:
            await self._reply_qq(f"【班级事务管家｜表单试填】\n失败：{exc}")
            return
        fields = res.get("fields", [])
        matched = [f for f in fields if f.get("status") == "filled"]
        pending = [f for f in fields if f.get("status") in ("profile_missing", "unmatched", "no_matching_option")]
        lines = [
            "【班级事务管家｜表单试填结果】", "━━━━━━━━━━━━━━",
            f"页面：{res.get('title') or url}", f"已自动填写：{len(matched)} 个字段", f"未处理字段：{len(pending)} 个",
        ]
        if matched:
            lines.append("已填：" + "、".join(str(f.get("label") or "")[:16] for f in matched[:8]))
        if pending:
            lines.append("未填/未匹配：" + "、".join(str(f.get("label") or "")[:18] for f in pending[:8]))
        lines += ["尚未提交，已截图保存到 data/formfill/ 供核对。确认无误后再让我提交。"]
        await self._reply_qq("\n".join(lines))

    async def _handle_command(self, action: str, item_id: int | None) -> None:
        if action == "help":
            await self._reply_qq(self._help_text())
            return
        if action == "help":
            await self._reply_qq(self._help_text())
            return
        if action == "menu":
            items = [it for it in self.store.list_items(limit=300) if it["status"] in ("awaiting_user", "auto_planned", "user_go")]
            if not items:
                await self._reply_qq("【班级事务管家｜待办清单】\n━━━━━━━━━━━━━━\n目前没有进行中的事项。\n有新通知会第一时间推送给你。")
                return
            lines = ["【班级事务管家｜待办清单】", "━━━━━━━━━━━━━━"]
            for it in items[:20]:
                st = {"awaiting_user": "待决定", "auto_planned": "自动处理中", "user_go": "已确认"}.get(it["status"], it["status"])
                lines.append(f"{self._item_line(it)}｜{st}")
            if len(items) > 20:
                lines.append(f"…… 共 {len(items)} 条，仅显示前 20 条")
            lines += ["━━━━━━━━━━━━━━", "回复：去4 / 不去4 / 详情4（把 4 换成对应编号）"]
            await self._reply_qq("\n".join(lines))
            return
        if action == "status":
            st = self.status()
            stats = self.store.stats()
            await self._reply_qq(
                "【班级事务管家｜运行状态】\n━━━━━━━━━━━━━━\n"
                f"QQ：{'已连接' if st['connected'] else '未连接'}（{st.get('nickname') or ''} {st.get('self_id') or ''}）\n"
                f"监控群：25级计算机1班班级群\n"
                f"待你决定：{stats['awaiting_user']}｜自动处理：{stats['auto_planned']}｜已确认：{stats['user_go']}｜已完成：{stats['done']}\n"
                "━━━━━━━━━━━━━━\n回复「菜单」查看待办"
            )
            return
        if action == "join_group":
            gid = str(item_id)
            already, link = await self._join_group_info(gid)
            if already:
                await self._reply_qq(f"【班级事务管家｜加群提示】\n━━━━━━━━━━━━━━\n群号：{gid}\n状态：✅ 已在群中，无需重复加入。")
            elif link:
                await self._reply_qq(
                    "【班级事务管家｜加群链接】\n━━━━━━━━━━━━━━\n"
                    f"群号：{gid}\n链接：{link}\n"
                    "━━━━━━━━━━━━━━\n请点击链接或在 QQ 搜索群号申请加入；加入后系统会自动检测并回填。"
                )
            else:
                await self._reply_qq(
                    f"【班级事务管家｜加群提示】\n━━━━━━━━━━━━━━\n群号：{gid}\n"
                    "说明：暂未取到分享链接（可能是隐私群或需验证）。请手动在 QQ 搜索群号申请加入，加入后系统会自动检测并回填。"
                )
            return
        if action in ("draft", "confirm", "rewrite") and item_id is None:
            return
        if action in ("draft", "confirm", "rewrite"):
            item = self.store.get_item(item_id)
            if not item:
                await self._reply_qq(f"❓ 没找到编号 #{item_id} 的事项。回复「菜单」查看现有待办与编号。")
                return
            if action == "draft":
                act = next((a for a in self.store.actions_for_item(item["id"]) if a["type"] != "join_group" and a.get("evidence_path")), None)
                path = act.get("evidence_path") if act else None
                if not path or not Path(path).exists():
                    await self._reply_qq(f"还没有为 #{item_id} 生成草稿。\n先回复「去{item_id}」让我开始准备，生成后会通知你。")
                    return
                content = Path(path).read_text(encoding="utf-8", errors="ignore")
                preview = content[:1700] + ("\n……（草稿较长，已截断）" if len(content) > 1700 else "")
                await self._reply_qq(
                    f"【班级事务管家｜草稿预览 #{item_id}】\n━━━━━━━━━━━━━━\n{preview}\n━━━━━━━━━━━━━━\n"
                    f"核对后回复「确认{item_id}」提交；要重写回复「重写{item_id}」；不改就留在本机不影响。"
                )
                return
            if action == "rewrite":
                path = await self._generate_document(item)
                if not path:
                    await self._reply_qq(f"重写失败：LLM 不可用或未配置。请稍后再试。")
                    return
                acts = [a for a in self.store.actions_for_item(item["id"]) if a["type"] not in ("join_group",)]
                if acts:
                    self.store.update_action(acts[0]["id"], "awaiting_confirmation", "已重新生成文稿草稿", path)
                else:
                    self.store.add_action(item["id"], "rewrite_draft", "awaiting_confirmation", {}, "已重新生成文稿草稿", path)
                await self._reply_qq(f"✅ 已重新生成 #{item_id} 的草稿。\n回复「草稿{item_id}」查看，核对后回复「确认{item_id}」提交。")
                return
            if action == "confirm":
                acts = [a for a in self.store.actions_for_item(item["id"]) if a["type"] not in ("join_group", "record_schedule", "handle_admin", "user_skip", "user_ack", "llm_enrich")]
                act = next((a for a in acts if a.get("evidence_path") and Path(a["evidence_path"]).exists()), None)
                if not act:
                    await self._reply_qq(f"#{item_id} 当前没有可确认的草稿。\n先回复「去{item_id}」让我准备材料；或回复「详情{item_id}」查看状态。")
                    return
                reply = await self._submit_after_confirm(item, act)
                await self._reply_qq(reply)
                return
        if item_id is None:
            return
        item = self.store.get_item(item_id)
        if not item:
            await self._reply_qq(f"❓ 没找到编号 #{item_id} 的事项。\n回复「菜单」查看现有待办与编号。")
            return
        if action == "detail":
            await self._reply_qq(self._detail_text(item))
            return
        if action == "go":
            if item["status"] == "done":
                await self._reply_qq(f"ℹ️ #{item_id} 已完成，无需重复操作。")
                return
            if item["status"] == "expired":
                await self._reply_qq(f"ℹ️ #{item_id} 已过期：{item['title']}")
                return
            if item["status"] in ("user_go",):
                await self._reply_qq(f"ℹ️ #{item_id} 已经确认过了：{item['title']}\n回复「详情{item_id}」查看进展。")
                return
            updated = self.decide(item_id, "go")
            if updated is None:
                return
            if updated["kind"] == "offline_event":
                tail = "已记录参加，请按时到场；截止前会提醒你。"
            elif updated["kind"] in ("competition", "qualification", "online_task"):
                tail = "已加入处理队列，处理结果会再私聊通知你（需要到外部平台确认的会说明）。"
            else:
                tail = "已确认，请按通知要求办理。"
            await self._reply_qq(f"✅ 已执行：去{item_id}\n事项：{updated['title']}\n状态：{tail}")
            return
        if action == "skip":
            if item["status"] == "done":
                await self._reply_qq(f"ℹ️ #{item_id} 已完成，不能改为忽略。")
                return
            if item["status"] == "skipped":
                await self._reply_qq(f"ℹ️ #{item_id} 已经是忽略状态：{item['title']}")
                return
            self.decide(item_id, "skip")
            await self._reply_qq(f"✅ 已忽略 #{item_id}：{item['title']}\n之后不再提醒。回复「菜单」查看其他待办。")

    def _detail_text(self, item: dict) -> str:
        lines = ["【班级事务管家｜事项详情】", "━━━━━━━━━━━━━━", f"编号：#{item['id']}",
                 f"类型：{ex.KIND_LABELS.get(item['kind'], item['kind'])} ｜ 形式：{MODE_LABELS.get(item.get('mode') or 'unknown', '待确认')}",
                 f"事项：{item['title']}"]
        if item.get("deadline"):
            lines.append("截止：" + self._fmt_dt(item["deadline"]) + self._remain_text(item["deadline"]))
        else:
            lines.append("截止：未识别到明确时间，请看原文")
        if item.get("event_time"):
            lines.append("活动时间：" + self._fmt_dt(item["event_time"]))
        if item.get("organizer"):
            lines.append("主办：" + str(item["organizer"]))
        jg = item.get("join_groups") or []
        if jg:
            gids = [str(x.get("group_id")) for x in jg if x.get("group_id")]
            if gids:
                lines.append("需加群：" + "、".join(gids) + "（回复「加群" + gids[0] + "」获取加群链接）")
            else:
                lines.append("需加群：" + str(jg[0].get("context") or "扫码进群（见原通知）")[:70])
        if item.get("benefits"):
            lines.append("收益：" + "、".join(item["benefits"]))
        if item.get("materials"):
            lines.append("涉及材料：" + "、".join(item["materials"]))
        if item.get("eligibility_verdict"):
            v = {"eligible": "✅ 通过", "ineligible": "⛔ 不符", "unknown": "❔ 待确认"}.get(item["eligibility_verdict"], item["eligibility_verdict"])
            lines.append(f"资格核对：{v}" + (f"（{item.get('eligibility_note') or ''}）" if item.get("eligibility_note") else ""))
        status_label = {"awaiting_user": "待你决定", "auto_planned": "自动处理中", "user_go": "已确认", "done": "已完成", "skipped": "已忽略", "expired": "已过期"}.get(item["status"], item["status"])
        lines.append(f"当前状态：{status_label}")
        actions = self.store.actions_for_item(item["id"])
        if actions:
            a = actions[0]
            lines.append(f"处理记录：{a['type']} → {a['status']}" + (f"（{a['result']}）" if a.get("result") else ""))
        excerpt = (item.get("raw_excerpt") or "").replace("\n", " ").strip()
        if excerpt:
            lines.append("原文：" + (excerpt[:260] + "…" if len(excerpt) > 260 else excerpt))
        for url in (item.get("links") or [])[:3]:
            lines.append("链接：" + str(url))
        lines.append("━━━━━━━━━━━━━━")
        if item["status"] in ("awaiting_user", "user_go"):
            lines.append(f"回复：去{item['id']} / 不去{item['id']} / 菜单")
        else:
            lines.append("回复：菜单 查看其他待办")
        return "\n".join(lines)

    # ------------------------------------------------------------- 消息标准化
    def _is_monitored(self, group_id: str) -> bool:
        mon = self.config["monitor"]
        cfg_ids = [str(x) for x in mon.get("group_ids") or []]
        hv_ids = {str(x) for x in (mon.get("high_value_groups") or {}).keys()}
        if cfg_ids:
            return group_id in cfg_ids or group_id in hv_ids
        g = self.store.get_group(group_id)
        if g is not None:
            return bool(g["monitored"])
        return True

    def _allowed_kinds(self, group_id: str) -> set[str] | None:
        hv = self.config["monitor"].get("high_value_groups") or {}
        kinds = hv.get(str(group_id))
        if kinds is None:
            return None
        return set(kinds)

    def _normalize(self, ev: dict) -> dict:
        message = ev.get("message")
        attachments: list[dict] = []
        extra_links: list[str] = []
        parts: list[str] = []
        kind = "text"

        if isinstance(message, str):
            parts.append(message)
        elif isinstance(message, list):
            for seg in message:
                if not isinstance(seg, dict):
                    continue
                stype = seg.get("type")
                data = seg.get("data") or {}
                if stype == "text":
                    parts.append(str(data.get("text") or ""))
                elif stype == "at":
                    qq = str(data.get("qq") or "")
                    if qq == "all":
                        parts.append("[@全体成员]")
                elif stype == "image":
                    url = data.get("url") or data.get("file") or ""
                    attachments.append({"kind": "image", "name": str(data.get("file") or ""), "url": str(url), "size": int(data.get("file_size") or 0)})
                    kind = "image"
                    parts.append("[图片]")
                elif stype == "file":
                    name = str(data.get("name") or data.get("file") or "群文件")
                    url = str(data.get("url") or "")
                    attachments.append({"kind": "file", "name": name, "url": url, "size": int(data.get("file_size") or data.get("size") or 0)})
                    kind = "file"
                    parts.append(f"[文件] {name}")
                elif stype == "json":
                    raw = str(data.get("data") or "")
                    title = desc = url = ""
                    try:
                        card = json.loads(raw)
                        meta = card.get("meta") or {}
                        for v in meta.values():
                            if isinstance(v, dict):
                                title = title or str(v.get("title") or "")
                                desc = desc or str(v.get("desc") or "")
                                url = url or str(v.get("qqdocurl") or v.get("url") or v.get("jumpUrl") or "")
                        if not url:
                            url = str(card.get("url") or "")
                    except (ValueError, AttributeError):
                        pass
                    if url:
                        extra_links.append(url)
                    text = " ".join(x for x in (title, desc, url) if x)
                    if text:
                        parts.append(f"[卡片] {text}")
                    kind = "card"
                elif stype == "xml":
                    parts.append("[卡片消息]")
                    kind = "card"
                elif stype == "mface":
                    summary = str(data.get("summary") or "")
                    if summary:
                        parts.append(summary)
                elif stype == "record":
                    parts.append("[语音]")
                    kind = "record"
                elif stype == "video":
                    parts.append("[视频]")
                    kind = "video"
                elif stype == "forward":
                    parts.append("[合并转发]")
                    kind = "forward"
                elif stype == "markdown":
                    parts.append(str(data.get("content") or ""))
        elif message is None:
            parts.append(str(ev.get("raw_message") or ""))

        text = "".join(parts) if isinstance(message, list) else ("".join(parts) or str(ev.get("raw_message") or ""))
        text = re.sub(r"^\[@全体成员\]", "[@全体成员] ", text).strip()
        sender = ev.get("sender") or {}
        return {
            "msg_id": str(ev.get("message_id") or ""),
            "group_id": str(ev.get("group_id") or ""),
            "sender_id": str(ev.get("user_id") or sender.get("user_id") or ""),
            "sender_name": str(sender.get("card") or sender.get("nickname") or ev.get("user_id") or ""),
            "sent_at": int(ev.get("time") or time.time()),
            "kind": kind,
            "text": text,
            "attachments": attachments,
            "extra_links": extra_links,
            "raw": ev,
        }

    def handle_group_message(self, ev: dict, from_history: bool = False) -> None:
        msg = self._normalize(ev)
        gid = msg["group_id"]
        if not gid or not self._is_monitored(gid):
            return
        if not msg["msg_id"]:
            msg["msg_id"] = "auto-" + hashlib.sha1((gid + msg["text"] + str(msg["sent_at"])).encode("utf-8")).hexdigest()[:16]
        is_new = self.store.insert_message(msg)
        if not is_new:
            return
        for att in msg["attachments"]:
            att["msg_id"] = msg["msg_id"]
            att["group_id"] = gid
            self.store.add_attachment(att)
        if msg["kind"] in ("image", "file"):
            # 图片走 OCR、文件走 docx/pdf/txt/zip 正文解析（后台任务，不阻塞消息流）
            for att in msg["attachments"][:2]:
                self._spawn(self._process_attachment(att, msg, gid))
            return
        if msg["kind"] in ("record", "video", "forward"):
            return
        self.ingest_text(
            msg["text"],
            group_id=gid,
            sender_name=msg["sender_name"],
            msg_id=msg["msg_id"],
            extra_links=msg["extra_links"],
            allow_llm=not from_history and self._allowed_kinds(gid) is None,
            message_ts=msg["sent_at"],
            sender_id=msg["sender_id"],
            allowed_kinds=self._allowed_kinds(gid),
        )

    def handle_private_message(self, ev: dict) -> None:
        """班委/发布人私聊通知也采集（白名单）。"""
        sender_id = str(ev.get("user_id") or "")
        wl = [str(x) for x in (self.config["monitor"].get("private_whitelist") or [])]
        if not sender_id or sender_id not in wl:
            return
        message = ev.get("message")
        parts: list[str] = []
        if isinstance(message, list):
            for seg in message:
                if isinstance(seg, dict) and seg.get("type") == "text":
                    parts.append(str((seg.get("data") or {}).get("text") or ""))
        else:
            parts.append(str(message or ev.get("raw_message") or ""))
        text = "".join(parts).strip()
        if len(text) < 6:
            return
        sender = ev.get("sender") or {}
        name = str(sender.get("card") or sender.get("nickname") or sender_id)
        raw_mid = str(ev.get("message_id") or hashlib.sha1((sender_id + text).encode("utf-8")).hexdigest()[:12])
        msg_id = "priv-" + raw_mid
        gid = "private_" + sender_id
        msg = {
            "msg_id": msg_id,
            "group_id": gid,
            "sender_id": sender_id,
            "sender_name": name,
            "sent_at": int(ev.get("time") or time.time()),
            "kind": "private",
            "text": text,
            "raw": ev,
        }
        if not self.store.insert_message(msg):
            return
        label = f"私聊·{name}"
        self.store.upsert_group(gid, label, 2, 1)
        self.ingest_text(
            text,
            group_id=gid,
            sender_name=name,
            msg_id=msg_id,
            allow_llm=True,
            message_ts=msg["sent_at"],
            sender_id=sender_id,
            source_label=label,
        )

    def handle_group_upload(self, ev: dict) -> None:
        gid = str(ev.get("group_id") or "")
        if not gid or not self._is_monitored(gid):
            return
        f = ev.get("file") or {}
        name = str(f.get("name") or "群文件")
        file_id = str(f.get("id") or f.get("file_id") or hashlib.sha1(name.encode("utf-8")).hexdigest()[:10])
        msg_id = f"upload-{gid}-{file_id}"
        msg = {
            "msg_id": msg_id,
            "group_id": gid,
            "sender_id": str(ev.get("user_id") or ""),
            "sender_name": "群文件",
            "sent_at": int(ev.get("time") or time.time()),
            "kind": "file",
            "text": f"[群文件] {name}",
            "raw": ev,
        }
        if self.store.insert_message(msg):
            att = {"msg_id": msg_id, "group_id": gid, "kind": "file", "name": name, "url": str(f.get("url") or ""), "size": int(f.get("size") or 0)}
            self.store.add_attachment(att)
            self._spawn(self._process_attachment(att, msg, gid))

    async def _download_bytes(self, url: str) -> bytes | None:
        import aiohttp

        timeout = aiohttp.ClientTimeout(total=25)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                return await resp.content.read(20 * 1024 * 1024 + 1)

    async def _process_attachment(self, att: dict, msg: dict, gid: str) -> None:
        """下载并解析附件/图片正文，把可读文字按通知重新抽取事项。"""
        name = str(att.get("name") or "attachment")
        ext = os.path.splitext(name)[1].lower()
        url = str(att.get("url") or "")
        if not url or ext not in attlib.SUPPORTED_EXTS:
            return
        is_image = ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
        if is_image and not attlib.ocr_available():
            return
        try:
            data = await self._download_bytes(url)
            if not data or len(data) > 20 * 1024 * 1024:
                return
            safe = re.sub(r"[^\w.\-\u4e00-\u9fff]", "_", name)[:80]
            path = self.config.downloads_dir / f"{hashlib.sha1((str(msg.get('msg_id') or '') + name).encode('utf-8')).hexdigest()[:8]}_{safe}"
            path.write_bytes(data)
            text = (await asyncio.to_thread(attlib.extract_text_from_file, path) or "").strip()
            if len(text) < 20:
                return
            if is_image and not ex.looks_like_notice(text):
                return
            self.ingest_text(
                text[:6000],
                group_id=gid,
                sender_name=msg.get("sender_name") or "附件",
                msg_id=str(msg.get("msg_id") or "") + "-att",
                allow_llm=False,
                message_ts=msg.get("sent_at"),
                sender_id=msg.get("sender_id") or "",
                source_label=self.store_group_name(gid),
                allowed_kinds=self._allowed_kinds(gid),
            )
        except Exception as exc:
            log.warning("解析附件失败 %s: %s", name, exc)

    # ------------------------------------------------------------------ 抽取
    def ingest_text(
        self,
        text: str,
        *,
        group_id: str,
        sender_name: str,
        msg_id: str,
        extra_links: list[str] | None = None,
        allow_llm: bool = True,
        source_label: str | None = None,
        message_ts: int | None = None,
        sender_id: str = "",
        allowed_kinds: set[str] | None = None,
    ) -> list[int]:
        """抽取一条文本并入库分流，返回新建事项 id 列表。"""
        now = datetime.now(self.tz)
        tz_name = self.config["timezone"]
        ref_now = datetime.fromtimestamp(message_ts, tz=self.tz) if message_ts else now
        items = ex.extract_items(
            text,
            now=ref_now,
            tz_name=tz_name,
            interests=self.profile.interests(),
            source_group=source_label or self.store_group_name(group_id),
            source_msg_id=msg_id,
            source_sender_id=sender_id,
            sender_name=sender_name,
            extra_links=extra_links,
            min_length=int(self.config["extraction"].get("min_text_length") or 6),
        )
        if allowed_kinds is not None:
            items = [it for it in items if it["kind"] in allowed_kinds]
        # 补历史时：超过 48 小时且没有「仍未过期截止时间」的旧消息不再生成待办
        now_ts = now.timestamp()
        if message_ts and message_ts < now_ts - 48 * 3600 and items:
            keep = []
            for it in items:
                dl = it.get("deadline")
                if not dl:
                    continue
                try:
                    if datetime.fromisoformat(dl).timestamp() >= now_ts - 24 * 3600:
                        keep.append(it)
                except ValueError:
                    continue
            items = keep
        created_ids: list[int] = []
        for it in items:
            item_id, created = self._store_and_route(it)
            if created:
                created_ids.append(item_id)
        if not items and allow_llm and self.llm.available() and len((text or "").strip()) >= 8 and ex.looks_like_notice(text):
            self._spawn(self._llm_ingest(text, group_id, sender_name, msg_id, extra_links, source_label, ref_now, tz_name, None, sender_id))
        elif items and allow_llm and self.llm.available():
            self._spawn(self._llm_ingest(text, group_id, sender_name, msg_id, extra_links, source_label, ref_now, tz_name, created_ids[0] if created_ids else None, sender_id))
        return created_ids

    def store_group_name(self, group_id: str) -> str:
        g = self.store.get_group(group_id)
        if g and g.get("group_name"):
            return str(g["group_name"])
        return str(group_id or "")

    def _auto_enabled(self, kind: str) -> bool:
        auto = self.config.data.get("auto") or {}
        if kind in auto:
            return bool(auto[kind])
        return self.profile.auto_enabled(kind)

    def _store_and_route(self, it: dict) -> tuple[int, bool]:
        kind = it["kind"]
        mode = it.get("mode") or "unknown"
        status = "awaiting_user"
        decision = None
        action_type: str | None = None
        ev_note = ""
        ev_verdict = None

        now = datetime.now(self.tz)
        expired = False
        if it.get("deadline"):
            try:
                dl = datetime.fromisoformat(it["deadline"])
                if dl.tzinfo is None:
                    dl = dl.replace(tzinfo=self.tz)
                if dl < now - timedelta(hours=24):
                    expired = True
            except ValueError:
                pass

        if expired:
            status, decision, action_type = "expired", None, None
        elif kind == "online_task":
            if self._auto_enabled("online_task"):
                status, decision, action_type = "auto_planned", "auto", "auto_register_and_complete"
        elif kind == "qualification":
            ev_text = (it.get("eligibility") or "") + "\n" + (it.get("raw_excerpt") or "")
            ev = evaluate_eligibility(ev_text, self.profile, datetime.now(self.tz))
            ev_verdict = ev["verdict"]
            ev_note = "；".join(ev["reasons"])[:400]
            if ev["verdict"] == "eligible" and self._auto_enabled("qualification"):
                status, decision, action_type = "auto_planned", "auto", "auto_apply"
        elif kind == "competition":
            if mode in ("online", "hybrid") and self._auto_enabled("competition"):
                status, decision, action_type = "auto_planned", "auto", "auto_register_and_complete"
        elif kind == "offline_event":
            # 线上/线上线下混合活动：线上部分自动处理（加群、报名入口、可写材料草稿）
            if mode in ("online", "hybrid") and self._auto_enabled("online_event"):
                status, decision, action_type = "auto_planned", "auto", "auto_register_and_complete"

        it["status"] = status
        it["decision"] = decision
        item_id, created = self.store.upsert_item(it)
        if ev_verdict is not None:
            self.store.set_item_eligibility(item_id, ev_verdict, ev_note)
            it["eligibility_verdict"] = ev_verdict
            it["eligibility_note"] = ev_note
        if expired:
            if created:
                log.info("过期事项 #%s [%s] %s 截止=%s（归档，不提醒）", item_id, kind, it["title"], it.get("deadline"))
            return item_id, created
        if it.get("deadline"):
            offsets = self.config["reminders"].get("offsets_hours") or [168, 72, 24, 2]
            self.store.schedule_reminders(item_id, it["deadline"], offsets)
            if it.get("benefits"):
                label = "到账核验：请核对收益是否到账（" + "、".join(it["benefits"][:4]) + "）"
                self.store.schedule_followup(item_id, it["deadline"], label, days=2)
        if kind == "offline_event" and it.get("event_time"):
            self.store.schedule_event_reminders(item_id, it["event_time"], (24, 2))
        if not created:
            return item_id, False

        log.info("新事项 #%s [%s/%s/%s] %s 截止=%s", item_id, kind, mode, status, it["title"], it.get("deadline"))
        if action_type:
            self.store.add_action(item_id, action_type, "queued", {"auto": decision == "auto"})
        # 只有自动接单的任务（线上学习/打卡/征文等）在创建时自动加群；比赛/活动等用户说「去N」后再加群
        join_on_create = action_type is not None
        added_join = False
        if join_on_create:
            for jg in it.get("join_groups") or []:
                if jg.get("group_id"):
                    self.store.add_action(item_id, "join_group", "queued", {"group_id": str(jg["group_id"]), "context": jg.get("context") or ""})
                    added_join = True
        if status == "auto_planned":
            body = self._deadline_line(it) + (f"｜{ev_note}" if ev_note else "")
            self._notify(f"已自动接单：{it['title']}", body or it.get("summary") or "", level="auto", item_id=item_id)
        else:
            # 所有需要你决定的新事项都按 important 处理：面板横幅 + 手机 QQ 私聊都提醒
            level = "important"
            body = self._deadline_line(it)
            if ev_note:
                body += f"｜资格核对：{ev_note}"
            self._notify(f"待你决定：{it['title']}", body or it.get("summary") or "", level=level, item_id=item_id)
        if action_type or added_join:
            self._spawn(self.execute_pending())
        return item_id, True

    def _deadline_line(self, it: dict) -> str:
        if not it.get("deadline"):
            return "未识别到明确截止时间，请查看原文"
        try:
            dl = datetime.fromisoformat(it["deadline"])
            return f"截止 {dl.strftime('%m月%d日 %H:%M')}（{it.get('deadline_text') or ''}）"
        except ValueError:
            return f"截止 {it['deadline']}"

    # ------------------------------------------------------------------ 明确提醒
    def _notify(self, title: str, body: str = "", level: str = "info", item_id: int | None = None) -> int:
        """写站内通知；达到推送级别的进入 QQ 私聊推送队列（离线保留、重连补发）。"""
        cfg = self.config.data.get("notify") or {}
        should_push = bool(
            cfg.get("qq_private")
            and level in (cfg.get("push_levels") or [])
            and (cfg.get("qq_targets") or [])
        )
        nid = self.store.add_notification(title, body, level, item_id, push_state="pending" if should_push else "none")
        if should_push:
            self._spawn(self.flush_pushes())
        return nid

    def _fmt_dt(self, iso: str | None) -> str:
        if not iso:
            return "未识别"
        try:
            return datetime.fromisoformat(iso).strftime("%Y年%m月%d日 %H:%M")
        except ValueError:
            return str(iso)

    def _remain_text(self, iso: str | None) -> str:
        if not iso:
            return ""
        try:
            dl = datetime.fromisoformat(iso)
            if dl.tzinfo is None:
                dl = dl.replace(tzinfo=self.tz)
            delta = dl - datetime.now(self.tz)
            secs = int(delta.total_seconds())
            if secs < 0:
                return "（已截止）"
            d, rem = divmod(secs, 86400)
            h, rem = divmod(rem, 3600)
            m = rem // 60
            if d > 0:
                return f"（还剩 {d} 天 {h} 小时）"
            if h > 0:
                return f"（还剩 {h} 小时 {m} 分钟）"
            return f"（还剩 {m} 分钟）"
        except ValueError:
            return ""

    def _format_push_message(self, n: dict) -> str:
        """把通知格式化成结构清晰、可直接回复指令的卡片消息。"""
        level = n.get("level") or "info"
        title = n.get("title") or ""
        body = n.get("body") or ""
        item = self.store.get_item(n["item_id"]) if n.get("item_id") else None
        header = {"urgent": "【班级事务管家｜截止提醒】", "important": "【班级事务管家｜待你决定】", "auto": "【班级事务管家｜已自动接单】"}.get(level, "【班级事务管家】")
        if not item:
            if title.startswith("今日"):
                header = "【班级事务管家｜每日简报】"
            return f"{header}\n━━━━━━━━━━━━━━\n{title}\n{body}".strip()
        lines = [header, "━━━━━━━━━━━━━━"]
        if level == "urgent":
            label = title.split("：", 1)[0].replace("⏰", "").strip()
            if label:
                lines.append(f"提醒：{label}")
        elif not (title.startswith("待你决定：") or title.startswith("已自动接单：")):
            lines.append(f"通知：{title}")
        lines += [
            f"编号：#{item['id']}",
            f"类型：{ex.KIND_LABELS.get(item['kind'], item['kind'])} ｜ {MODE_LABELS.get(item.get('mode') or 'unknown', '待确认')}",
            f"事项：{item['title']}",
        ]
        if item.get("deadline"):
            lines.append("截止：" + self._fmt_dt(item["deadline"]) + self._remain_text(item["deadline"]))
        else:
            lines.append("截止：未识别到明确时间，请看原文")
        if item.get("benefits"):
            lines.append("收益：" + "、".join(item["benefits"]))
        if item.get("organizer"):
            lines.append("主办：" + str(item["organizer"]))
        jg = item.get("join_groups") or []
        if jg:
            gids = [str(x.get("group_id")) for x in jg if x.get("group_id")]
            if gids:
                lines.append("需加群：" + "、".join(gids) + "（回复「加群" + gids[0] + "」获取加群链接）")
            else:
                lines.append("需加群：" + str(jg[0].get("context") or "扫码进群（见原通知）")[:70])
        if item.get("eligibility_verdict"):
            v = {"eligible": "✅ 通过", "ineligible": "⛔ 不符", "unknown": "❔ 待确认"}.get(item["eligibility_verdict"], item["eligibility_verdict"])
            note = (item.get("eligibility_note") or "")[:70]
            lines.append(f"资格核对：{v}" + (f"（{note}）" if note else ""))
        summary = (item.get("summary") or "").replace("\n", " ").strip()
        if summary:
            lines.append("摘要：" + (summary[:100] + "…" if len(summary) > 100 else summary))
        if body and not (title.startswith("待你决定：") or title.startswith("已自动接单：")):
            lines.append("说明：" + str(body).replace("\n", " ")[:140])
        lines.append("━━━━━━━━━━━━━━")
        if level in ("urgent", "auto") or title.startswith("待你决定："):
            lines.append(f"回复指令：去{item['id']} / 不去{item['id']} / 详情{item['id']} / 菜单")
        else:
            lines.append(f"回复：详情{item['id']} / 菜单")
        return "\n".join(lines)

    async def flush_pushes(self) -> None:
        """把待推送通知通过 QQ 私聊发到自己手机；QQ 离线时保留 pending，重连后补发。"""
        if self._flushing:
            return
        if self.client is None or not self.client.state.get("connected"):
            # QQ 离线兜底：把待推送通知改发到 QQ 邮箱（手机可收邮件）
            await self._flush_email_fallback()
            return
        self._flushing = True
        try:
            cfg = self.config.data.get("notify") or {}
            if not cfg.get("qq_private"):
                return
            targets = cfg.get("qq_targets") or []
            if not targets:
                return
            for n in self.store.pending_push_notifications(limit=20):
                # 离线超过 24 小时的陈旧提醒不再补发，避免上线瞬间刷屏
                try:
                    ts = datetime.fromisoformat(n["ts"])
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    if (datetime.now(timezone.utc) - ts).total_seconds() > 86400:
                        self.store.mark_push_state(n["id"], "expired")
                        continue
                except (TypeError, ValueError):
                    pass
                text = self._format_push_message(n)
                ok = True
                for target in targets:
                    try:
                        uid: Any = int(target) if str(target).isdigit() else target
                        await self.client.call("send_private_msg", {"user_id": uid, "message": text, "auto_escape": True})
                    except Exception as exc:
                        log.warning("QQ 私聊推送失败（保留待重试） -> %s: %s", target, exc)
                        ok = False
                        break
                if ok:
                    self.store.mark_push_state(n["id"], "sent")
                    log.info("已推送 QQ 私聊提醒 -> %s: %s", ",".join(map(str, targets)), n.get("title"))
                else:
                    break
        finally:
            self._flushing = False

    async def _flush_email_fallback(self) -> None:
        smtp = self.config.data.get("smtp") or {}
        cfg = self.config.data.get("notify") or {}
        if not smtp.get("enabled") or not smtp.get("username") or not cfg.get("qq_private"):
            return
        auth = self.config.smtp_auth_code()
        if not auth:
            return
        self._flushing = True
        try:
            for n in self.store.pending_push_notifications(limit=10):
                try:
                    ts = datetime.fromisoformat(n["ts"])
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    if (datetime.now(timezone.utc) - ts).total_seconds() > 86400:
                        self.store.mark_push_state(n["id"], "expired")
                        continue
                except (TypeError, ValueError):
                    pass
                subject = f"【班级事务管家·离线提醒】{n.get('title') or ''}"
                body = self._format_push_message(n) + "\n\n（QQ 离线，本提醒由邮箱备用通道发送）"
                try:
                    await asyncio.to_thread(self._send_email_sync, smtp, auth, [smtp["username"]], {"title": subject, "summary": body}, body, None)
                except Exception as exc:
                    log.warning("邮箱备用通道发送失败: %s", exc)
                    break
                self.store.mark_push_state(n["id"], "sent_email")
                log.info("QQ 离线，已改用邮箱提醒 -> %s: %s", smtp["username"], n.get("title"))
        finally:
            self._flushing = False

    async def _llm_ingest(self, text, group_id, sender_name, msg_id, extra_links, source_label, now, tz_name, existing_id, sender_id="") -> None:
        try:
            llm_items = await self.llm.extract(text, now=now, tz_name=tz_name)
        except Exception as exc:
            log.warning("LLM 抽取异常: %s", exc)
            return
        if not llm_items:
            return
        self.runtime["last_llm_at"] = time.time()
        if existing_id:
            # 只做字段增强，不新建重复事项
            item = self.store.get_item(existing_id)
            if not item:
                return
            llm = llm_items[0]
            changes: dict[str, Any] = {}
            for f in ("summary", "organizer", "eligibility", "event_time"):
                if llm.get(f) and not item.get(f):
                    changes[f] = llm[f]
            if llm.get("deadline") and not item.get("deadline"):
                changes["deadline"] = llm["deadline"]
                changes["deadline_text"] = llm.get("deadline_text")
            if llm.get("benefits") and not item.get("benefits"):
                changes["benefits"] = llm["benefits"]
            if llm.get("links"):
                merged = list(dict.fromkeys(list(item.get("links") or []) + list(llm["links"])))
                changes["links"] = merged
            if changes:
                self.store.enrich_item(existing_id, changes)
                if changes.get("deadline"):
                    self.store.schedule_reminders(existing_id, changes["deadline"], self.config["reminders"].get("offsets_hours") or [168, 72, 24, 2])
                self.store.add_action(existing_id, "llm_enrich", "done", changes, "LLM 补充字段")
            return
        for llm in llm_items:
            llm["source_group"] = source_label or self.store_group_name(group_id)
            llm["source_msg_id"] = msg_id
            llm["source_sender_id"] = sender_id
            llm["sender_name"] = sender_name
            if extra_links:
                llm["links"] = list(dict.fromkeys(list(llm.get("links") or []) + list(extra_links)))
            if not llm.get("deadline") and llm.get("event_time"):
                llm["deadline"] = None
            llm["priority"] = ex.compute_priority(llm["kind"], llm.get("benefits") or [], llm.get("deadline"), 0, now)
            self._store_and_route(llm)

    # ------------------------------------------------------------------ 决策
    def decide(self, item_id: int, decision: str) -> dict | None:
        if decision not in ("go", "skip"):
            raise ValueError("decision 只能是 go 或 skip")
        item = self.store.get_item(item_id)
        if not item:
            return None
        if item["status"] in ("skipped",):
            if decision == "skip":
                return item
        self.store.mark_item_notifications_read(item_id)
        if decision == "skip":
            self.store.set_item_decision(item_id, "skipped", "skip")
            self.store.add_action(item_id, "user_skip", "done", {}, "用户选择不参加")
            return self.store.get_item(item_id)

        kind = item["kind"]
        self.store.set_item_decision(item_id, "user_go", "go")
        if kind == "offline_event":
            self.store.add_action(item_id, "record_schedule", "done", {}, "已记录：你决定参加线下活动，请按时到场")
        elif kind == "competition":
            self.store.add_action(item_id, "register_competition", "queued", {"source": "user_go"}, None)
            self._spawn(self.execute_pending())
        elif kind == "qualification":
            self.store.add_action(item_id, "apply_qualification", "queued", {"source": "user_go"}, None)
            self._spawn(self.execute_pending())
        elif kind == "online_task":
            self.store.add_action(item_id, "auto_register_and_complete", "queued", {"source": "user_go"}, None)
            self._spawn(self.execute_pending())
        elif kind == "admin":
            if WRITING_HINT_RE.search((item.get("title") or "") + " " + (item.get("raw_excerpt") or "")):
                # 课程作业/报告/计划书等写作类教务任务：先生成草稿，等用户确认后再发送/提交
                self.store.add_action(item_id, "prepare_document", "queued", {"source": "user_go"}, None)
                self._spawn(self.execute_pending())
            else:
                self.store.add_action(item_id, "handle_admin", "done", {}, "已确认，按通知要求办理")
        else:
            self.store.add_action(item_id, "user_ack", "done", {}, "已确认")
        if [jg for jg in (item.get("join_groups") or []) if jg.get("group_id")]:
            for jg in item.get("join_groups") or []:
                if jg.get("group_id"):
                    self.store.add_action(item_id, "join_group", "queued", {"group_id": str(jg["group_id"]), "context": jg.get("context") or ""})
            self._spawn(self.execute_pending())
        return self.store.get_item(item_id)

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._bg_tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                log.error("后台任务异常: %s", exc, exc_info=exc)

        task.add_done_callback(_done)
        return task

    # ------------------------------------------------------------------ 执行器
    async def execute_pending(self) -> None:
        """处理 queued 动作。M1 只准备材料/草稿并诚实标记 awaiting_confirmation，不伪造提交成功。"""
        for row in self.store.list_actions(("queued",)):
            action_id = row["id"]
            item = self.store.get_item(row["item_id"])
            if not item:
                self.store.update_action(action_id, "failed", "关联事项不存在")
                continue
            self.store.update_action(action_id, "running")
            try:
                status, result, evidence = await self._run_action(item, row)
            except Exception as exc:
                log.exception("动作执行异常 action=%s", action_id)
                status, result, evidence = "failed", f"执行异常：{exc}", None
            self.store.update_action(action_id, status, result, evidence)
            if status == "done":
                if row["type"] == "join_group":
                    log.info("加群动作完成：%s", result)
                else:
                    self.store.set_item_decision(item["id"], "done")
                    self._notify(f"已完成：{item['title']}", result or "", level="auto", item_id=item["id"])
            elif status == "awaiting_confirmation":
                if row["type"] == "join_group":
                    gid = str((row.get("payload") or {}).get("group_id") or "")
                    self._notify(f"请加入 QQ 群：{gid}", result or "", level="important", item_id=item["id"])
                elif evidence:
                    self._notify(
                        f"草稿已生成：{item['title']}",
                        f"回复「草稿{item['id']}」查看；核对后回复「确认{item['id']}」提交，或「重写{item['id']}」重新生成。",
                        level="important",
                        item_id=item["id"],
                    )
                else:
                    self._notify(f"待你到平台确认：{item['title']}", result or "", level="important", item_id=item["id"])
            elif status == "failed":
                self._notify(f"自动处理失败：{item['title']}", result or "", level="urgent", item_id=item["id"])

    async def _run_action(self, item: dict, action: dict) -> tuple[str, str, str | None]:
        kind = item["kind"]
        atype = action["type"]
        if atype == "join_group":
            gid = str((action.get("payload") or {}).get("group_id") or "")
            if not gid:
                return ("manual_required", "未识别到群号，需扫码进群（见原通知图片/二维码）", None)
            already, link = await self._join_group_info(gid)
            if already:
                return ("done", f"已在群 {gid} 中", None)
            if link:
                return ("awaiting_confirmation", f"请加入 QQ 群 {gid}（点击链接或在 QQ 搜索群号申请；加入后系统会自动确认）：{link}", None)
            return ("awaiting_confirmation", f"请手动加入 QQ 群 {gid}（QQ 搜索群号申请加入；加入后系统会自动确认）", None)
        draft_path = None
        task_text = (item.get("title") or "") + " " + (item.get("raw_excerpt") or "")
        is_writing = bool(WRITING_HINT_RE.search(task_text))
        if self.llm.available() and is_writing and kind in ("online_task", "qualification", "competition", "offline_event", "admin") and atype in ("auto_register_and_complete", "auto_apply", "apply_qualification", "register_competition", "prepare_document"):
            try:
                draft_path = await self._generate_document(item)
            except Exception as exc:
                log.warning("生成文稿失败: %s", exc)
        if draft_path:
            return (
                "awaiting_confirmation",
                "已生成文稿草稿并保存；回复「草稿N」查看，核对后回复「确认N」提交（邮件或发给发布人），或「重写N」重新生成。",
                draft_path,
            )
        if kind == "online_task":
            return ("awaiting_confirmation", "未能自动提交：需要登录外部平台或未配置 LLM 生成文稿。请在原通知链接完成。", None)
        if kind == "qualification":
            return ("awaiting_confirmation", "未能自动提交：资格材料需要登录外部平台填写，请按原通知申报。", None)
        if kind == "competition":
            return ("awaiting_confirmation", "报名需要登录赛事平台/填写报名表，请在原通知链接完成；系统已设截止提醒。", None)
        if kind == "offline_event":
            if item.get("mode") == "hybrid":
                return ("awaiting_confirmation", "线上部分已自动处理（已加群/已备材料）；线下到场部分需要你本人参加，请查看原文的时间地点。", None)
            return ("awaiting_confirmation", "线上活动需要登录对应平台参与（会议号/直播链接等），请按原通知参加；系统已设截止提醒。", None)
        return ("awaiting_confirmation", "需要你在外部平台确认办理。", None)

    async def _join_group_info(self, gid: str) -> tuple[bool, str | None]:
        """返回 (是否已在群, 群分享链接)。"""
        if self.client is None:
            return False, None
        already = False
        try:
            groups = await self.client.call("get_group_list")
            if isinstance(groups, list):
                already = any(str(g.get("group_id")) == str(gid) for g in groups if isinstance(g, dict))
        except Exception as exc:
            log.warning("查询群列表失败: %s", exc)
        if already:
            return True, None
        link = None
        try:
            data = await self.client.call("get_group_share_link", {"group_id": gid, "need_short_url": True})
            if isinstance(data, dict):
                link = str(data.get("url") or "") or None
        except Exception as exc:
            log.info("获取群分享链接失败 %s: %s", gid, exc)
        return False, link

    async def check_join_actions(self) -> None:
        """轮询等待中的加群动作：检测到已入群就回填完成并通知。"""
        if self.client is None or not self.client.state.get("connected"):
            return
        pending = [
            a for a in self.store.list_actions(("awaiting_confirmation",))
            if a["type"] == "join_group" and str((a.get("payload") or {}).get("group_id") or "")
        ]
        if not pending:
            return
        try:
            groups = await self.client.call("get_group_list")
        except Exception:
            return
        member = {str(g.get("group_id")) for g in (groups or []) if isinstance(g, dict)}
        for a in pending:
            gid = str((a.get("payload") or {}).get("group_id"))
            if gid in member:
                self.store.update_action(a["id"], "done", f"已加入群 {gid}", None)
                item = self.store.get_item(a["item_id"])
                self._notify("已加入群聊", f"QQ 群 {gid} 已加入成功" + (f"｜事项：{item['title']}" if item else ""), level="auto", item_id=a["item_id"])
                log.info("检测到已加入 QQ 群 %s，动作 #%s 完成", gid, a["id"])

    async def _submit_after_confirm(self, item: dict, action: dict) -> str:
        """用户回复「确认N」后：有邮箱则通过 SMTP 发送草稿，否则给出平台手动提交指引。"""
        draft_path = action.get("evidence_path")
        body = ""
        if draft_path and Path(draft_path).exists():
            body = Path(draft_path).read_text(encoding="utf-8", errors="ignore")
        emails: list[str] = []
        haystack = " ".join(str(item.get(k) or "") for k in ("raw_excerpt", "summary", "title"))
        for m in re.finditer(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", haystack):
            if m.group(0) not in emails:
                emails.append(m.group(0))
        nid = item["id"]
        if emails:
            smtp = self.config.data.get("smtp") or {}
            env_name = smtp.get("auth_code_env") or "QQ_EMAIL_AUTH_CODE"
            auth = self.config.smtp_auth_code()
            if not smtp.get("enabled") or not smtp.get("username") or not auth:
                msg = (
                    f"草稿已确认。收件邮箱：{', '.join(emails)}。\n"
                    f"还差发件邮箱配置：请在 config.yaml 的 smtp 段填写 username、enabled: true，并设置环境变量 {env_name}（QQ邮箱授权码，不是QQ密码）；然后回复「确认{nid}」重试发送。"
                )
                self.store.update_action(action["id"], "awaiting_confirmation", msg, draft_path)
                return "【班级事务管家｜提交提示】\n━━━━━━━━━━━━━━\n" + msg
            try:
                await asyncio.to_thread(self._send_email_sync, smtp, auth, emails, item, body, draft_path)
            except Exception as exc:
                msg = f"邮件发送失败：{exc}。请检查 SMTP 配置后回复「确认{nid}」重试。"
                self.store.update_action(action["id"], "awaiting_confirmation", msg, draft_path)
                return "【班级事务管家｜提交失败】\n━━━━━━━━━━━━━━\n" + msg
            self.store.update_action(action["id"], "done", f"邮件已发送至 {', '.join(emails)}", draft_path)
            self.store.set_item_decision(nid, "done")
            self._notify(f"已完成：{item['title']}", f"邮件已发送至 {', '.join(emails)}", level="auto", item_id=nid)
            return f"【班级事务管家｜已完成】\n━━━━━━━━━━━━━━\n✅ #{nid} 邮件已发送至：{', '.join(emails)}\n事项：{item['title']}"
        # 无投稿邮箱：通知要求“交给我/发给/交给/提交给”等，且能定位发布人 QQ → 生成 Word 并私聊代发给发布人
        recipient = str(item.get("source_sender_id") or "").strip()
        deliver_text = " ".join(str(item.get(k) or "") for k in ("raw_excerpt", "summary", "title"))
        if draft_path and recipient.isdigit() and DELIVER_HINT_RE.search(deliver_text):
            try:
                docx_path = await asyncio.to_thread(self._draft_to_docx, draft_path, item)
            except Exception as exc:
                msg = f"Word 文档生成失败：{exc}。草稿已保留在 {draft_path}"
                self.store.update_action(action["id"], "awaiting_confirmation", msg, draft_path)
                return "【班级事务管家｜提交失败】\n━━━━━━━━━━━━━━\n" + msg
            try:
                uid: Any = int(recipient)
                await self.client.call("upload_private_file", {"user_id": uid, "file": docx_path, "name": Path(docx_path).name})
            except Exception as exc:
                msg = (
                    f"Word 文档已生成，但发送给 {item.get('sender_name') or recipient}（QQ {recipient}）失败：{exc}。\n"
                    f"可能是对方不是好友或文件上传受限；文件保存在本机：{docx_path}，请手动发送。"
                )
                self.store.update_action(action["id"], "manual_required", msg, draft_path)
                return "【班级事务管家｜提交提示】\n━━━━━━━━━━━━━━\n" + msg
            self.store.update_action(action["id"], "done", f"Word 文档已发送给 {item.get('sender_name') or recipient}（QQ {recipient}）：{Path(docx_path).name}", draft_path)
            self.store.set_item_decision(nid, "done")
            self._notify(f"已完成：{item['title']}", f"Word 文档已私聊发送给 {item.get('sender_name') or ''}（QQ {recipient}）：{Path(docx_path).name}", level="auto", item_id=nid)
            return (
                f"【班级事务管家｜已完成】\n━━━━━━━━━━━━━━\n"
                f"✅ #{nid} 已将 Word 文档「{Path(docx_path).name}」私聊发送给 {item.get('sender_name') or ''}（QQ {recipient}）。"
            )
        links = item.get("links") or []
        msg = (
            "草稿已确认，但通知里没有识别到投稿邮箱，也没有识别到「交给我/发给/交给」等代发对象，当前没有该平台的自动填表适配器。\n"
            "请按原文链接或通知要求手动提交（草稿已保存在本机 data/drafts）。" + (f"\n链接：{links[0]}" if links else "")
        )
        self.store.update_action(action["id"], "manual_required", msg, draft_path)
        return "【班级事务管家｜提交提示】\n━━━━━━━━━━━━━━\n" + msg

    def _draft_to_docx(self, draft_path: str, item: dict) -> str:
        from docx import Document
        from docx.oxml.ns import qn
        from docx.shared import Pt

        doc = Document()
        style = doc.styles["Normal"]
        style.font.name = "宋体"
        style.font.size = Pt(12)
        try:
            style.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
        except Exception:
            pass
        text = Path(draft_path).read_text(encoding="utf-8", errors="ignore")
        for raw in text.splitlines():
            line = raw.rstrip()
            if not line.strip():
                continue
            if line.startswith("> "):
                continue
            if line.startswith("## "):
                doc.add_heading(line[3:].strip(), level=2)
            elif line.startswith("# "):
                doc.add_heading(line[2:].strip(), level=1)
            else:
                doc.add_paragraph(line)
        out = Path(draft_path).with_name(self._docx_filename(item))
        doc.save(str(out))
        return str(out)

    def _fill_template(self, tmpl: str, item: dict) -> str:
        data = self.profile.data
        contact = data.get("contact") or {}
        mapping = {
            "学院": data.get("college") or "", "姓名": data.get("name") or "", "学号": data.get("student_id") or "",
            "班级": data.get("class_name") or "", "专业": data.get("major") or "", "电话": contact.get("phone") or "",
            "手机": contact.get("phone") or "", "邮箱": contact.get("email") or "", "QQ": contact.get("qq") or "",
        }
        out = tmpl or ""
        for label, val in mapping.items():
            out = out.replace(label, str(val))
        return re.sub(r"\s+", " ", out).strip(" ：:，,。")

    def _email_subject(self, item: dict, default: str) -> str:
        text = " ".join(str(item.get(k) or "") for k in ("raw_excerpt", "summary", "title"))
        m = re.search(r"邮件主题[^：:\n]{0,8}[：:]\s*([^\n。；]{2,80})", text)
        if m:
            filled = self._fill_template(m.group(1), item)
            if filled:
                return filled[:120]
        return default or item.get("title") or "班级事务提交"

    def _docx_filename(self, item: dict) -> str:
        text = " ".join(str(item.get(k) or "") for k in ("raw_excerpt", "summary", "title"))
        m = re.search(r"(?:文件)?命名(?:要求|格式|方式)?[^：:\n]{0,8}[：:为]\s*([^\n。；]{2,80})", text)
        if m:
            filled = self._fill_template(m.group(1), item)
            filled = re.sub(r'[\\/:*?"<>|]+', "_", filled).strip(" _")
            if filled:
                return (filled[:80] + ".docx")
        safe = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", item.get("title") or "draft")[:30] or "draft"
        return f"{item['id']:04d}_{safe}.docx"

    def _send_email_sync(self, smtp: dict, auth_code: str, emails: list[str], item: dict, body: str, draft_path: str | None) -> None:
        import smtplib
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["Subject"] = self._email_subject(item, item.get("title") or "班级事务提交")
        msg["From"] = f"{smtp.get('from_name') or '班级事务管家'} <{smtp['username']}>"
        msg["To"] = ", ".join(emails)
        msg.set_content(body or item.get("summary") or item.get("title") or "")
        if draft_path and Path(draft_path).exists():
            msg.add_attachment(Path(draft_path).read_bytes(), maintype="text", subtype="markdown", filename=Path(draft_path).name)
        with smtplib.SMTP_SSL(str(smtp.get("host") or "smtp.qq.com"), int(smtp.get("port") or 465), timeout=30) as s:
            s.login(str(smtp["username"]), auth_code)
            s.send_message(msg)

    async def _generate_document(self, item: dict) -> str | None:
        ext = self.config.data["extraction"]
        api_key = self.config.llm_api_key()
        if not api_key:
            return None
        url = str(ext.get("llm_base_url") or "").rstrip("/") + "/chat/completions"
        system = (
            "你是大学生的写作助手。根据班级通知要求撰写应提交的文稿/申请材料草稿，使用第一人称，内容真实、具体、积极。"
            "严格禁止：不得编造证书、成绩、获奖、项目细节或经历；不得声称已完成报名、提交、盖章、报送、登录、上传、缴费等任何动作，"
            "只能写成“拟/计划/将/待完成”；所有缺失的个人事实、项目事实、时间地点一律用【请补充：…】标出。"
            "涉及通知要求的材料清单、步骤、格式只做客观复述并标注为待办。直接输出正文，不要解释过程。"
        )
        user = (
            f"通知原文：\n{item.get('raw_excerpt') or item.get('summary') or ''}\n\n"
            f"个人档案要点：{json.dumps({k: self.profile.get(k) for k in ('name','major','grade','degree','political_status','interests','skills','awards')}, ensure_ascii=False)}"
        )
        payload = {"model": ext.get("llm_model") or "deepseek-chat", "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], "temperature": 0.5}
        import httpx

        async with httpx.AsyncClient(timeout=float(ext.get("llm_timeout_sec") or 45)) as client:
            resp = await client.post(url, headers={"Authorization": f"Bearer {api_key}"}, json=payload)
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"].strip()
        safe_title = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", item["title"])[:30] or "draft"
        path = self.config.data_dir / "drafts" / f"{item['id']:04d}_{safe_title}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {item['title']}\n\n> 自动生成草稿，提交前请核对并补充【请补充】处。\n\n{text}\n", encoding="utf-8")
        return str(path)

    # ------------------------------------------------------------------ 提醒
    def check_reminders(self) -> int:
        now_iso = datetime.now(self.tz).isoformat(timespec="seconds")
        sent = 0
        for rem in self.store.due_reminders(now_iso):
            item = self.store.get_item(rem["item_id"])
            self.store.mark_reminder_sent(rem["id"])
            if not item:
                continue
            label = rem.get("label") or ""
            is_event = label.startswith("活动开始前")
            if is_event:
                if item["status"] in ("skipped", "done", "info", "archived", "expired"):
                    continue
                ts = item.get("event_time") or ""
                try:
                    ts_disp = datetime.fromisoformat(ts).strftime("%m月%d日 %H:%M")
                except ValueError:
                    ts_disp = ts
                body = f"活动时间 {ts_disp}｜{item.get('summary') or ''}"[:300]
            else:
                if item["status"] in ACTIVE_STATUSES_EXCLUDED_FROM_REMINDER or item["status"] == "user_go":
                    continue
                dl = item.get("deadline") or ""
                try:
                    dl_disp = datetime.fromisoformat(dl).strftime("%m月%d日 %H:%M")
                except ValueError:
                    dl_disp = dl
                body = f"截止时间 {dl_disp}｜{item.get('summary') or ''}"[:300]
            title = f"⏰ {label}：{item['title']}"
            self._notify(title, body, level="urgent", item_id=item["id"])
            sent += 1
        return sent

    # ------------------------------------------------------------------ 补历史
    async def catch_up(self) -> None:
        if self._catching_up or self.client is None or not self.client.state.get("connected"):
            return
        self._catching_up = True
        try:
            cfg_ids = [str(x) for x in self.config["monitor"].get("group_ids") or []]
            groups = self.store.list_groups(monitored_only=True)
            gids = [str(g["group_id"]) for g in groups] or cfg_ids
            limit = int(self.config["onebot"].get("history_limit") or 200)
            for gid in gids:
                await self._catch_up_group(gid, limit)
            self.runtime["last_catchup"] = time.time()
        finally:
            self._catching_up = False

    async def _catch_up_group(self, gid: str, limit: int) -> None:
        gid_param: Any = int(gid) if gid.isdigit() else gid
        try:
            data = await self.client.call("get_group_msg_history", {"group_id": gid_param, "count": limit})
            msgs = data.get("messages") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            n = 0
            for m in msgs or []:
                if not isinstance(m, dict):
                    continue
                ev = {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": m.get("group_id") or gid_param,
                    "message_id": m.get("message_id"),
                    "user_id": m.get("user_id") or m.get("sender", {}).get("user_id"),
                    "sender": m.get("sender") or {},
                    "time": m.get("time"),
                    "message": m.get("message"),
                    "raw_message": m.get("raw_message"),
                }
                self.handle_group_message(ev, from_history=True)
                n += 1
            log.info("补历史 %s：%d 条", gid, n)
        except Exception as exc:
            log.warning("补历史消息失败 %s: %s", gid, exc)
        try:
            notices = await self.client.call("get_group_notice", {"group_id": gid_param})
            if isinstance(notices, list):
                for notice in notices:
                    if not isinstance(notice, dict):
                        continue
                    content = str(notice.get("content") or "").strip()
                    nid = str(notice.get("notice_id") or hashlib.sha1(content.encode("utf-8")).hexdigest()[:10])
                    msg_id = f"notice-{gid}-{nid}"
                    sent_at = int(notice.get("publish_time") or notice.get("time") or time.time())
                    msg = {
                        "msg_id": msg_id,
                        "group_id": gid,
                        "sender_id": str(notice.get("publisher_id") or ""),
                        "sender_name": "群公告",
                        "sent_at": sent_at,
                        "kind": "notice",
                        "text": content,
                        "raw": notice,
                    }
                    if self.store.insert_message(msg):
                        self.ingest_text(content, group_id=gid, sender_name="群公告", msg_id=msg_id, allow_llm=False)
        except Exception as exc:
            log.info("拉群公告失败（可忽略） %s: %s", gid, exc)
        self.store.mark_group_synced(gid)

    # ------------------------------------------------------------------ 后台
    def _maybe_backup(self) -> None:
        try:
            today = datetime.now(self.tz).strftime("%Y%m%d")
            bdir = self.config.data_dir / "backups"
            bdir.mkdir(parents=True, exist_ok=True)
            dest = bdir / f"qq_assistant_{today}.db"
            if not dest.exists():
                import shutil
                import sqlite3

                with sqlite3.connect(str(dest)) as d:
                    self.store.conn.backup(d)
                root_dir = self.config.path.parent if self.config.path else Path.cwd()
                for name in ("profile.yaml", "config.yaml"):
                    src = root_dir / name
                    if src.exists():
                        shutil.copy2(src, bdir / f"{today}_{name}")
                cutoff = datetime.now(self.tz).timestamp() - 14 * 86400
                for f in bdir.iterdir():
                    if f.is_file() and f.stat().st_mtime < cutoff:
                        f.unlink(missing_ok=True)
                log.info("每日备份完成：%s", dest)
        except Exception as exc:
            log.warning("每日备份失败: %s", exc)

    def _maybe_daily_digest(self) -> None:
        now = datetime.now(self.tz)
        today = now.strftime("%Y%m%d")
        if now.hour < 8 or self.store.meta_get("last_digest_date") == today:
            return
        items = [it for it in self.store.list_items(limit=300) if it["status"] in ("awaiting_user", "auto_planned", "user_go")]
        self.store.meta_set("last_digest_date", today)
        if not items:
            return
        lines = []
        for it in items[:12]:
            dl = ""
            if it.get("deadline"):
                try:
                    dl = "｜截止 " + datetime.fromisoformat(it["deadline"]).strftime("%m-%d %H:%M")
                except ValueError:
                    dl = ""
            st = {"awaiting_user": "待决定", "auto_planned": "自动处理中", "user_go": "已确认"}.get(it["status"], it["status"])
            lines.append(f"#{it['id']} {it['title']}{dl}｜{st}")
        self._notify(f"今日班级事务简报（{now.strftime('%m月%d日')}）", "\n".join(lines), level="important")

    def _check_qq_plugin_guard(self) -> None:
        today = datetime.now(self.tz).strftime("%Y%m%d")
        if self.store.meta_get("last_plugin_check") == today:
            return
        self.store.meta_set("last_plugin_check", today)
        try:
            p = Path(r"C:\Program Files\Tencent\QQNT\versions\9.9.31-49738\resources\app\package.json")
            if p.exists():
                txt = p.read_text(encoding="utf-8", errors="ignore")
                if "app_launcher/LiteLoader.js" not in txt:
                    self._notify("QQ 插件可能被更新覆盖", "检测到 QQ 9.9.31 的 package.json 已不含 LiteLoader 入口，协议端可能失效。请关闭 QQ 自动更新并告诉我重新注入。", level="urgent")
        except Exception:
            pass

    async def background_loops(self) -> None:
        interval = float(self.config["reminders"].get("check_interval_sec") or 60)
        catchup_interval = float(self.config["onebot"].get("catchup_interval_sec") or 900)
        last_catchup = 0.0
        while True:
            try:
                self._maybe_backup()
                self._maybe_daily_digest()
                self._check_qq_plugin_guard()
                self.check_reminders()
                await self.flush_pushes()
                await self.check_join_actions()
                if self.client is not None and self.client.state.get("connected") and time.monotonic() - last_catchup >= catchup_interval:
                    await self.catch_up()
                    last_catchup = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("后台循环异常")
            await asyncio.sleep(min(interval, 30))
