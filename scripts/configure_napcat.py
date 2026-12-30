"""写入 NapCat 的 OneBot11 正向 WebSocket 配置（只监听本机回环）。
用法: python scripts/configure_napcat.py <onebot11_<QQ>.json 路径> <token> [port]
"""
import json
import sys
from pathlib import Path

if len(sys.argv) < 3:
    raise SystemExit("用法: python configure_napcat.py <onebot11_<QQ>.json> <token> [port]")
cfg_path = Path(sys.argv[1])
token = sys.argv[2]
port = int(sys.argv[3]) if len(sys.argv) > 3 else 3001
if cfg_path.exists():
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
else:
    data = {"network": {"httpServers": [], "httpSseServers": [], "httpClients": [], "websocketServers": [], "websocketClients": [], "plugins": []},
            "musicSignUrl": "", "enableLocalFile2Url": False, "parseMultMsg": False, "imageDownloadProxy": "",
            "timeout": {"baseTimeout": 10000, "uploadSpeedKBps": 256, "downloadSpeedKBps": 256, "maxTimeout": 1800000}}
servers = data.setdefault("network", {}).setdefault("websocketServers", [])
entry = {"name": "qq-class-assistant", "enable": True, "host": "127.0.0.1", "port": port, "messagePostFormat": "array",
         "reportSelfMessage": True, "token": token, "enableForcePushEvent": True, "debug": False, "heartInterval": 30000}
servers[:] = [s for s in servers if s.get("name") != entry["name"]] + [entry]
cfg_path.parent.mkdir(parents=True, exist_ok=True)
cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
print("written", cfg_path)
