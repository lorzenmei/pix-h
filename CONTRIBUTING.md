# 参与 Pix-H

[lorzenmei](https://github.com/lorzenmei) 目前独立维护 [Pix-H](https://github.com/lorzenmei/pix-h)，负责评审、合并和发布。参与者通过 Fork 和 Pull Request 协作，无需仓库写权限。

## 从哪里开始

- 在 [Issues](https://github.com/lorzenmei/pix-h/issues) 搜索已有问题，补充可复现的最小案例、兼容性结果，或帮助其他用户排查。漏洞走[私下报告流程](SECURITY.md)。
- 通过[表单](https://github.com/lorzenmei/pix-h/issues/new/choose)反馈 Bug、插件问题、环境兼容性或功能建议。先描述希望完成的任务，再给出建议方案。大型功能和架构变更请先讨论范围。
- 校对[快速开始](docs/quick-start.md)、更新[英文首页](README_EN.md)、补充翻译或[开发独立插件](docs/plugin-development.md)。截图请使用空白配置和示例工程，逐帧检查路径、终端、密钥、会话及配对码。

## 提交改动

1. Fork 仓库，从最新 `main` 建分支。使用 `feature/xxx`、`fix/xxx`、`docs/xxx` 或 `refactor/xxx`，一个 PR 解决一件事。
2. 按[开发指南](docs/development.md)准备 Python 3.11 虚拟环境、Node.js 24 和两个 `npm ci`。`python main.py --web` 运行本地后端，`npm --prefix web-ui run dev` 调试前端，`npm --prefix desktop-electron start` 调试桌面壳。需要打包时用 `build_web.bat electron onedir`。
3. 修改行为时补回归测试，涉及用户操作时更新文档和 [Unreleased](CHANGELOG.md)。运行相关检查；PR 中说明实际执行的命令、平台、结果及跳过原因。完整命令见开发指南。
4. `git diff --check`，检查暂存区，不提交构建产物、个人配置、会话、真实密钥、内部资料或未授权资源。新依赖要说明用途、许可证和是否进入分发包，按需更新[第三方声明](THIRD_PARTY_NOTICES.md)。
5. 推送到自己的 Fork，向 `lorzenmei/pix-h:main` 提交 PR，关联 Issue，说明风险和回退方式。UI 改动附脱敏截图或演示，等待维护者评审。

提交标题使用 `类型: 简短说明`，例如 `fix: 修复切换工程后草稿丢失`。类型包括 `feat`（功能）、`fix`（修复）、`docs`（文档）、`style`（格式）、`refactor`（重构）、`perf`（性能）、`test`（测试）、`build`（构建）和 `chore`（维护）。

## 贡献授权

请阅读 [Pix-H Community License 1.0](LICENSE) 第十二条及[中文译文](LICENSE_CN.md)。贡献者保留原创贡献的相关权利，提交 PR 不自动转让著作权。请确认拥有提交权且贡献可以按该许可证纳入项目；保留他人署名、许可及必要通知。不接受未经授权的第三方代码或素材。超出许可证范围的商业授权等额外权利须另行取得，不因提交或合并而自动授予。
