# 第一次使用 Pix-H

从[便携版](installation.md)或[源码](development.md)启动后，先完成一次小范围、可回退的练习。下面以 Windows 桌面版为例，浏览器可能会截获快捷键，请优先用菜单。

## 1. 检查运行环境

在 **帮助 → 安装 / 配置向导** 检查 Node.js、npm 和 Pi CLI。缺少 Node.js 时先安装 [Node.js 24 LTS](https://nodejs.org/)，重开 Pix-H 后点「重新检测」。可用向导安装 Pi，也可在终端手动安装指定版本：

```powershell
node --version
npm --version
npm install -g @earendil-works/pi-coding-agent@1.11.0
pi --version
```

已有兼容 Pi 不必重装。向导执行的是全局安装，并不锁定上述版本。使用独立测试账户可避免影响现有 Pi 配置、全局扩展或技能；启动时 Pix-H 可能部署内置工具和调整本机 Pi 兼容配置。

## 2. 连接模型

从向导进入「配置 API Key / 接入点」，选择服务商，保存密钥并拉取或手动添加模型 ID。回到输入框按 `Ctrl+M` 选择模型。详见[模型接入与常见错误](model-configuration.md)。模型请求可能按量收费，且会把请求上下文发给所选服务商。

## 3. 先读，再改

1. 在本机新建空目录 `pix-example`，放一个只有 `# Hello` 的 `README.md`。在左栏点文件夹加号，或按 `Ctrl+O`，选择这个目录并新建对话。
2. 发送「只读取 README.md，告诉我第一个标题，不要写文件或执行命令」。核对回答和展开的执行步骤。提示词不是权限边界，不要在含敏感文件的目录练习。
3. 发送「仅在 README.md 标题后增加一行：这是我的第一个 Pix-H 示例。」检查回复下的「查看变更」、实际文件与 Diff。如要回退，确认没有其他并发修改再使用「撤销更改」。正式工程建议先建 Git 分支。
4. 需要多人分工时，打开 **任务中心 → 新建任务 → 先审核计划**，分别给两个节点指定不同输出文件，例如 `usage.md` 和 `faq.md`。先检查依赖和验收条件，确认后才执行。并发会增加用量，[了解蓝图](blueprint.md)。

下一步：[会话、附件和远程控制](workflows.md) · [插件、MCP 与 Skills](plugin-development.md) · [安全建议](../SECURITY.md)
