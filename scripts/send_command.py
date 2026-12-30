"""模拟用户在手机 QQ 里给管家发指令并打印回复。用法: python scripts/send_command.py 菜单"""
import asyncio
import json
import sys
from pathlib import Path

import aiohttp
import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_cfg():
    raw = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    ob = raw.get("onebot") or {}
    targets = (raw.get("notify") or {}).get("qq_targets") or []
    if not targets:
        raise SystemExit("config.yaml notify.qq_targets 未配置")
    return ob.get("ws_url", "ws://127.0.0.1:3001"), ob.get("token", ""), str(targets[0])


async def main():
    text = " ".join(sys.argv[1:]).strip() or "菜单"
    ws_url, token, target = load_cfg()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(ws_url, headers=headers) as ws:
            await ws.send_json({"action": "send_private_msg", "params": {"user_id": int(target), "message": text, "auto_escape": True}, "echo": "cmd-send"})
            loop = asyncio.get_running_loop()
            end = loop.time() + 15
            sent_id = None
            while loop.time() < end:
                try:
                    msg = await asyncio.wait_for(ws.receive(), timeout=max(0.1, end - loop.time()))
                except asyncio.TimeoutError:
                    break
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                data = json.loads(msg.data)
                if data.get("echo") == "cmd-send":
                    sent_id = (data.get("data") or {}).get("message_id")
                    continue
                if data.get("post_type") != "message_sent":
                    continue
                raw = data.get("raw_message") or ""
                if data.get("message_id") == sent_id:
                    continue
                if raw.startswith("【班级事务管家"):
                    print(raw)
                    return
            print("NO_REPLY")


if __name__ == "__main__":
    asyncio.run(main())
