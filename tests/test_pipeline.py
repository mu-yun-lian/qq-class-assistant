import asyncio
import copy
import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiohttp import WSMsgType, web

from app.config import DEFAULT_CONFIG, Config
from app.db import Store, utc_now
from app.onebot import OneBotClient
from app.profile import Profile
from app.service import AssistantService, parse_command

TZ = ZoneInfo("Asia/Shanghai")


def make_config(tmp: str) -> Config:
    cfg = Config(copy.deepcopy(DEFAULT_CONFIG))
    cfg.data["data_dir"] = tmp
    cfg.data["timezone"] = "Asia/Shanghai"
    cfg.data["extraction"]["use_llm"] = False  # 测试不访问外部 LLM
    return cfg


class IngestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(self.tmp.name)
        self.store = Store(self.cfg.db_path)
        self.store.upsert_group("888001", "25计科1班", 42, 1)
        self.profile = Profile.load()  # 默认空白档案
        self.service = AssistantService(self.cfg, self.store, self.profile)

    async def asyncTearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def test_online_task_auto_planned(self):
        ids = self.service.ingest_text(
            "关于开展线上诗词学习打卡活动的通知：请于12月31日前登录学习通完成诗词打卡，完成可获得第二课堂学分。",
            group_id="888001", sender_name="学习委员", msg_id="m1",
        )
        self.assertEqual(len(ids), 1)
        item = self.store.get_item(ids[0])
        self.assertEqual(item["kind"], "online_task")
        self.assertEqual(item["status"], "auto_planned")
        self.assertEqual(item["decision"], "auto")
        await asyncio.sleep(0.1)
        actions = self.store.actions_for_item(ids[0])
        self.assertTrue(actions)
        self.assertEqual(actions[0]["type"], "auto_register_and_complete")
        self.assertEqual(actions[0]["status"], "awaiting_confirmation")
        notes = self.store.list_notifications()
        self.assertTrue(any("已自动接单" in n["title"] for n in notes))

    async def test_offline_event_waits_for_user(self):
        ids = self.service.ingest_text(
            "【学术讲座】人工智能前沿讲座将于1月3日19:00在图书馆报告厅举行，请同学们积极参加。",
            group_id="888001", sender_name="班长", msg_id="m2",
        )
        item = self.store.get_item(ids[0])
        self.assertEqual(item["kind"], "offline_event")
        self.assertEqual(item["status"], "awaiting_user")
        self.assertIsNone(item["decision"])
        updated = self.service.decide(item["id"], "go")
        self.assertEqual(updated["status"], "user_go")
        self.assertEqual(updated["decision"], "go")
        self.assertTrue(any(a["type"] == "record_schedule" for a in self.store.actions_for_item(item["id"])))

    async def test_qualification_requires_profile(self):
        ids = self.service.ingest_text(
            "关于评选国家奖学金的通知：面向2025级本科生，成绩排名前10%，请于1月8日前提交申请表。",
            group_id="888001", sender_name="辅导员", msg_id="m3",
        )
        item = self.store.get_item(ids[0])
        self.assertEqual(item["kind"], "qualification")
        self.assertEqual(item["status"], "awaiting_user")
        self.assertEqual(item["eligibility_verdict"], "unknown")

    async def test_qualification_eligible_auto(self):
        self.service.profile = Profile({
            "name": "张三", "gender": "男", "grade": "2025", "degree": "本科", "political_status": "共青团员",
            "rank_percent": 5, "gpa": 3.8, "volunteer_hours": 40,
            "auto_submit": {"online_task": True, "qualification": True, "competition": False},
        })
        ids = self.service.ingest_text(
            "关于评选国家奖学金的通知：面向2025级本科生，成绩排名前10%，请于1月8日前提交申请表。",
            group_id="888001", sender_name="辅导员", msg_id="m4",
        )
        item = self.store.get_item(ids[0])
        self.assertEqual(item["eligibility_verdict"], "eligible", item.get("eligibility_note"))
        self.assertEqual(item["status"], "auto_planned")
        self.assertEqual(item["decision"], "auto")

    async def test_qualification_ineligible_stays(self):
        self.service.profile = Profile({"gender": "男", "auto_submit": {"qualification": True}})
        ids = self.service.ingest_text(
            "关于评选优秀女大学生标兵的通知：仅限女生，请于1月8日前提交申请表。",
            group_id="888001", sender_name="辅导员", msg_id="m5",
        )
        item = self.store.get_item(ids[0])
        self.assertEqual(item["eligibility_verdict"], "ineligible")
        self.assertEqual(item["status"], "awaiting_user")

    async def test_duplicate_message_not_duplicated(self):
        text = "2026年全国大学生数学建模竞赛报名通知：请于2027年1月10日前完成报名。"
        ev = {"post_type": "message", "message_type": "group", "group_id": 888001, "message_id": 9911, "user_id": 1,
              "sender": {"nickname": "学委"}, "time": int(time.time()), "message": [{"type": "text", "data": {"text": text}}]}
        self.service.handle_event(ev)
        self.service.handle_event(ev)
        items = self.store.list_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(self.store.stats()["messages"], 1)
        self.assertEqual(items[0]["kind"], "competition")
        self.assertEqual(items[0]["status"], "awaiting_user")

    async def test_reminder_generates_notification(self):
        ids = self.service.ingest_text(
            "【学术讲座】人工智能前沿讲座将于1月3日19:00在图书馆报告厅举行。",
            group_id="888001", sender_name="班长", msg_id="m6",
        )
        item_id = ids[0]
        past_due = (datetime.now(TZ) - timedelta(minutes=1)).isoformat(timespec="seconds")
        self.store.conn.execute(
            "INSERT INTO reminders(item_id, due_at, label, sent, created_at) VALUES(?,?,?,0,?)",
            (item_id, past_due, "截止前1小时", utc_now()),
        )
        self.store.conn.commit()
        sent = self.service.check_reminders()
        self.assertEqual(sent, 1)
        notes = self.store.list_notifications()
        self.assertTrue(any(n["level"] == "urgent" and "⏰" in n["title"] for n in notes))

    async def test_schedule_reminders_skips_past_offsets(self):
        deadline = (datetime.now(TZ) + timedelta(hours=3)).isoformat(timespec="seconds")
        n = self.store.schedule_reminders(999, deadline, [168, 72, 24, 2])
        self.assertEqual(n, 1)

    async def test_past_deadline_item_is_expired(self):
        ids = self.service.ingest_text(
            "关于评选国家奖学金的通知：面向全体本科生，请于2026年1月1日前提交申请表。",
            group_id="888001", sender_name="辅导员", msg_id="m7",
        )
        item = self.store.get_item(ids[0])
        self.assertEqual(item["status"], "expired")
        self.assertFalse(any(n.get("item_id") == item["id"] for n in self.store.list_notifications()))

    async def test_old_history_relative_date_uses_message_time(self):
        old_ts = int((datetime.now(TZ) - timedelta(days=21)).timestamp())
        ids = self.service.ingest_text(
            "关于举办职业规划大赛的通知：请于本周五前填好收集表并进群。",
            group_id="888001", sender_name="班长", msg_id="m8", message_ts=old_ts,
        )
        self.assertEqual(ids, [])

    async def test_attachment_only_message_ignored(self):
        ev = {"post_type": "message", "message_type": "group", "group_id": 888001, "message_id": 9912, "user_id": 1,
              "sender": {"nickname": "学委"}, "time": int(time.time()),
              "message": [{"type": "file", "data": {"name": "关于组织开展挑战杯竞赛校内选拔赛立项申报工作的预通知.pdf", "file_size": 1000}}]}
        self.service.handle_event(ev)
        self.assertEqual(self.store.list_items(), [])
        self.assertEqual(self.store.stats()["messages"], 1)
        row = self.store.conn.execute("SELECT COUNT(*) FROM attachments").fetchone()
        self.assertEqual(row[0], 1)

    async def test_online_task_with_group_creates_join_action(self):
        ids = self.service.ingest_text(
            "关于开展线上诗词学习打卡活动的通知：请于12月31日前登录学习通完成打卡，并加入活动QQ群：123456789 获取资料。完成可获得第二课堂学分。",
            group_id="888001", sender_name="学习委员", msg_id="m-join-1",
        )
        item_id = ids[0]
        item = self.store.get_item(item_id)
        self.assertEqual(item["status"], "auto_planned")
        self.assertEqual(item["join_groups"][0]["group_id"], "123456789")
        await asyncio.sleep(0.15)
        types = [a["type"] for a in self.store.actions_for_item(item_id)]
        self.assertIn("join_group", types)
        self.assertIn("auto_register_and_complete", types)
        notes = [n for n in self.store.list_notifications() if n.get("item_id") == item_id]
        text = self.service._format_push_message(notes[0])
        self.assertIn("需加群：123456789", text)

    async def test_online_competition_with_group_waits_then_joins_after_go(self):
        ids = self.service.ingest_text(
            "关于举办线上人工智能创新大赛的通知：请于2027年1月10日前报名，参赛同学请加入比赛QQ群：987654321 获取赛题。",
            group_id="888001", sender_name="班长", msg_id="m-join-2",
        )
        item_id = ids[0]
        item = self.store.get_item(item_id)
        self.assertEqual(item["kind"], "competition")
        self.assertEqual(item["mode"], "online")
        self.assertEqual(item["status"], "awaiting_user")
        self.assertEqual(item["join_groups"][0]["group_id"], "987654321")
        self.assertEqual(self.store.actions_for_item(item_id), [])
        self.service.decide(item_id, "go")
        await asyncio.sleep(0.2)
        types = [a["type"] for a in self.store.actions_for_item(item_id)]
        self.assertIn("join_group", types)
        self.assertIn("register_competition", types)

    async def test_hybrid_event_waits_for_confirmation(self):
        ids = self.service.ingest_text(
            "关于举办人工智能前沿讲座的通知：1月3日19:00在图书馆报告厅举行，同时提供腾讯会议线上直播，线上线下同步进行，请于12月31日前报名。",
            group_id="888001", sender_name="班长", msg_id="m-hybrid-1",
        )
        item = self.store.get_item(ids[0])
        self.assertEqual(item["kind"], "offline_event")
        self.assertEqual(item["mode"], "hybrid")
        self.assertEqual(item["status"], "awaiting_user")

    async def test_admin_writing_task_go_creates_prepare_document_action(self):
        ids = self.service.ingest_text(
            "课程作业通知：请于12月31日前完成课程论文并交给我，逾期不候。",
            group_id="888001", sender_name="测试班委", msg_id="m-admin-doc", sender_id="12345678",
        )
        item_id = ids[0]
        item = self.store.get_item(item_id)
        self.assertEqual(item["kind"], "admin")
        self.assertEqual(item["source_sender_id"], "12345678")
        self.assertEqual(item["status"], "awaiting_user")
        self.service.decide(item_id, "go")
        await asyncio.sleep(0.2)
        types = [a["type"] for a in self.store.actions_for_item(item_id)]
        self.assertIn("prepare_document", types)


class OneBotWSTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.actions_seen: list[str] = []

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_connect_sync_and_receive_message(self):
        self.actions_seen = []
        server_ws_holder = {}

        async def ws_handler(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            server_ws_holder["ws"] = ws
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    break
                data = json.loads(msg.data)
                action = data.get("action")
                echo = data.get("echo")
                self.actions_seen.append((action, data.get("params") or {}))
                if action == "get_login_info":
                    payload = {"user_id": 1000000001, "nickname": "测试账号"}
                elif action == "get_group_list":
                    payload = [{"group_id": 888001, "group_name": "25计科1班", "member_count": 42}]
                elif action == "get_group_msg_history":
                    payload = {"messages": []}
                elif action == "get_group_notice":
                    payload = []
                elif action == "send_private_msg":
                    payload = {"message_id": 123456}
                else:
                    payload = None
                await ws.send_json({"status": "ok", "retcode": 0, "data": payload, "echo": echo})
                if action == "get_group_notice":
                    await ws.send_json({
                        "post_type": "message", "message_type": "group", "group_id": 888001, "message_id": 777001,
                        "user_id": 10001, "sender": {"user_id": 10001, "nickname": "学习委员"}, "time": int(time.time()),
                        "message": [{"type": "text", "data": {"text": "关于开展线上诗词学习打卡活动的通知：请于12月31日前登录学习通完成诗词打卡，完成可获得第二课堂学分。"}}],
                    })
            return ws

        app = web.Application()
        app.router.add_get("/ws", ws_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]

        cfg = make_config(self.tmp.name)
        cfg.data["onebot"]["ws_url"] = f"ws://127.0.0.1:{port}/ws"
        cfg.data["onebot"]["token"] = "test-token"
        cfg.data["notify"] = {"qq_private": True, "qq_targets": ["1000000001"], "push_levels": ["urgent", "important", "auto"]}
        store = Store(cfg.db_path)
        service = AssistantService(cfg, store, Profile.load())
        client = OneBotClient(cfg, service.handle_event)
        client.on_ready = service.on_ready
        service.client = client

        task = asyncio.create_task(client.run())
        try:
            deadline = time.monotonic() + 8
            items = []
            while time.monotonic() < deadline:
                items = store.list_items()
                pushed = any(a == "send_private_msg" for a, _ in self.actions_seen)
                if items and client.state.get("connected") and pushed:
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(client.state["connected"], client.state)
            self.assertEqual(client.state["self_id"], "1000000001")
            self.assertEqual(client.state["nickname"], "测试账号")
            self.assertEqual(len(items), 1, items)
            self.assertEqual(items[0]["kind"], "online_task")
            self.assertEqual(items[0]["status"], "auto_planned")
            groups = store.list_groups()
            self.assertEqual(groups[0]["group_name"], "25计科1班")
            # 群内只读：绝不调用群消息发送 API；只允许给自己发私聊提醒
            actions_only = [a for a, _ in self.actions_seen]
            self.assertNotIn("send_group_msg", actions_only)
            self.assertNotIn("send_msg", actions_only)
            self.assertTrue(all(a == "send_private_msg" or not a.startswith("send_") for a in actions_only), actions_only)
            self.assertIn("get_group_msg_history", actions_only)
            push_params = [p for a, p in self.actions_seen if a == "send_private_msg"]
            self.assertTrue(push_params, self.actions_seen)
            self.assertEqual(int(push_params[0]["user_id"]), 1000000001)
            self.assertIn("自动接单", push_params[0]["message"])
        finally:
            client.stop()
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            await runner.cleanup()
            store.close()


class FakeClient:
    def __init__(self):
        self.state = {"connected": True}
        self.calls: list[tuple[str, dict]] = []

    async def call(self, action, params=None, timeout=None):
        self.calls.append((action, params or {}))
        if action == "get_group_list":
            return []
        if action == "get_group_share_link":
            return {"url": "https://qm.qq.com/q/testlink"}
        return {"message_id": 1}


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(self.tmp.name)
        self.cfg.data["notify"]["qq_targets"] = ["1000000001"]
        self.store = Store(self.cfg.db_path)
        self.store.upsert_group("888001", "25级计算机1班班级群", 40, 1)
        self.service = AssistantService(self.cfg, self.store, Profile.load())
        self.fake = FakeClient()
        self.service.client = self.fake

    async def asyncTearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_parse_commands(self):
        self.assertEqual(parse_command("去4"), ("go", 4))
        self.assertEqual(parse_command("帮我报名 4"), ("go", 4))
        self.assertEqual(parse_command("管家 去#4"), ("go", 4))
        self.assertEqual(parse_command("#4 去"), ("go", 4))
        self.assertEqual(parse_command("不去4"), ("skip", 4))
        self.assertEqual(parse_command("忽略 #4"), ("skip", 4))
        self.assertEqual(parse_command("详情4"), ("detail", 4))
        self.assertEqual(parse_command("查看 4"), ("detail", 4))
        self.assertEqual(parse_command("菜单"), ("menu", None))
        self.assertEqual(parse_command("状态"), ("status", None))
        self.assertEqual(parse_command("帮助"), ("help", None))
        self.assertEqual(parse_command("加群123456789"), ("join_group", 123456789))
        self.assertEqual(parse_command("管家 加群 123456789"), ("join_group", 123456789))
        self.assertEqual(parse_command("确认4"), ("confirm", 4))
        self.assertEqual(parse_command("可以提交4"), ("confirm", 4))
        self.assertEqual(parse_command("草稿4"), ("draft", 4))
        self.assertEqual(parse_command("查看草稿 4"), ("draft", 4))
        self.assertEqual(parse_command("重写4"), ("rewrite", 4))
        self.assertIsNone(parse_command("今天天气不错"))
        self.assertIsNone(parse_command("【班级事务管家｜待办清单】\n#1 测试"))

    async def _new_item(self):
        ids = self.service.ingest_text(
            "【学术讲座】人工智能前沿讲座将于1月3日19:00在图书馆报告厅举行，请同学们积极参加。",
            group_id="888001", sender_name="班长", msg_id="cmd-1",
        )
        await asyncio.sleep(0.05)
        return ids[0]

    async def test_menu_lists_items(self):
        item_id = await self._new_item()
        await self.service._handle_command("menu", None)
        msg = self.fake.calls[-1][1]["message"]
        self.assertIn("待办清单", msg)
        self.assertIn(f"#{item_id}", msg)
        self.assertIn("人工智能前沿讲座", msg)

    async def test_detail_command(self):
        item_id = await self._new_item()
        await self.service._handle_command("detail", item_id)
        msg = self.fake.calls[-1][1]["message"]
        self.assertIn("事项详情", msg)
        self.assertIn("人工智能前沿讲座", msg)
        self.assertIn("截止：", msg)
        self.assertIn("图书馆报告厅", msg)

    async def test_go_and_skip_commands(self):
        item_id = await self._new_item()
        await self.service._handle_command("go", item_id)
        self.assertEqual(self.store.get_item(item_id)["status"], "user_go")
        self.assertIn("已执行", self.fake.calls[-1][1]["message"])
        await self.service._handle_command("skip", item_id)
        self.assertEqual(self.store.get_item(item_id)["status"], "skipped")
        self.assertIn("已忽略", self.fake.calls[-1][1]["message"])

    async def test_self_message_dispatch_and_loop_guard(self):
        item_id = await self._new_item()
        ev = {"post_type": "message_sent", "message_type": "private", "self_id": 1000000001, "user_id": 1000000001,
              "target_id": 1000000001, "message": [{"type": "text", "data": {"text": f"详情{item_id}"}}]}
        self.service.handle_self_message(ev)
        await asyncio.sleep(0.1)
        self.assertTrue(self.fake.calls)
        self.assertIn("事项详情", self.fake.calls[-1][1]["message"])
        before = len(self.fake.calls)
        own = {"post_type": "message_sent", "message_type": "private", "self_id": 1000000001, "user_id": 1000000001,
               "target_id": 1000000001, "message": [{"type": "text", "data": {"text": "【班级事务管家｜事项详情】\n去1"}}]}
        self.service.handle_self_message(own)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.fake.calls), before)

    async def test_push_message_is_structured(self):
        item_id = await self._new_item()
        notes = [n for n in self.store.list_notifications() if n.get("item_id") == item_id]
        self.assertTrue(notes)
        text = self.service._format_push_message(notes[0])
        self.assertIn("【班级事务管家｜待你决定】", text)
        self.assertIn("━━━━━━━━━━━━━━", text)
        self.assertIn(f"编号：#{item_id}", text)
        self.assertIn("类型：线下活动 ｜ 线下", text)
        self.assertIn("事项：", text)
        self.assertIn("截止：", text)
        self.assertIn(f"回复指令：去{item_id} / 不去{item_id} / 详情{item_id} / 菜单", text)

    async def test_join_group_command_returns_link(self):
        await self.service._handle_command("join_group", 123456789)
        msg = self.fake.calls[-1][1]["message"]
        self.assertIn("123456789", msg)
        self.assertIn("https://qm.qq.com/q/testlink", msg)
        self.assertIn("加群链接", msg)
        self.assertTrue(any(a == "get_group_share_link" for a, _ in self.fake.calls))

    async def test_draft_preview_and_confirm_requires_smtp(self):
        item_id = await self._new_item()
        draft = Path(self.tmp.name) / "draft.md"
        draft.write_text("# 测试草稿\n\n这是草稿正文，请核对。", encoding="utf-8")
        self.store._exec("UPDATE items SET raw_excerpt=? WHERE id=?", ("请将文稿发送至 tg@example.com，谢谢。", item_id))
        aid = self.store.add_action(item_id, "rewrite_draft", "awaiting_confirmation", {}, "draft")
        self.store.update_action(aid, "awaiting_confirmation", "draft", str(draft))
        await self.service._handle_command("draft", item_id)
        msg = self.fake.calls[-1][1]["message"]
        self.assertIn("草稿预览", msg)
        self.assertIn("这是草稿正文", msg)
        await self.service._handle_command("confirm", item_id)
        msg2 = self.fake.calls[-1][1]["message"]
        self.assertIn("tg@example.com", msg2)
        self.assertIn("授权码", msg2)
        self.assertIn("提交提示", msg2)

    async def test_confirm_without_draft_is_rejected(self):
        item_id = await self._new_item()
        await self.service._handle_command("confirm", item_id)
        self.assertIn("没有可确认的草稿", self.fake.calls[-1][1]["message"])

    async def test_confirm_sends_docx_to_sender(self):
        ids = self.service.ingest_text(
            "课程作业通知：请于12月31日前完成课程论文并交给我，逾期不候。",
            group_id="888001", sender_name="测试班委", msg_id="m-docx-1", sender_id="12345678",
        )
        item_id = ids[0]
        draft = Path(self.tmp.name) / "d.md"
        draft.write_text("# 草稿标题\n\n正文内容。", encoding="utf-8")
        aid = self.store.add_action(item_id, "prepare_document", "awaiting_confirmation", {}, "draft")
        self.store.update_action(aid, "awaiting_confirmation", "draft", str(draft))
        await self.service._handle_command("confirm", item_id)
        msg = self.fake.calls[-1][1]["message"]
        self.assertIn("已完成", msg)
        self.assertIn("Word 文档", msg)
        self.assertIn("测试班委", msg)
        uploads = [p for a, p in self.fake.calls if a == "upload_private_file"]
        self.assertTrue(uploads)
        self.assertEqual(uploads[0]["user_id"], 12345678)
        self.assertTrue(str(uploads[0]["file"]).endswith(".docx"))
        self.assertTrue(Path(uploads[0]["file"]).exists())
        self.assertEqual(self.store.get_item(item_id)["status"], "done")


if __name__ == "__main__":
    unittest.main()
