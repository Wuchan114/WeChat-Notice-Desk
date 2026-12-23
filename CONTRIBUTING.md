# 贡献指南

感谢愿意改进 WeChat Notice Desk！

## 开发环境

```powershell
uv sync --extra dev
uv run pytest
uv run ruff check src tests
node --check src\wechat_notice\web\app.js
```

前端没有构建步骤：修改 `src/wechat_notice/web/` 下的 HTML / CSS / JS 后重启应用即可。API 交互使用原生 `fetch`，不要引入线上 CDN 脚本或统计服务。

## 提交前检查

- 测试全部通过，Ruff 没有报错。
- 新增功能附带基于**合成数据**的测试；不要用真实聊天记录作为 fixture。
- 不要把 `.env`、`data/`、本地日志、`*.db`、`.ics` 或 API Key 加入提交。
- 保持适配器边界：不要在本项目中加入微信 Hook、内存扫描、自行提取密钥或直接读取加密数据库的实现。刷新快照只能调用 WeChatDataAnalysis 已有的 `/api/keys` + `/api/decrypt` 能力，且密钥不得写盘、写日志或返回浏览器。
- 如修改数据结构，请同时考虑旧数据的迁移或说明破坏性变更。
- 界面相关变更请在窄屏下也检查一遍。

## 设计原则

1. **本地优先**：不增加遥测；不要把用户数据发送到 DeepSeek 之外的服务。
2. **可核对**：AI 生成的每条通知都应保留原始消息来源。
3. **安全默认**：默认不自动执行有副作用的动作（如自动排程默认关闭）；只允许本机访问。
4. **失败可见**：不要吞掉群读取或分析错误；在同步记录中显示失败数量与原因。
5. **不臆测时间**：缺少明确时间应留空并降低置信度。

## 提交 Pull Request

请说明变更目的、用户可见行为和测试方式。涉及界面的改动最好附上**脱敏后的**截图。不要在有安全风险的公开 Issue 中披露漏洞细节。
