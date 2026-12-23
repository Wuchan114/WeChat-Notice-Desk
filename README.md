# WeChat Notice Desk

本项目目前还处在测试阶段，且全部由AI生成，可能还会有很多问题。欢迎大家提供使用反馈。

一个本地优先的微信群通知整理工具：通过 [WeChatDataAnalysis](https://github.com/LifeArchiveProject/WeChatDataAnalysis) 的现有能力刷新并读取本机微信明文快照，用 DeepSeek 总结、分类并提取待办与日程，最后整理到本地日历并可导出 `.ics`。

## 注意，本项目不包含WeChatDataAnalysis的源码，若要使用必须同步下载WeChatDataAnalysis

> 非腾讯官方项目，与微信、腾讯及 WeChatDataAnalysis 均无隶属或合作关系。请只处理你本人合法持有或已取得明确授权的数据。

![收件箱预览（演示数据）](docs/screenshots/inbox.png)

## 它能做什么

- **只处理指定群聊**：只保存和分析你主动启用的群的消息，不读取其他聊天。
- **刷新 + 同步**：默认每 **5 分钟**先让 WeChatDataAnalysis 重新解密刷新快照，再增量同步消息；也可以随时点击“立即同步”。
- **微信顺序浏览群组**：群组默认沿用微信电脑版会话列表的排列（置顶在前，其次按最近消息），也可以切换为按名称排序。
- **DeepSeek 结构化整理**：把消息整理成通知卡片，包含标题、摘要、内容类型、重要性、需要采取的行动、时间、地点、来源消息和置信度。
- **可核对原文**：每张卡片都能展开查看原始消息的发送人、时间与正文。
- **本地日历**：手动添加、编辑、删除日程；也可以把带明确时间的通知一键加入日程。
- **可选自动排程**：对高置信度且带明确时间的通知自动加入日程（默认关闭，可设置阈值）。
- **`.ics` 导出**：导出到系统日历或其他支持 iCalendar 的工具，并附带提醒。
- **本地优先**：业务数据、日志和密钥默认都保存在本机；密钥不会进入 Git，也不会回显到页面。

## 同步流程

每次自动或手动同步都会按下面的顺序执行：

1. 向 WeChatDataAnalysis 查询账号和数据库路径。
2. 通过它的 `/api/keys` 读取该工具**已经保存**的数据库密钥。
3. 把密钥原样交给它的现有 `POST /api/decrypt` 接口，让它刷新该账号的明文快照。
4. 快照刷新成功后，才通过 `/api/chat/sessions` 和 `/api/chat/messages?source=decrypted` 读取会话与最新消息。
5. 对新增或发生变化的可分析消息调用 DeepSeek，生成通知卡片并可选地创建日程。

```text
GET  /api/chat/accounts          → 账号与数据库路径
GET  /api/keys                   → 取 WCDA 已保存的密钥（仅内存转发）
POST /api/decrypt                → 用 WCDA 现有能力刷新明文快照
GET  /api/chat/sessions          → 会话列表（保持微信会话顺序）
GET  /api/chat/messages?source=decrypted → 读取最新快照
```

边界与前提：

- 本项目**不自行提取密钥**，不扫描内存、不 Hook 微信、不修改微信客户端；只把 WeChatDataAnalysis 已保存的密钥短期转交给它自己的接口。密钥不会被本应用写入磁盘或记录到日志。
- 必须先由 WeChatDataAnalysis 成功完成过一次解密（使其保存该账号的数据库密钥）。若密钥失效、被清空或原工具未运行，刷新会失败；**失败时不会继续读取旧快照冒充同步成功**。
- WeChatDataAnalysis 的实时推送组件仍未被使用，所以这是“每 5 分钟刷新一次的批处理”，不是秒级实时监听。解密的稳定性仍取决于 WeChatDataAnalysis 本身。
- 使用 WeChatDataAnalysis 可能涉及平台规则和账号风险，请自行阅读其免责声明并评估。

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
- 本机已运行 WeChatDataAnalysis，且它已在 `127.0.0.1:10392` 提供本地 API，并成功完成过一次解密（已保存账号的数据库密钥）
- 一个 DeepSeek API Key（只在生成摘要时需要；不填也可以同步原文）
- 推荐使用最新版 Edge / Chrome 浏览器

当前版本在 Windows 11 + Python 3.13 上做过实测；代码本身不依赖 Windows。

### 1. 安装依赖

```powershell
git clone <your-repo-url> WeChat-Notice-Desk
cd WeChat-Notice-Desk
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
uv run wechat-notice-desk
```

或者：

```powershell
.\.venv\Scripts\python.exe -m wechat_notice
```

打开 <http://127.0.0.1:8765>。

### 用脚本启动 WeChatDataAnalysis（Windows 源码版）

如果你下载的是 WeChatDataAnalysis 的源码目录（不是它的桌面安装包），本仓库的 `scripts/start_wcda.ps1` 可以一键启动它的本地后端和网页界面，再启动 WeChat Notice Desk 即可。

脚本本身**不包含** WeChatDataAnalysis 的代码，只是启动助手，也不会修改它的代码或停止 WeChat Notice Desk。它需要你先拥有 WCDA 源码及其依赖，且以源码兼容模式启动（不启用 WCDA 的原生实时组件，足够本应用刷新快照和读取消息）。

```powershell
# 在本仓库根目录：自动寻找同级的 WeChatDataAnalysis* 源码目录
.\scripts\start_wcda.ps1

# 或明确指定 WCDA 源码所在目录
.\scripts\start_wcda.ps1 -WcdaPath "D:\tools\WeChatDataAnalysis"

# 服务器 / 自动化环境：不自动打开浏览器
.\scripts\start_wcda.ps1 -NoBrowser
```

也可以在资源管理器或命令提示符里双击包装脚本 `scripts\start_wcda.cmd`。首次使用如缺少 WCDA 的 `.venv` 或 `frontend\node_modules`，可加 `-InstallDeps` 让脚本尝试运行 `uv sync` 与 `npm install`（需要网络、uv、Node.js）。

启动后：

- WCDA 网页：<http://127.0.0.1:3000>
- WCDA API：<http://127.0.0.1:10392>
- 日志：本仓库 `data/wcda/*.log`（不会提交到 Git）
- 前台按 `Ctrl+C`（或脚本包装窗口结束）会停止由它启动的服务；如果终端被直接关闭，可运行 `.\scripts\start_wcda.ps1 -Stop` 清理。再次运行脚本时如果 WCDA 已在运行，会直接复用并不重复启动。

脚本适用 Windows PowerShell 5.1+。WCDA 的源码目录可以通过 `-WcdaPath`、环境变量 `WCDA_HOME` 指定，或放在本项目同级/`vendor`/`tools` 目录下。

### 4. 首次使用

1. 确保 WeChatDataAnalysis 正在运行，并且已成功完成过一次解密、保存了数据库密钥。
2. 打开 **群组** 页，搜索并打开你要关注的通知群（白名单）。首次启用会回看最近 `SYNC_BACKFILL_DAYS`（默认 7）天的消息。
3. 打开 **设置** 页，填入 DeepSeek API Key。Key 只会保存在本机。
4. 点击右上角 **立即同步**。它会先刷新 WCDA 快照，再读取并分析新消息。完成后通知卡片会出现在 **通知收件箱**。
5. 检查卡片摘要。点击 **查看原文** 核对时间和要求；确认无误后可以 **加入日程**、标记完成或忽略。
6. 在 **日程** 页可以手动新建和编辑安排，也可点击 **导出 .ics** 导入系统日历。

定时同步会在应用启动后每 5 分钟触发一次：每次都会先刷新快照再同步（前提是应用与 WeChatDataAnalysis 都保持运行）。群组页默认显示微信会话顺序，可用工具栏的“排列”切换为按名称。

## 工作机制

```text
WeChatDataAnalysis（本地服务）
   ├─ /api/keys     取它已保存的账号数据库密钥（只在内存中转发）
   ├─ /api/decrypt  触发它现有的重新解密能力，刷新明文快照
   └─ accounts / sessions / messages?source=decrypted
        │
        ▼
WeChatDataSource 适配器
        │  规范化、判断哪些消息值得分析
        ▼
SQLite 本地库（data/app.db）
        │
        ├─ 每 5 分钟 / 手动：刷新快照 → 增量读取 → 近期窗口回扫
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
| `WCDA_REFRESH_TIMEOUT_SECONDS` | `600` | 等待 WCDA 刷新快照的最长时间（秒） |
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
- **不自行提取密钥，但会短期转交 WCDA 已保存的密钥**：同步前调用 WCDA 的 `/api/keys` 取回它已经保存的数据库密钥，只在内存中转发给同一工具的 `/api/decrypt` 接口用于刷新快照；不写盘、不记录日志、不返回给浏览器。本应用不做微信进程扫描、不做 Hook、不直接读加密数据库。
- **DeepSeek 会收到消息内容**：只发送被选中群里、待分析的必要消息片段。不要启用你不愿意交给云端模型分析的群。请自行查阅 DeepSeek 的数据处理条款。
- **密钥**：保存到被 `.gitignore` 排除的 `data/local.env`；不会通过 API 返回给前端。若通过环境变量提供，同样不会进入仓库。
- **日志**：应用日志写入 `data/logs/app.log`，包含群组 id、数量和错误类型，不记录聊天正文或 API Key。httpx 的逐请求 INFO 日志在应用启动时被调低，避免把完整请求 URL 写进日志。
- **第三方数据**：WeChatDataAnalysis 的解密快照、导出的 `.ics` 和本应用的 `data/` 都属于本地敏感数据。上传 GitHub、发 Issue 或截图前请先删除或脱敏。

发现安全问题请按 [SECURITY.md](SECURITY.md) 的方式私下报告，不要在公开 Issue 里贴真实聊天记录或密钥。

## 已知限制

- 不是秒级实时系统：每 5 分钟先刷新 WCDA 快照再同步，因此新消息最多延迟一个同步周期，且刷新依赖 WeChatDataAnalysis 保持运行并保存了可用密钥。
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

- WeChatDataAnalysis 适配器的刷新流程（Mocks）、会话顺序保留和字段规范化；测试不接触真实密钥或真实微信数据
- 刷新优先、刷新失败不读取旧快照、首次同步、增量同步、消息编辑、失败重试、单次分析预算、自动排程
- DeepSeek 请求格式、JSON 校验、重试与错误处理
- 本地日程、`.ics` 导出与全天/提醒处理
- FastAPI 接口、授权/配置保密、以及浏览器端完整交互流程（另用 Playwright 本地冒烟）

### 项目结构

```text
src/wechat_notice/
  app.py              FastAPI 应用与 REST 接口
  config.py           环境变量与本地配置
  db.py               SQLite schema 与持久化
  source.py           WeChatDataAnalysis 适配器：刷新快照 + 读取快照
  llm.py              DeepSeek 客户端、提示词与结构化校验
  sync_service.py     增量同步 + 通知提取流程
  scheduler.py        5 分钟调度与单飞同步协调器
  calendar_service.py 本地日程、.ics 导出
  web/                无构建步骤的静态界面（HTML/CSS/JS）
tests/                pytest 测试与合成 fixtures
.github/workflows/    CI
scripts/              Windows 启动 WCDA 的便利脚本（start_wcda.ps1 / .cmd）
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

[MIT](LICENSE) © 2026 WeChat Notice Desk contributors

## 免责声明

本项目按“现状”提供，不保证准确性、持续可用性或与任何未来微信版本的兼容性。使用第三方非官方工具读取微信数据可能违反相关平台规则并带来账号风险；是否使用及如何使用由使用者自行判断和承担。本项目不鼓励、也不包含绕过微信安全措施或未授权读取他人数据的功能。

---

感谢flore为本项目提供灵感
