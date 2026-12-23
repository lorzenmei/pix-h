# Pix-H 界面与操作演示

下图采自 0.9.94 的实际 Web 界面，使用独立配置与本地示例工程。未连接付费模型，主界面的 `unknown` 表示尚未选择模型。示例文件改动用于演示 Git 面板，不代表模型生成的结果。点击图片可查看原尺寸。

## 在工程之间切换

左栏列出 Orbit 的文档、API 和 Web 工程；工作区下方显示当前分支，右侧是可复用的快捷卡片。

[![主界面与三个示例工程](images/overview.png)](images/overview.png)

## 先审核计划，再决定是否执行

演示在[蓝图编辑器](blueprint.md)中手动创建节点、指定阶段并设置前置依赖。动图止于草案编辑，没有调用模型或启动 Worker。

![蓝图草案编辑过程](demo/blueprint.gif)

| 三阶段草案 | 子代理专家与工具设置 |
| --- | --- |
| [![界面分析、主题开发、回归验证](images/blueprint.png)](images/blueprint.png) | [![内置子代理专家和自定义入口，不是运行结果](images/multi-agent.png)](images/multi-agent.png) |

## 接入模型，选择工具

| [模型接入](model-configuration.md) | [插件市场](dsh-plugin-market.md) |
| --- | --- |
| [![尚未填写密钥的服务商配置](images/model-settings.png)](images/model-settings.png) | [![DSH 插件市场](images/plugin-market.png)](images/plugin-market.png) |
| **MCP 工具配置** | **Skills 目录与导入** |
| [![MCP 工具](images/mcp-tools.png)](images/mcp-tools.png) | [![Skills 管理](images/skills.png)](images/skills.png) |

## 核对改动

示例仓库的 `feature/dark-mode` 分支同时修改了说明文档和主题样式。提交前逐项检查变更及历史。

[![Git 文件列表、代码差异与提交历史](images/git.png)](images/git.png)
