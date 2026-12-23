# 从源码运行与构建

目标环境：Windows x64、Python 3.11、Node.js 24（含 npm）、Git。与模型对话还需要 [Pi CLI](quick-start.md) 和可用的服务商；编译前端不需要模型密钥。以下 PowerShell 命令从仓库根目录运行。建议用短路径和独立账户，避免 Windows 路径过长或覆盖日常配置。

## 安装与自检

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pip check
npm --prefix web-ui ci
npm --prefix desktop-electron ci
npm --prefix web-ui run build
python main.py --selfcheck-imports
```

只运行浏览器版时可换用 `requirements.txt` 并省略桌面依赖。无法激活环境时，可直接用 `.\.venv\Scripts\python.exe` 代替 `python`。检查最后一行 `SELFCHECK: PASS`，并另看 esbuild、FFmpeg 探测结果。若 npm 提示安装脚本被阻止，先核对锁文件与具体包；例如 Electron 缺少二进制时，审核后可执行 `node desktop-electron/node_modules/electron/install.js`，不要全局放开所有脚本。

## 运行与调试

| 目标 | 命令 | 说明 |
| --- | --- | --- |
| 常规启动 | `python main.py` | 优先运行根目录同版本便携包，其次解包版、开发版 Electron，最后回退浏览器 |
| 直接调试桌面壳 | `npm --prefix desktop-electron start` | 避免误用旧 EXE；先构建前端，主进程见 `desktop-electron/main.cjs` |
| 本地浏览器 | `python main.py --web` | 默认打开 `http://127.0.0.1:3088`；可加 `--port 3090` |
| 前端热更新 | 终端一 `python main.py --web --no-open`，终端二 `npm --prefix web-ui run dev` | 打开 Vite 打印的地址，默认 5173；API、插件和 WebSocket 代理到 3088 |

用浏览器开发者工具检查 Network 中的 API 和 WebSocket，**不要分享未脱敏的请求**。调试后停止两个终端，桌面版从托盘彻底退出。参见[架构和目录](architecture.md)。

## 验证

```powershell
$env:PYTHONUTF8 = '1'
python -m compileall -q main.py pix_web_main.py src scripts tests assets/mcp
python -m unittest discover -s tests
npm --prefix web-ui run build
node --test --test-concurrency=1 "tests/*.test.mjs" "web-ui/tests/*.test.mjs" "desktop-electron/tests/*.test.cjs"
python scripts/check_community.py
```

前端构建包含 `tsc --noEmit` 和 Vite；Electron 测试要求桌面依赖和已构建的 UI，部分测试需要交互桌面或可选上游插件。检查跳过与失败原因，不能把未运行视为通过。不要在带有真实凭据的会话运行不可信 PR。

## Windows 打包

首次打包请先安装 Python 3.11 x64 和 Node.js 24（含 npm），确保终端能找到 `python` 或 `py`、`node` 和 `npm`。双击根目录 `build_web.bat`，按回车选择默认 `onedir` 即可。脚本会先调用 `scripts\setup_venv.bat` 创建或复用仓库的 `.venv`，按 `requirements-dev.txt` 补装缺失依赖，检查 PyInstaller；缺少前端或桌面关键工具时会按对应锁文件执行 `npm ci`。首次运行需联网或具备相应缓存，不需要安装 PySide6。

如果双击运行失败，窗口会暂停显示错误。也可以在 PowerShell 中运行 `.\build_web.bat all onedir *> build_web.log` 保留完整日志。只想修复 Python 环境时运行 `.\scripts\setup_venv.bat`。若报缺少仓库源文件，请从同一版本恢复提示的路径，不要混用其他版本的目录。

版本只改 [src/core/version.py](../src/core/version.py) 的 `__version__`，不加 `V`。`desktop-electron/build.cjs` 从这里读取文件名，并将类似 `0.9.46h` 的后缀转成 Electron 元数据 `0.9.46-h`。根目录 `package.json` 只同步展示版本，不控制打包。

```powershell
.\build_web.bat web onedir
.\build_web.bat electron onedir
```

上面是两种独立选择：前者输出 `pix_web_V0.9.95\pix_web_V0.9.95.exe` 及依赖目录，后者输出根目录单个 `Pix-H_V0.9.95.exe`。第二个参数只控制 Python Host，可改为 `onefile`；省略会交互询问。`all` 还会清理 Web 中间产物。构建会覆盖旧输出，请在干净副本操作。出现 `_new.exe` 时先退出旧实例，排除旧包混入后重新构建。

社区构建会忽略旧 `assets/bin` 的 FFmpeg 缓存，并收集可用的第三方许可原文。若提示 Web 包版本或许可文件不匹配，先核对锁文件和模块来源，再运行 `npm --prefix web-ui ci`。详见[可选依赖](installation.md)与[第三方声明](../THIRD_PARTY_NOTICES.md)。

构建成功不是分发许可。正式候选包必须按[发布检查表](release.md)重新核验。
