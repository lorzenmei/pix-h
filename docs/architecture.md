# Pix-H 架构

```mermaid
flowchart TD
  A[Electron 桌面窗口] --> UI[React + TypeScript]
  B[本地浏览器] --> UI
  UI <-->|REST / WebSocket| H[Python aiohttp Host]
  H <-->|RPC| Pi[Pi CLI]
  H --> T[任务中心 / Blueprint]
  T --> W[独立 Pi Workers]
  W --> M[模型服务]
  Pi --> M
  Pi --> Tools[本地工具 / MCP / Skills]
  H --> S[工程 / 会话 / 草案存储]
  H --> P[插件运行时与 Gateway]
  P --> D[DSH Sidecar]
  UI --> R[React 插槽与动态 ESM]
```

桌面壳启动本地 Host；浏览器模式复用同一套 UI 和后端。Host 管理工作区、会话、模型配置与请求，Pi 通过标准输入输出接收 RPC。蓝图复用 SuperAgent 调度器，不是第二套执行引擎。模型请求可能离开本机；外部插件、工具进程和远程桥各有自己的权限边界。

## 目录结构

```text
pix-h/
├── main.py                  # 统一入口（Electron / --web / plugin / --mcp-* / --selfcheck-imports）
├── pix_web_main.py          # 独立 Web Host 入口（浏览器版 & Electron sidecar）
├── pix_web.spec             # 零 Qt Web Host PyInstaller 打包配置（内嵌 web-ui/dist 与 esbuild）
├── build_web.bat            # 一键构建 Web 浏览器版 + Electron 便携桌面版
├── requirements.txt         # 精简运行时依赖（零 PySide6）
├── src/
│   ├── bootstrap_paths.py   # 统一模块路径引导
│   ├── core/version.py      # Pix 版本号唯一配置
│   ├── core/                # 核心运行时：config / sessions / memory / pi_backend / model_capabilities / pricing / ext_store / git_repository / turn_changes / request_coordinator
│   ├── plugins/             # 插件与 DSH 生态：plugin_bus / plugin_runtime / plugin_market / dsh_* / dsh_web_plugins (esbuild TSX 实时编译 & AI 改造)
│   ├── agents/              # 子代理专家与编排：subagent_manager / superagent_core / scheduled_tasks_store / gameengines_helper
│   └── server/              # Web Host：pix_web_server (aiohttp REST + WS) / web_routes_extra (凭据/记忆/专家/技能/Git)
├── web-ui/                  # React 19 + TypeScript + Vite 前端（DSH 同构 Slot 内核 + 动态 ESM 插件热加载）
├── desktop-electron/        # Electron 35 + electron-builder 桌面壳
├── assets/                  # extensions / mcp / skills / pix.ico
├── docs/                    # 架构与 DSH 插件市场文档
└── tests/                   # Python 后端与 Web/插件集成测试
```

- [源码运行与打包](development.md) · [任务编排](superagent-orchestration.md) · [执行资源](execution-resources.md) · [性能口径](execution-performance.md)
- [插件兼容层与权限](dsh-plugin-market.md) · [子代理快照 API](phase1-subagent-snapshot-api.md) · [局域网更新](lan-update.md)
