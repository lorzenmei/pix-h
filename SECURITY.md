# 安全策略 · Security policy

## 支持范围

优先调查 `main` 和[最新正式社区版](https://github.com/lorzenmei/pix-h/releases) 可复现的问题。首个正式版发布前以 `main` 为准；旧版、非官方构建和独立插件不承诺回移修复。若问题跨越 Pix-H 与插件边界，请说明涉及的版本。

## 私下报告 / Report privately

**请勿在公开 Issue、PR、讨论或截图中发布漏洞细节、利用代码、密钥或用户数据。** 使用 GitHub 的 [Report a vulnerability](https://github.com/lorzenmei/pix-h/security/advisories/new) 私下报告。若入口不可用，可通过[维护者公开资料](https://github.com/lorzenmei)中已验证的联系方式请求私密渠道；若没有联系方式，仅在 Issue 请求启用私密报告，切勿披露细节。

Report privately using GitHub Security Advisories. If disabled, request a private channel without disclosing the vulnerability. Never post credentials or exploit details publicly.

请提供版本或提交、Windows / Pi CLI 版本、影响范围、必要权限、隔离环境中的最小复现和脱敏证据。不要访问他人的机器或数据，不要在生产网络试验。维护者将私下确认范围、复现、修复并验证，协调修复版本与披露时间，必要时发布安全公告。请在修复可用前保持细节保密。

## 日常使用

- **工作区**：用普通账户与专用目录，先保存 Git 检查点。模型、MCP、扩展和插件可读写文件、执行命令。Sidecar、任务写入范围和提示词不是安全沙箱。安装前审阅来源、代码和权限，禁用不需要的网关能力。
- **密钥和数据**：使用独立、低权限、带额度限制的 API Key。不要把 `.pi`、`auth.json`、会话、草稿、环境变量、SSH 私钥或完整日志提交到仓库。请求内容可能发送给模型服务商，附件和插件也可能包含隐私数据。自动过滤不能替代人工检查。
- **网络**：Web Host 保持仅本机可访问。只向可信设备分享手机配对地址，不公开二维码、带 token 的 URL 或隧道凭据。按需启用 SSH、飞书和公网隧道，使用后关闭；不要以管理员身份开放远程控制。
- **意外泄露**：先撤销和轮换受影响的凭据、关闭远程入口，核对服务商访问与计费记录，再清理日志、历史及公开副本。删除帖子或提交并不能使旧密钥失效。
