"""测试 QQ 邮箱 SMTP 登录并给自己发一封测试邮件（不打印授权码）。"""
import os
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import Config

cfg = Config.load()
smtp = cfg.data["smtp"]
code = cfg.smtp_auth_code()
print("smtp enabled:", smtp.get("enabled"), "| username:", smtp.get("username"), "| auth_code_present:", bool(code))
if not code:
    raise SystemExit("缺少授权码环境变量")
msg = EmailMessage()
msg["Subject"] = "【班级事务管家】邮箱提交通道测试"
msg["From"] = f"{smtp.get('from_name') or '班级事务管家'} <{smtp['username']}>"
msg["To"] = smtp["username"]
msg.set_content("这是班级事务管家通过 QQ 邮箱 SMTP 发出的测试邮件。\n收到这封邮件说明：你在 QQ 里回复「确认N」后，系统可以真实发送投稿邮件。")
with smtplib.SMTP_SSL(smtp["host"], int(smtp["port"]), timeout=30) as s:
    s.login(smtp["username"], code)
    s.send_message(msg)
print("SMTP_LOGIN_AND_SEND_OK")
