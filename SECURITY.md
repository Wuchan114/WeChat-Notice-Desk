# 安全与隐私

## 报告问题

请优先使用 GitHub 仓库的 **Security → Report a vulnerability / Advisories** 私下报告安全问题，不要在公开 Issue 中粘贴：

- 真实聊天内容、群名、联系人或导出文件
- DeepSeek API Key、Cookie、数据库密钥
- WeChatDataAnalysis 的密钥文件或数据库副本

如果已经公开泄露了 API Key，请立即到 DeepSeek 控制台作废并重新生成，同时检查本地日志和 Git 历史是否包含该值。

## 设计边界

- 应用默认只监听 `127.0.0.1`，没有身份认证。请勿直接暴露到公网或不可信网络。
- 应用不会自行提取或保存微信解密密钥，也不做内存扫描或 Hook。为了在同步前刷新快照，它会从 WeChatDataAnalysis 的 `/api/keys` 取回该工具已保存的密钥，仅在内存中转发给同一工具的 `/api/decrypt`，不落盘、不记录日志、不返回浏览器。
- 刷新调用失败时，同步不会退而读取旧快照；需要 WeChatDataAnalysis 保持运行并保存有可用密钥。
- `data/`、`.env`、真实数据库、日志和导出均被 `.gitignore` 排除。
- 通过设置页填写的 DeepSeek API Key 保存在 `data/local.env`，接口只返回是否已配置，不回显明文。
- DeepSeek 会收到用于分析的必要消息片段。请不要启用你不愿意提交给该模型服务的群，并遵循适用的隐私与组织规定。

## 使用前的自查

1. 只处理你本人合法持有或已获明确授权访问的聊天数据。
2. 上传任何截图、Issue 或提交前，检查不包含真实群名、人名、消息、路径或账号信息。
3. 不要把 `.env`、`data/`、`.ics` 或数据库文件提交到 Git。
