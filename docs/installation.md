# 安装与升级 · Windows x64

## 选择下载项

只从 [lorzenmei/pix-h 的 Releases](https://github.com/lorzenmei/pix-h/releases) 下载。找到 `v0.9.95` 后展开 **Assets**，下载同一版本的 `Pix-H_V0.9.95.exe` 和 `SHA256SUMS.txt` 到一个空目录。如果没有这两项，说明此渠道暂未提供可验证的便携包，请等待发布或[从源码运行](development.md)。GitHub 自动生成的 Source code 压缩包不是安装程序。

便携版内含桌面界面和 Python Web Host，无需自行构建前端。**便携不等于完全离线或零配置**：AI 对话需要另装 Node.js、Pi CLI 并配置模型。部分 MCP 工具还需要本机 Python、第三方软件或其他外部服务。使用 Git 面板需安装 Git。

## 可选依赖

- **音视频**：社区包不附带独立 FFmpeg。需要大文件转码或视频抽帧时，从 [FFmpeg 官网](https://ffmpeg.org/download.html)选择可信构建，按其许可使用。将含 `ffmpeg.exe`、`ffprobe.exe` 的目录加入用户 PATH，在新终端运行 `ffmpeg -version` 和 `ffprobe -version` 检查后重启 Pix-H。Electron 自带的 DLL 不能替代这两个命令。
- **PDF**：社区包不内置 PyMuPDF。当工具依赖 PyMuPDF 进行本地页面渲染时，需要先确认[许可条件](../THIRD_PARTY_NOTICES.md)，再在实际运行该工具的独立 Python 环境配置。外部 Python 包不会自动注入冻结的 Web Host；可使用支持原生 PDF 的模型，或在已配置的源码环境运行。发送文件前请核对数据权限。

## 运行前校验

在保存两个文件的目录打开 PowerShell：

```powershell
$file = 'Pix-H_V0.9.95.exe'
$lines = @(Get-Content -LiteralPath .\SHA256SUMS.txt | Where-Object {
    $_ -cmatch '^[0-9a-fA-F]{64}  Pix-H_V0\.9\.95\.exe$'
})
if ($lines.Count -ne 1) { throw '缺少唯一匹配的校验记录' }
if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $lines[0].Substring(0,64)) {
    throw '文件与发布记录不符，请勿运行'
}
'校验一致'
```

哈希用于核对文件一致性，不是代码签名。若下载来源可疑、系统报警或校验失败，停止运行并核实来源，不要关闭系统防护。

## 首次启动与升级

1. 把 EXE 保存在自己有写权限的本地目录，双击运行。首次解包需要时间，不要连续启动多个副本。
2. 打开 **帮助 → 安装 / 配置向导**。按[快速开始](quick-start.md)检查 Node.js、npm 和 Pi，配置模型。无需管理员权限的工作请使用普通账户。
3. 「便携」只描述交付形式。会话、草稿、插件及配置会写入用户目录；删除 EXE 不等于清除数据。已有 Pi 用户请先备份 `~/.pi/` 和 `~/.agents/skills/`，不要把备份发到 Issue。
4. 升级前先完成或停止任务，从托盘选择 **彻底退出 Pix-H**（关闭窗口可能只是隐藏），备份数据，验证新版后再替换。保留旧版和备份，避免两个版本同时写入同一配置。

遇到空白页或无法运行时，记录 Windows 和 Pix-H 版本、是否能打开向导、重现步骤，提交[脱敏反馈](https://github.com/lorzenmei/pix-h/issues/new/choose)。疑似漏洞按[安全策略](../SECURITY.md)处理。
