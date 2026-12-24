# Changelog

记录面向用户和开发者的变化。未发布条目不代表已提供下载；发布时将确认的条目移至相应版本并补充实际发布日期。

## [Unreleased] — V0.9.95 首次社区正式版准备中

### Added

- [顾问智能指挥](docs/workflows.md)：只读顾问规划、检查关键操作、核验阶段、纠正重复失败并在交付前审阅答复。仅由当前模型执行，支持对话独立设置、三档及自定义预算、共享计划和分角色用量。
- 侧栏新增对话管理、置顶与收藏、按工程批量归档及清理、占用空间预览和回收站。普通删除可恢复，彻底删除仅处理确认范围内的会话记录，不删除工程目录或代码。
- 中英文首页、安装与模型配置指引、贡献指南、安全策略、路线图和第三方分发核查记录。
- GitHub Issue 表单、PR 模板、源码与前端 CI，以及需人工审核的 Windows Release 草稿流程。

### Changed

- 顾问请求单独脱敏并保留工具日志首尾和可用退出码。默认不跨供应商发送对话，请在顾问设置中显式授权或选择同供应商模型。
- Pix-H 自有代码改用 [MIT License](LICENSE)，允许商业使用、修改和再分发。历史版本仍按随附许可使用，第三方组件保留各自许可。
- 社区包不再捆绑独立 FFmpeg，也不自动安装 PyMuPDF 或 imageio-ffmpeg。需要媒体转码或 PDF 渲染时，请参阅[可选依赖说明](docs/installation.md)。
- 打包前检查本地虚拟环境并按锁文件恢复缺失的前端和桌面工具；失败时保留错误提示。
- 将原首页的桌面工作流、蓝图、插件和构建说明移至 `docs/`，区分源码运行与便携包下载。

### Fixed

- 修复切换顾问模式时残留工具、同轮核验和巡检重复调用、失败的核验无法以原里程碑重试，以及长日志末尾的失败摘要被裁掉的问题。
- 恢复 dsh-pet 的独立桌面窗口：嵌入宿主不再强制禁用桌面 Helper，切到「仅桌面」后女仆可正常显示，退出 Pix 时 Helper 随宿主结束。
- 统一工作台加载状态文案，修正完整冒烟测试对设置面板、编辑器和任务中心的旧定位。
- 更新 Electron 完成通知的 `app.getPath` 模拟、截图移除按钮选择器，以及启动画面和状态栏的旧文案断言。
- 网关的常规测试不再依赖可选的上游测试工具；定时任务测试使用独立模型配置，Cordis 测试为冷启动留出更长等待时间。

## [0.9.94] — 首次社区源码基线（非二进制发布公告）

### Added

- [c49dce7](https://github.com/lorzenmei/pix-h/commit/c49dce7) 引入 Pix-H 0.9.94 桌面与 Web 源码、插件兼容层、任务编排、测试和 Windows 构建脚本。

### Changed

- [aad79c9](https://github.com/lorzenmei/pix-h/commit/aad79c9) 以 Pix-H Community License 1.0 及中文译文替换原许可；[55c7d66](https://github.com/lorzenmei/pix-h/commit/55c7d66) 在首页说明授权边界。
- [cba9c1d](https://github.com/lorzenmei/pix-h/commit/cba9c1d) 标明当前独立维护者和早期贡献者。

此版本为公开仓库记录起点，不把导入前的内部改动推断为该版本的独立修复。发布状态以 [Releases](https://github.com/lorzenmei/pix-h/releases) 为准。
