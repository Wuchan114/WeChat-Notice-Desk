# 群通知助手 · WeChat Notice Assistant

一个本地优先的微信群通知整理工具：只读接入 [WeChatDataAnalysis](https://github.com/LifeArchiveProject/WeChatDataAnalysis) 已解密好的本地快照，用 DeepSeek 总结、分类并提取待办与日程，最后整理到本地日历并可导出 `.ics`。

> 非腾讯官方项目，与微信、腾讯及 WeChatDataAnalysis 均无隶属或合作关系。请只处理你本人合法持有或已取得明确授权的数据。

![收件箱预览（演示数据）](docs/screenshots/inbox.png)

## 它能做什么

- **只读指定群聊**：从 WeChatDataAnalysis 的本地接口读取会话与消息；不主动读取未启用的群。
- **定时 + 手动同步**：默认每 **5 分钟**检查一次最新解密快照，也可以随时点击“立即同步”。
- **DeepSeek 结构化整理**：把消息整理成通知卡片，包含标题、摘要、内容类型、重要性、需要采取的行动、时间、地点、来源消息和置信度。
- **可核对原文**：每张卡片都能展开查看原始消息的发送人、时间与正文。
- **本地日历**：手动添加、编辑、删除日程；也可以把带明确时间的通知一键加入日程。
- **可选自动排程**：对高置信度且带明确时间的通知自动加入日程（默认关闭，可设置阈值）。
- **`.ics` 导出**：导出到系统日历或其他支持 iCalendar 的工具，并附带提醒。
- **本地优先**：业务数据、日志和密钥默认都保存在本机；密钥不会进入 Git，也不会回显到页面。

## 重要边界：这里同步的是“快照”

WeChatDataAnalysis 的实时更新组件在本项目中**没有被使用**。本应用只会调用它的只读 HTTP 接口：

```text
GET /api/chat/accounts
GET /api/chat/sessions
GET /api/chat/messages?source=decrypted
```

因此：

- “每 5 分钟同步”指的是每 5 分钟检查 **WeChatDataAnalysis 已经生成的最新明文快照**。
- 本应用**不会**触发重新解密，也不会读取微信密钥、扫描内存或 Hook 微信进程。
- 如果 WeChatDataAnalysis 那边的快照没有更新，本应用即使同步也不会出现新消息。需要更新时，请先在 WeChatDataAnalysis 中重新解密/刷新快照，再等待下一次自动同步或手动点击“立即同步”。
- 实时更新、撤回即时感知等能力不属于第一版的功能承诺。

这样拆分是为了让“通知整理”部分可以独立演进而不过度绑定到非官方的微信读取底层。但使用 WeChatDataAnalysis 本身仍可能涉及平台规则和账号风险，请自行阅读其免责声明并评估。

## 界面

| 收件箱 | 日程 |
| --- | --- |
| ![收件箱](docs/screenshots/inbox.png) | ![日程](docs/screenshots/calendar.png) |

| 群组 | 设置 |
| --- | --- |
| ![群组](docs/screenshots/groups.png) | ![设置](docs/screenshots/settings.png) |

> 截图使用合成演示数据生成，不包含真实聊天记录。

## 快速开始

### 环境要求

- Python **3.11+**
- [uv](https://docs.astral.sh/uv/)（推荐）或普通 `pip`
- 本机已运行 WeChatDataAnalysis，且它已在 `127.0.0.1:10392` 提供本地 API、完成了一次解密或导入
- 一个 DeepSeek API Key（只在生成摘要时需要；不填也可以同步原文）
- 推荐使用最新版 Edge / Chrome 浏览器

当前版本在 Windows 11 + Python 3.13 上做过实测；代码本身不依赖 Windows。

### 1. 安装依赖

```powershell
git clone <your-repo-url> WeChat-tool
cd WeChat-tool
uv sync --extra dev
```

如果不用 uv：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

### 2. 配置（可选）

```powershell
Copy-Item .env.example .env
```

编辑 `.env`，至少按需填写：

```dotenv
DEEPSEEK_API_KEY=sk-your-key-here
WCDA_BASE_URL=http://127.0.0.1:10392
APP_PORT=8765
SYNC_INTERVAL_SECONDS=300
```

也可以暂时不创建 `.env`，启动后直接在应用的 **设置 → DeepSeek 连接** 中粘贴 Key。通过界面保存的 Key 会写入 `data/local.env`，该文件已被 `.gitignore` 排除。

### 3. 启动

```powershell
uv run wechat-notice
```

或者：

```powershell
.\.venv\Scripts\python.exe -m wechat_notice
```

打开 <http://127.0.0.1:8765>。

### 4. 首次使用

1. 确保 WeChatDataAnalysis 正在运行且已生成明文快照。
2. 打开 **群组** 页，搜索并打开你要关注的通知群（白名单）。首次启用会回看最近 `SYNC_BACKFILL_DAYS`（默认 7）天的消息。
3. 打开 **设置** 页，填入 DeepSeek API Key。Key 只会保存在本机。
4. 点击右上角 **立即同步**。同步完成后，通知卡片会出现在 **通知收件箱**。
5. 检查卡片摘要。点击 **查看原文** 核对时间和要求；确认无误后可以 **加入日程**、标记完成或忽略。
6. 在 **日程** 页可以手动新建和编辑安排，也可点击 **导出 .ics** 导入系统日历。

定时同步会在应用启动后每 5 分钟触发一次；即使没有手动操作也会运行（前提是应用与 WeChatDataAnalysis 都保持运行）。

## 工作机制

```text
WeChatDataAnalysis（解密/导入后的明文快照）
        │  只读本地 HTTP API：accounts / sessions / messages?source=decrypted
        ▼
WeChatDataSource 适配器
        │  规范化、判断哪些消息值得分析
        ▼
SQLite 本地库（data/app.db）
        │
        ├─ 每 5 分钟 / 手动同步：增量读取 + 近期窗口回扫（发现编辑）
        │
        ▼
DeepSeek（JSON 输出模式）
        │  批次上限保护 + 结构化校验
        ▼
通知卡片（摘要 / 类型 / 重要性 / 行动项 / 时间）
        │
        ├─ 用户确认 → 本地事件
        └─ 可选：高置信度事项自动加入本地日程
                        │
                        └─ .ics 导出（含 VALARM 提醒）
```

### 通知类型

| 类型 | 含义 |
| --- | --- |
| `deadline` | 截止待办、缴费、报名、提交材料等 |
| `event` | 有明确时间的会议、讲座、活动、集合 |
| `announcement` | 正式公告、规则变更、重要提醒 |
| `opportunity` | 招募、机会、资源 |
| `info` | 一般资讯 |
| `social` | 零散但值得保留的约定（尽量少用） |

### 重要性

`high` / `medium` / `low` 由模型结合内容与“整理偏好”判断，并给出简短理由。高重要并不等于必须执行，**重要决定请以原文为准**。可以在设置里填写偏好描述、高重要关键词、低优先级关键词来调整判断。

### 时间与日历

- 模型按每条消息的时间（`Asia/Shanghai`）换算“明天 / 下周三”等相对时间。
- 必须输出带时区的 ISO 8601 时间或日期；没有明确时间就留空，不会强行猜一个日期。
- 本地日程保存在 SQLite；`.ics` 使用 UTC 时间或全天日期，定时事件支持 `VALARM` 提醒。
- 目前是**本地日历 + 单向 `.ics` 导出**，没有与系统日历或其他在线日历做双向同步。

## 配置项

环境变量示例见 [`.env.example`](.env.example)。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `WCDA_BASE_URL` | `http://127.0.0.1:10392` | WeChatDataAnalysis 本地 API 地址 |
| `DEEPSEEK_API_KEY` | 空 | DeepSeek API Key；也可在设置页填写 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | DeepSeek 模型名 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容的 Chat Completions 地址 |
| `WECHAT_NOTICE_DATA_DIR` | `./data` | 本地数据目录（数据库、日志、密钥文件） |
| `APP_HOST` | `127.0.0.1` | 应用监听地址；默认只允许本机访问 |
| `APP_PORT` | `8765` | 应用端口 |
| `APP_TIMEZONE` | `Asia/Shanghai` | 用于理解通知时间和存储本地日程 |
| `SYNC_INTERVAL_SECONDS` | `300` | 自动同步间隔（秒） |
| `SYNC_BACKFILL_DAYS` | `7` | 首次启用群时回看的天数 |
| `SYNC_OVERLAP_SECONDS` | `21600` | 增量同步回扫窗口，用于发现编辑过的消息 |
| `SYNC_MAX_PAGES` | `10` | 每个群单次同步最多读取的分页数（每页最多 200 条） |
| `LLM_MAX_MESSAGES_PER_RUN` | `240` | 每次同步最多送去分析的消息数；剩余保留到下次 |
| `LLM_BATCH_MAX_MESSAGES` | `60` | 单次 LLM 请求的最大消息数 |
| `LLM_BATCH_MAX_CHARS` | `12000` | 单次 LLM 请求的字符预算 |

界面里的用户偏好（DeepSeek Key 除外）保存在 `data/app.db` 的 `settings` 表：

- 首次回看天数
- 自由偏好、高重要/低优先级关键词
- 默认日历提醒分钟数
- 是否自动加入日程、最低置信度阈值
- 当前选中的微信账号

应用里的 `.env` 和 `data/local.env` 不要提交到 Git。真实聊天记录、导出、数据库、日志也都不应该上传。

## 隐私与安全

- **默认只监听 `127.0.0.1`**。如果改成 `0.0.0.0` 或放到公网，会暴露你的聊天分析结果且当前版本没有登录鉴权；不要这样做。
- **不接触微信进程、密钥、加密数据库**：适配器只通过 HTTP 调 WeChatDataAnalysis 的本地只读接口。Decryption keys 不在本应用的数据范围内。
- **DeepSeek 会收到消息内容**：只发送被选中群里、待分析的必要消息片段。不要启用你不愿意交给云端模型分析的群。请自行查阅 DeepSeek 的数据处理条款。
- **密钥**：保存到被 `.gitignore` 排除的 `data/local.env`；不会通过 API 返回给前端。若通过环境变量提供，同样不会进入仓库。
- **日志**：应用日志写入 `data/logs/app.log`，包含群组 id、数量和错误类型，不记录聊天正文或 API Key。httpx 的逐请求 INFO 日志在应用启动时被调低，避免把完整请求 URL 写进日志。
- **第三方数据**：WeChatDataAnalysis 的解密快照、导出的 `.ics` 和本应用的 `data/` 都属于本地敏感数据。上传 GitHub、发 Issue 或截图前请先删除或脱敏。

发现安全问题请按 [SECURITY.md](SECURITY.md) 的方式私下报告，不要在公开 Issue 里贴真实聊天记录或密钥。

## 已知限制

- 不是实时系统。新消息只有在 WeChatDataAnalysis 快照更新之后，下一次同步才会看到。
- 第一版不做图片 OCR、视频、表情理解；只分析文本、引用、链接、文件标题、位置、带转写文本的语音，以及包含通知关键词的系统消息。
- AI 会出错：可能漏掉通知、错误判断重要性或解析错时间。务必展开原文核对，尤其是截止时间和地点。
- 消息被编辑或撤回时会重新分析，但旧通知卡片/已创建的日程**不会自动撤回或更正**，可能保留过时信息。
- 默认只处理每个群的一个时间窗口和分页上限；历史很长的群可能只同步最近一部分消息。
- 没有登录、权限和多用户隔离；仅作为本机个人工具使用。
- 没有定时任务持久化队列：应用重启后内存中的“下次运行时间”重新计算，未完成的分析消息会在后续同步中继续处理。

## 开发与测试

```powershell
uv sync --extra dev
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check src tests
node --check src\wechat_notice\web\app.js
```

测试全部使用合成数据与 Mock HTTP Transport，不访问真实微信数据，也不会消耗 DeepSeek 额度。测试覆盖：

- WeChatDataAnalysis 适配器的只读行为和字段规范化
- 首次同步、增量同步、消息编辑、失败重试、单次分析预算、自动排程
- DeepSeek 请求格式、JSON 校验、重试与错误处理
- 本地日程、`.ics` 导出与全天/提醒处理
- FastAPI 接口、授权/配置保密、以及浏览器端完整交互流程（另用 Playwright 本地冒烟）

### 项目结构

```text
src/wechat_notice/
  app.py              FastAPI 应用与 REST 接口
  config.py           环境变量与本地配置
  db.py               SQLite schema 与持久化
  source.py           WeChatDataAnalysis 只读适配器
  llm.py              DeepSeek 客户端、提示词与结构化校验
  sync_service.py     增量同步 + 通知提取流程
  scheduler.py        5 分钟调度与单飞同步协调器
  calendar_service.py 本地日程、.ics 导出
  web/                无构建步骤的静态界面（HTML/CSS/JS）
tests/                pytest 测试与合成 fixtures
.github/workflows/    CI
```

### 主要接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/api/dashboard` | 概览计数、同步状态、LLM 是否配置 |
| `GET` | `/api/groups/available` | 从 WeChatDataAnalysis 读取可用群并与本地启用状态合并 |
| `POST` | `/api/groups` | 启用/添加关注的群 |
| `POST` | `/api/sync` | 手动触发一次同步（同一时间只能有一个） |
| `GET` | `/api/sync/status` | 运行中/上次结果/下次定时时间 |
| `GET` | `/api/notices` | 通知卡片列表，支持状态/重要性/类型/关键词过滤 |
| `GET` | `/api/notices/{id}` | 通知详情与原文来源 |
| `POST` | `/api/notices/{id}/schedule` | 由通知创建本地日程（幂等） |
| `GET/POST/PATCH/DELETE` | `/api/events` `/api/events/{id}` | 本地日程 CRUD |
| `GET` | `/api/calendar/ics` | 下载 `.ics` |
| `GET/PATCH` | `/api/settings` | 读取/保存用户偏好 |
| `PUT/DELETE` | `/api/llm/key` | 保存/清除本机 DeepSeek Key |

交互式 API 文档：<http://127.0.0.1:8765/docs>（仅在本机运行时可用）。

欢迎贡献，请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可

[MIT](LICENSE) © 2026 WeChat Notice Assistant contributors

## 免责声明

本项目按“现状”提供，不保证准确性、持续可用性或与任何未来微信版本的兼容性。使用第三方非官方工具读取微信数据可能违反相关平台规则并带来账号风险；是否使用及如何使用由使用者自行判断和承担。本项目不鼓励、也不包含绕过微信安全措施或未授权读取他人数据的功能。

