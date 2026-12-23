<div align="center">

<img src="assets/pix.png" width="100" alt="Pix-H Logo">

# Pix-H

### Your AI Desktop Assistant, Infinite Possibilities.

**一个拥有无限可能的 AI 桌面智能助手**

[![源码版本](https://img.shields.io/badge/Source-0.9.94-00866A)](src/core/version.py)
![Windows x64](https://img.shields.io/badge/Windows-x64-0078D4)
[![CI](https://github.com/lorzenmei/pix-h/actions/workflows/ci.yml/badge.svg)](https://github.com/lorzenmei/pix-h/actions/workflows/ci.yml)
[![Stars](https://img.shields.io/github/stars/lorzenmei/pix-h)](https://github.com/lorzenmei/pix-h/stargazers)
[![License](https://img.shields.io/badge/License-Community%201.0-orange)](LICENSE)

**简体中文** · [English](README_EN.md)

[下载安装](docs/installation.md) · [快速开始](docs/quick-start.md) · [核心功能](#核心功能) · [使用文档](docs/README.md) · [参与贡献](CONTRIBUTING.md) · [问题反馈](https://github.com/lorzenmei/pix-h/issues/new/choose)

</div>

Pix-H 将 [Pi Coding Agent](https://www.npmjs.com/package/@earendil-works/pi-coding-agent) 带到桌面。在同一个窗口中切换工程、向 AI 提问、检查文件改动，或把跨模块的任务拆成一张能在执行前审核的蓝图。

**首次使用？** 先看 [GitHub Releases](https://github.com/lorzenmei/pix-h/releases)。若还没有同时提供 EXE 和校验文件，请[从源码启动](#从源码启动)。源码版本号不代表便携包已发布。

> **当前采用的授权模式 · Pix-H Community License 1.0**
>
> 你可以免费使用 Pix-H 完成商业工作。若要将 Pix-H 本身或其衍生版本作为商业产品或服务对外提供，则须事先获得书面授权。
>
> - 🟢 个人使用免费。
> - 🟢 企业内部使用免费。
> - 🟢 允许使用 Pix-H 从事商业工作。
> - 🟢 允许开发和销售独立插件。
> - 🟢 允许按许可证条款进行非商业二次开发和分发。
> - 🔴 未经授权不得换皮销售。
> - 🔴 未经授权不得商业再分发。
> - 🔴 未经授权不得将 Pix-H 集成至对外提供的商业产品。
> - 🔴 未经授权不得将 Pix-H 作为收费 SaaS 服务提供。
>
> 以上为授权摘要。完整条款见[英文许可证](LICENSE)和[中文译文](LICENSE_CN.md)。

## 产品预览

![Pix-H 主界面：左侧管理工程，中间发起任务，右侧复用快捷卡片](docs/images/overview.png)

以示例工程 Orbit 为例：给网页加上深色模式。先分析现有配色，再实现主题切换，最后检查文字对比度。在任务中心把这三步排成有依赖关系的节点，确认写入范围后再派工。

| 执行前：审核蓝图草案 | 审查改动：逐文件比较 Git Diff |
| --- | --- |
| [![蓝图草案，尚未执行](docs/images/blueprint.png)](docs/blueprint.md) | [![示例分支的 CSS 改动](docs/images/git.png)](docs/images/git.png) |

[观看蓝图编辑演示](docs/demo/blueprint.gif) · [更多真实界面](docs/gallery.md) · [桌面工作流](docs/workflows.md)

## 核心功能

| 你想做什么 | 在 Pix-H 里如何操作 |
| --- | --- |
| 同时维护多个项目 | 分工程保留对话、附件与草稿；从历史回合分叉，不覆盖原思路。 |
| 检查 AI 改了什么 | 展开执行步骤、比较文件 Diff、撤销或恢复变更；在 Git 面板查看分支与历史。 |
| 拆解复杂任务 | [Blueprint](docs/blueprint.md) 定义阶段、依赖和验收命令；[SuperAgent](docs/superagent-orchestration.md) 调度多个 Worker，可跟踪进度或单独重试失败节点。 |
| 组合不同模型 | 为会话、图片、PDF、音频、视频选择模型；查看上下文占用并按需压缩。 |
| 扩展工作台 | 在插件市场预检兼容的 DSH 插件，用 MCP 连接工具，用 Skills 复用操作步骤。 |
| 离开电脑后查看进度 | 按需配对手机端或配置飞书远程桥。配对链接等同访问凭据，只交给可信设备。 |

## 下载安装与快速开始

1. 在 [Releases](https://github.com/lorzenmei/pix-h/releases) 打开对应版本，下载 `Pix-H_V0.9.94.exe` 和 `SHA256SUMS.txt`，按[安装指南](docs/installation.md)核对 SHA-256 后运行。Windows x64 便携版内置 Web Host，无需手动编译前端。
2. 在 **帮助 → 安装 / 配置向导** 检查 Node.js、npm 和 Pi CLI。使用 AI 需要自行连接模型，服务商可能收费。
3. 按 `Ctrl+L` 打开接入点管理，保存密钥并添加模型；`Ctrl+M` 选择模型。自定义地址和协议见[模型配置](docs/model-configuration.md)。
4. 用 `Ctrl+O` 打开示例目录，试问「只读 README.md，告诉我项目入口，不修改文件」。接下来可以[练习修改与回退](docs/quick-start.md)。

### 插件、工具与技能

DSH 兼容范围以[预检与 SDK 文档](docs/dsh-plugin-market.md)为准。第三方插件和 MCP 服务可能执行本机命令，Sidecar 不是安全沙箱。先审查来源，再按需授权。参见[插件开发入门](docs/plugin-development.md)与[安全策略](SECURITY.md)。

## 架构与开发

![Python](https://img.shields.io/badge/Python-3.11-3776AB) ![Electron](https://img.shields.io/badge/Electron-35-47848F) ![React](https://img.shields.io/badge/React-19-087EA4) ![TypeScript](https://img.shields.io/badge/TypeScript-5.9-3178C6)

```mermaid
flowchart LR
  A[Electron 或浏览器] --> B[React 工作台]
  B <-->|REST / WebSocket| C[Python Host]
  C <-->|RPC| D[Pi CLI]
  C --> E[任务中心与插件]
  D --> F[模型与工具]
```

### 从源码启动

安装 Python 3.11、Node.js 24 和 [Pi CLI](docs/quick-start.md)，在仓库根目录用 PowerShell 运行：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix web-ui ci
npm --prefix web-ui run build
.\.venv\Scripts\python.exe main.py --web
```

默认打开 `http://127.0.0.1:3088`。[桌面调试、测试与构建](docs/development.md) · [完整架构](docs/architecture.md) · [路线图](ROADMAP.md) · [更新日志](CHANGELOG.md)

## 社区与维护

Pix-H 目前由 [lorzenmei](https://github.com/lorzenmei) 独立维护，负责代码审核、问题处理和版本发布。后续开发与发布以 [lorzenmei/pix-h](https://github.com/lorzenmei/pix-h) 为准。欢迎[报告问题或提出建议](https://github.com/lorzenmei/pix-h/issues/new/choose)，或按[贡献指南](CONTRIBUTING.md)通过 Fork 和 PR 参与。安全问题请[私下报告](SECURITY.md)。

**早期贡献致谢**：本仓库以 Pix-H 0.9.94 为起点。感谢 lorzenmei、GLGDLY、WilL 和 Gary Leung 在早期开发中的贡献。感谢 Pi、Electron、React、Mermaid 及相关项目。随附的 Mermaid 及其依赖保留各自的许可声明，见 [Mermaid 许可证](assets/uml/mermaid.LICENSE.txt)及打包文件内的声明。

[![最新发布](https://img.shields.io/github/v/release/lorzenmei/pix-h)](https://github.com/lorzenmei/pix-h/releases) [![下载](https://img.shields.io/github/downloads/lorzenmei/pix-h/total)](https://github.com/lorzenmei/pix-h/releases) ![Forks](https://img.shields.io/github/forks/lorzenmei/pix-h) ![Issues](https://img.shields.io/github/issues/lorzenmei/pix-h) ![最近提交](https://img.shields.io/github/last-commit/lorzenmei/pix-h)

<details>
<summary>Star History</summary>

[![Star History](https://api.star-history.com/svg?repos=lorzenmei/pix-h&type=Date)](https://www.star-history.com/#lorzenmei/pix-h&Date)

</details>

## 许可证

[Pix-H Community License 1.0（英文原文）](LICENSE) · [中文译文](LICENSE_CN.md) · [第三方声明](THIRD_PARTY_NOTICES.md)
