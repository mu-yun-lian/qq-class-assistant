"""入口：python -m app.main [--check]。

启动本地 Web 面板 + OneBot 客户端 + 提醒/补历史后台循环。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler

from aiohttp import web

from .config import Config
from .db import Store, utc_now
from .onebot import OneBotClient
from .profile import Profile
from .service import AssistantService
from .web import create_app


def setup_logging(config: Config) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = RotatingFileHandler(config.log_dir / "assistant.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)


async def run(config: Config) -> None:
    setup_logging(config)
    log = logging.getLogger("app.main")
    store = Store(config.db_path)
    profile = Profile.load()
    service = AssistantService(config, store, profile)
    client = OneBotClient(config, service.handle_event)
    client.on_ready = service.on_ready
    service.client = client

    app = create_app(service)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    host = config["server"]["host"]
    port = int(config["server"]["port"])
    site = web.TCPSite(runner, host, port)
    await site.start()
    log.info("班级事务管家已启动，面板 http://%s:%s ，OneBot %s", host, port, config["onebot"]["ws_url"])
    store.meta_set("last_started_at", utc_now())

    bg = asyncio.create_task(service.background_loops())
    try:
        await client.run()
    finally:
        bg.cancel()
        try:
            await bg
        except (asyncio.CancelledError, Exception):
            pass
        await runner.cleanup()
        store.close()


def check(config: Config) -> int:
    store = Store(config.db_path)
    profile = Profile.load()
    stats = store.stats()
    comp = profile.completeness()
    print("配置: OK")
    print(f"数据库: {config.db_path}")
    print(f"事项 {stats['items']} 条 | 消息 {stats['messages']} 条 | 群 {stats['groups']} 个 | 待决定 {stats['awaiting_user']} | 自动处理 {stats['auto_planned']}")
    print(f"个人档案: 已填 {comp['filled']}/{comp['total']}，缺 {('、'.join(comp['missing']) or '无')}")
    print(f"LLM: {'已启用' if LLM_available(config) else '未配置 key，使用规则引擎'}")
    store.close()
    return 0


def LLM_available(config: Config) -> bool:
    return config.llm_should_run() and bool(config.llm_api_key())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QQ 班级事务管家")
    parser.add_argument("--check", action="store_true", help="只检查配置/数据库/档案并退出")
    parser.add_argument("--config", default=None, help="配置文件路径（默认 config.yaml）")
    args = parser.parse_args(argv)
    config = Config.load(args.config)
    if args.check:
        return check(config)
    try:
        asyncio.run(run(config))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
