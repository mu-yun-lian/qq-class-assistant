# QQ 班级事务管家（公开版）

一个本地运行的 QQ 班级群事务助手：只读采集班级群通知，自动识别比赛、活动、线上学习任务、资格申请和教务事项，按截止时间提醒，并把可自动化的环节（加群、草稿、邮件、Word 文档、网页表单试填）做到位。

> 本项目不包含任何个人数据、账号、密码、授权码或聊天记录。使用前请自行准备 QQ 号、NapCat、个人档案和各项授权。

## 功能

- **只读采集**：通过 NapCat OneBot 11 正向 WebSocket 监听群消息/群文件/图片；按 `message_id` 去重；定时补历史；支持私聊白名单；不在群里发送任何消息。
- **消息解析**：规则 + 可选 LLM 抽取事项类型、标题、截止时间、活动时间、线上线下、主办方、材料、收益（学分/综测/志愿时长等）、链接、资格条件、加群群号；支持 docx / pdf / txt / zip 附件正文解析和图片 OCR（`rapidocr_onnxruntime`）。
- **分流策略**：线上学习/打卡/征文等轻量任务（`online_task`）与硬条件全部通过的资格申请自动接单；比赛、活动先进入「待你决定」，回复 `去N` 后才处理；纯线下活动只提醒。
- **提醒与交互**：结构化 QQ 卡片推送（编号、类型、事项、截止倒计时、收益、摘要、回复指令）；支持 `菜单 / 去N / 不去N / 详情N / 草稿N / 确认N / 重写N / 加群QQ号 / 状态 / 帮助 / 试填 URL`；截止前 7天/3天/24小时/2小时提醒，活动开始前 24/2 小时提醒，截止后 2 天收益到账核验提醒；每日简报；QQ 离线时邮箱备用提醒。
- **确认后提交**：
  - 通知有投稿邮箱 → 调用 QQ 邮箱 SMTP 发送草稿与附件；
  - 通知要求交给发布人且对方在好友列表 → 草稿转 Word（.docx）并私聊发给发布人；
  - 网页表单 → `试填 URL` 用已登录的持久化浏览器自动识别字段、用档案试填、截图，默认不提交。
- **其他**：个人档案资格初筛、加群链接与入群核验、每日自动备份、QQ 插件覆盖检测、本地 Web 面板（`http://127.0.0.1:8765`）、SQLite 存储。

## 目录结构

```
app/            核心：config/db/timeparse/extract/llm/profile/onebot/service/web/main/formfill/attachments
templates/      Web 面板
tests/          单元测试（unittest，不依赖真实 QQ）
scripts/        启动、自启、下载、表单、浏览器登录等工具
config.example.yaml / profile.example.yaml
requirements.txt / LICENSE / .gitignore
```

## 快速开始

1. 安装依赖（Python 3.11+）：

   ```powershell
   pip install -r requirements.txt
   playwright install chromium   # 或安装 Microsoft Edge 后使用 channel="msedge"
   ```

2. 准备 NapCat（OneBot 11 正向 WebSocket，端口 3001，token 与 `config.yaml` 一致）。本项目不分发 NapCat/LiteLoader 二进制，请从官方渠道自行安装；若使用桌面 QQ 注入模式，需自行完成 LiteLoaderQQNT + NapCat Framework 配置并遵守相关软件许可。

3. 配置：

   ```powershell
   copy config.example.yaml config.yaml
   copy profile.example.yaml profile.yaml
   ```

   编辑 `config.yaml`：填入 `monitor.group_ids`（你的班级群号）、`notify.qq_targets`（接收推送的 QQ 号）、修改 `onebot.token`。
   编辑 `profile.yaml`：填写真实个人信息（仅存本机）。

4. 启动：

   ```powershell
   python -m app.main --check      # 检查配置/数据库/档案
   scripts\start_assistant.bat     # 前台启动
   ```

   面板：<http://127.0.0.1:8765>

5. 可选：登录自启 `powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1`；登录表单/学习平台后再使用 `试填`：

   ```powershell
   python scripts\browser_login.py          # 打开专用浏览器窗口供扫码登录
   python scripts\browser_check_login.py    # 检查登录态
   python scripts\formfill.py --url "https://..."            # 试填不提交
   python scripts\formfill.py --url "https://..." --submit   # 确认后再提交
   ```

6. 常用配置项：
   - `auto.online_task / qualification / competition / online_event`：自动接单开关（默认 true/true/false/false）。
   - `reminders.offsets_hours`：截止提醒节点（小时）。
   - `notify.qq_private / qq_targets / push_levels`：QQ 私聊推送。
   - `extraction.use_llm`：`auto`（有 `DEEPSEEK_API_KEY` 才用 LLM）/ `false`。
   - `smtp.enabled / username / auth_code_env`：邮件提交（QQ 邮箱 SMTP 授权码放环境变量，不是 QQ 密码）。

## QQ 指令

| 指令 | 作用 |
|---|---|
| `菜单` / `待办` | 列出全部进行中事项与编号 |
| `去4` / `帮我报名4` | 确认参加/报名 #4，进入处理队列 |
| `不去4` / `忽略4` | 不参加 #4，停止提醒 |
| `详情4` | 查看 #4 的截止、材料、资格、原文、链接、处理记录 |
| `草稿4` | 预览已生成的文稿草稿 |
| `确认4` | 确认草稿内容后提交（邮箱 / 发给发布人 / 平台指引） |
| `重写4` | 重新生成草稿 |
| `加群123456789` | 查询是否在群，未加入则获取分享/加群链接 |
| `试填 https://...` | 用已登录浏览器打开表单自动试填（不提交，截图保存） |
| `细则 关键词` | 查询 `data/knowledge/` 中导入的综测/学分细则文本 |
| `状态` / `帮助` | 运行状态 / 指令说明 |

## 测试

```powershell
python -m unittest discover -s tests -t . -v
```

测试全部使用本地临时数据库、临时文件和本地 HTML 表单，不会连接真实 QQ 或外网；覆盖时间解析、事项抽取、资格判定、流水线（Mock OneBot）、加群、草稿/确认、附件解析、自定义表单试填等。

## 隐私与安全提醒

- `config.yaml`、`profile.yaml`、`data/`、`vendor/` 已加入 `.gitignore`，不要提交真实群号、QQ 号、姓名、学号、邮箱授权码。
- SMTP 授权码建议只放在环境变量；本项目不会把个人数据上传到任何服务器。
- 第三方注入工具（LiteLoaderQQNT、NapCat 等）存在账号风险与版本兼容问题，请自行评估并保留回滚备份。
- 本项目为本地自动化辅助工具，外部平台涉及登录、验证码、承诺书、付费等环节时请人工确认后操作。

## 许可

MIT License，见 [LICENSE](LICENSE)。
