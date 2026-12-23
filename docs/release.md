# Windows 社区版发布检查表

**默认不发布。** 工作区构建、自动冒烟或 CI 通过都不代表已经获得分发许可。以下每项应在发布审查中记录负责人、提交 SHA、环境、证据和结论。任一项不通过，停止在本地；公开仓库的 Actions artifact 也属于可下载文件。

## 一、本地候选包

- [ ] 在新目录从公开仓库检出审核提交。确认 `git status --short` 为空，检查远端、`src/core/version.py`、更新日志和[双语文案](releases/v0.9.95.md)一致。不要沿用旧目录、缓存的 EXE、`assets/bin` 或内部工程产物。
- [ ] 按[开发说明](development.md)安装依赖、测试和构建。记录 Python、Node、npm、Pi、锁文件、`pip freeze` 与打包工具版本。安装范围可能随时间漂移，复核实装依赖。
- [ ] 用全新副本运行 `build_web.bat electron onedir`。核实 Web UI、PyInstaller、冻结 Host 的 `--check-startup` 和 Electron 各步成功。打包会清理中间目录，清理前保留文件清单或另行解包检查。
- [ ] 检查 ASAR、Host 归档、资源与元数据，排除 `.env`、认证文件、私有地址、用户目录、个人对话、密钥、内部素材和无关缓存。先将待发布文件加入 Git 索引，`python scripts/check_community.py` 只查已跟踪路径中的常见凭据模式和 Markdown 本地链接目标，不查压缩包、图片、远端 URL 或锚点，不能替代人工审核。
- [ ] 按[第三方声明](../THIRD_PARTY_NOTICES.md)完成物料清单、许可与品牌审查。确认没有独立 FFmpeg、旧压缩副本或 MuPDF 库，并分别核验 Electron DLL、可选 PyMuPDF 调用路径、插件和运行时，提供所需许可原文、版权、NOTICE、补丁及对应源码。若需额外交付物，先调整打包和上传路径，不能只发 EXE 和校验文件。
- [ ] 在隔离账户运行 `python scripts/smoke_portable.py --startup-only` 和 `python scripts/smoke_portable.py`。脚本使用测试替身，不能当作真实模型验证或产品演示。
- [ ] 在未预装开发工具的干净 Windows x64 环境，从普通用户启动，验证引导、安装 Pi、配置低权限测试密钥、真实对话、文件回退、插件启停、蓝图、托盘退出和再次启动。复核签名状态和系统安全提示。

## 二、人工批准与草稿

[CI](../.github/workflows/ci.yml) 每次 push / PR 运行，前端任务由 [frontend.yml](../.github/workflows/frontend.yml) 提供。[发布工作流](../.github/workflows/release.yml) 只接受手动触发，**不会建标签、推送代码或自动公开发布**。

1. 确认以上检查通过，更新发布记录。由维护者将审核后的同一提交置于 `main` 和受保护的 `v0.9.95` 标签。为 `community-release` 环境配置必须审核者及分支限制。若仓库不支持审核保护，不启用此路径，改为线下复核。
2. 只有二进制可以分发后才设置仓库变量 `PIX_RELEASE_REVIEWED_SHA` 为审核过的完整提交 SHA。在 `main` 手动选择 **Windows release draft**，输入 `v0.9.95` 并确认许可。未配置变量、版本或标签不匹配将失败。发布后清空变量。
3. 工作流重跑 CI 并重新构建、校验和保留 3 天候选 artifact。**重新构建不是逐字节复现**：在环境审批前，下载实际候选并重做上面的包审计和干净环境验证，确认版本和 SHA。若依赖不可控或未经批准的包可能进入公开 artifact，不运行该工作流。
4. 审核通过才由独立的写权限任务创建 GitHub **草稿**。复核附件、双语文案、许可证与对应源码，确认标签没变。若已有草稿，不覆盖或重发。由维护者手动选择正式发布；源码 zip 和 tar.gz 由 GitHub 提供。

## 三、发布后从远端回验

用无缓存的独立空目录下载正式发布的两项附件，执行[安装指南](installation.md)的 SHA-256 校验，另与审批时保存在独立位置的哈希比较。GitHub CLI 示例：

```powershell
gh release view v0.9.95 --repo lorzenmei/pix-h --json tagName,isDraft,isPrerelease,assets
gh release download v0.9.95 --repo lorzenmei/pix-h --pattern 'Pix-H_V0.9.95.exe' --pattern 'SHA256SUMS.txt' --dir verify-v0.9.95
Get-FileHash .\verify-v0.9.95\Pix-H_V0.9.95.exe -Algorithm SHA256
```

确认匿名下载和源码归档可用。若校验不一致，暂停分发、通知用户、保留证据并调查；不要静默替换同版本的二进制。
