# 插件、MCP 与 Skills

| 想做什么 | 从哪里开始 | 检查什么 |
| --- | --- | --- |
| 给桌面增加面板 | 插件市场 → 发现 / 已安装 | 包来源、版本、预检和插槽是否支持 |
| 让模型调用外部工具 | 设置 → MCP 工具 | 先检查启动命令、参数、文件权限和网络目标；高级菜单有总开关 |
| 复用一套工作步骤 | Skills 或任务中心草案 → 引用本地 Skill | 审阅 `SKILL.md` 以及它引用的脚本、路径和依赖 |

## 写一个只展示文字的插槽

以下是 TSX 客户端入口片段，不是完整 npm 包。可对照[内置壁纸插件](../assets/web_plugins/dsh-shell-wallpaper.tsx)的 `apply` 导出与生命周期。

```tsx
export function apply(ctx: any) {
  ctx.slots.register(
    { name: 'sidebar.right.tab', id: 'example-help', title: '使用提示', order: 90 },
    () => <p>先核对当前工程，再提交任务。</p>,
  )
}
```

使用唯一 ID。从无网络、无写入、无需网关授权的界面开始。在隔离工程中验证加载、停用、重新启用以及错误恢复，再按[插件清单与预检](dsh-plugin-market.md)检查 Bundle、Cordis 服务和权限。可在仓库根目录运行 `node --test web-ui/tests/dsh-sdk.test.mjs`。不要把测试密钥写进客户端或示例。

## 编写本地 Skill

参考 [assets/skills](../assets/skills) 的目录结构，在自己的技能目录（通常是 `~/.agents/skills/`）新建 `review-notes/SKILL.md`：

```markdown
---
name: review-notes
description: 用户要求审阅发布说明时，检查安装步骤与版本是否一致。
---
只阅读用户指定的发布说明，逐条列出缺失的前置条件，不执行命令，不写入文件。
```

在引擎偏好中检查 Skill 开关。蓝图的 Skill 引用只插入可见文本，不自动授予权限。MCP 服务则能运行本地进程，勿把加载第三方服务当作导入文档。

## DSH 插件兼容与 AI 自动改造

- **[Pix-H Client Compatibility SDK](dsh-plugin-market.md#pix-h-client-compatibility-sdk统一前端兼容层)**：兼容子集内的 DSH 客户端可直接运行。提供响应式 Store、配置表单、会话桥接与 Dynamic Slots；Agentero 0.2.0 四个原版客户端全部挂载（含真实 PDF 渲染），`dsh-session-copy` 的会话转录插件经 Gateway 的 `sessionQuery.readSession` 通过验收。
- **[Pix-H Capability Gateway](dsh-plugin-market.md#pix-h-capability-gateway后端兼容子集)**：DSH 后端可使用按组件隔离的配置与存储。进入「插件市场 → 已安装 → 详情 → 网关权限」，分别授权当前对话只读查询、Pi 工具、引用草稿和独立 AI 任务。可选权限默认关闭；只授权可信包，Sidecar 不是安全沙箱。

- Pix TSX 前端插件采用与 DeepSeek Harness 同构的 React/TSX 形态：`export function apply(ctx)` + `ctx.slots.register(...)` + `--dsw-alias-*` 语义样式。
- 在 **「插件市场 → 发现 → AI 工作室」** 中输入 `dsh plugin add @scope/pkg@ver` / 源码说明 → 后端核验 SHA-512 证据 → AI 生成 Pix TSX 插件 → `esbuild` 实时编译校验（失败自动修复 1 轮）→ 浏览器原生 ESM 热挂载，**无需刷新页面**。
