"""配置加载：config.yaml 与默认值深度合并，缺省值集中在 DEFAULT_CONFIG。"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config.yaml"

DEFAULT_CONFIG: dict[str, Any] = {
    "timezone": "Asia/Shanghai",
    "server": {"host": "127.0.0.1", "port": 8765},
    "onebot": {
        "ws_url": "ws://127.0.0.1:3001",
        "token": "",
        "history_limit": 200,
        "catchup_interval_sec": 900,
        "reconnect_sec": 5,
        "request_timeout_sec": 20,
    },
    "monitor": {
        # 空列表 = 监控账号加入的全部群；填写群号则只监控这些群
        "group_ids": [],
        # 含这些词的群名/群消息直接跳过（按群名过滤在采集前生效）
        "exclude_group_name_keywords": [],
    },
    "extraction": {
        "use_llm": "auto",
        "llm_base_url": "https://api.deepseek.com/v1",
        "llm_api_key_env": "DEEPSEEK_API_KEY",
        "llm_model": "deepseek-chat",
        "llm_timeout_sec": 45,
        "min_text_length": 6,
    },
    "auto": {
        "online_task": True,
        "qualification": True,
        "competition": False,
        "online_event": False,
    },
    "smtp": {
        "enabled": False,
        "host": "smtp.qq.com",
        "port": 465,
        "username": "",
        "auth_code_env": "QQ_EMAIL_AUTH_CODE",
        "from_name": "班级事务管家",
    },
    "reminders": {
        "offsets_hours": [168, 72, 24, 2],
        "check_interval_sec": 60,
    },
    # 明确提醒：通过 QQ 私聊推送到手机（发给自己的 QQ 号）
    "notify": {
        "qq_private": False,
        "qq_targets": [],
        "push_levels": ["urgent", "important", "auto"],
    },
    "data_dir": "data",
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


class Config:
    """字典式配置，属性访问常用分组。"""

    def __init__(self, data: dict[str, Any], path: Path | None = None):
        self.data = data
        self.path = path

    @classmethod
    def load(cls, path: str | os.PathLike | None = None) -> "Config":
        cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
        raw: dict[str, Any] = {}
        if cfg_path.exists():
            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        merged = _deep_merge(DEFAULT_CONFIG, raw)
        return cls(merged, cfg_path)

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    @property
    def data_dir(self) -> Path:
        p = Path(self.data["data_dir"])
        if not p.is_absolute():
            p = ROOT / p
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def db_path(self) -> Path:
        return self.data_dir / "qq_assistant.db"

    @property
    def log_dir(self) -> Path:
        p = self.data_dir / "logs"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def receipts_dir(self) -> Path:
        p = self.data_dir / "receipts"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def downloads_dir(self) -> Path:
        p = self.data_dir / "downloads"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def llm_api_key(self) -> str:
        ext = self.data.get("extraction", {})
        env_name = ext.get("llm_api_key_env") or "DEEPSEEK_API_KEY"
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
        # 复用本机 DSH 已保存的同名凭证（只读 refs.<ENV_NAME>，不落盘、不打印）
        try:
            cred = Path.home() / ".dsh" / ".credentials.yaml"
            if cred.exists():
                refs = ((yaml.safe_load(cred.read_text(encoding="utf-8")) or {}).get("refs") or {})
                v = refs.get(env_name)
                if isinstance(v, str) and v.strip().startswith("sk-"):
                    return v.strip()
        except Exception:
            pass
        return ""

    def llm_should_run(self) -> bool:
        ext = self.data.get("extraction", {})
        mode = ext.get("use_llm", "auto")
        if mode is False or str(mode).lower() in ("false", "off", "0"):
            return False
        if str(mode).lower() in ("true", "on", "1", "always"):
            return True
        return bool(self.llm_api_key())

    def smtp_auth_code(self) -> str:
        """SMTP 授权码：优先环境变量，其次本机 data/smtp_auth_code.txt。"""
        smtp = self.data.get("smtp") or {}
        env_name = smtp.get("auth_code_env") or "QQ_EMAIL_AUTH_CODE"
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
        try:
            p = self.data_dir / "smtp_auth_code.txt"
            if p.exists():
                return p.read_text(encoding="utf-8").strip()
        except Exception:
            pass
        return ""
