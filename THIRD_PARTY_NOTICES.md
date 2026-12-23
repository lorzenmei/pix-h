# Pix-H 第三方组件声明 / Third-Party Notices

**适用范围：V0.9.95 社区版打包策略。二进制分发核查尚未通过。**

Pix-H 自有代码采用 [MIT License](LICENSE)（[中文参考译文](LICENSE_CN.md)）。这不改变第三方代码、素材和服务的许可，也不表示已取得第三方品牌授权。下文的历史记录按当时的版本和许可理解。

## V0.9.95 的交付边界

- 默认安装清单不再要求 PyMuPDF、imageio-ffmpeg。社区构建不从开发机或旧的 `assets/bin/` 采集独立 FFmpeg，不随包提供 PyMuPDF 或 MuPDF 原生库。使用者可按[可选依赖说明](docs/installation.md)评估另装。外置不是对组合许可或使用授权的结论。
- 保留 Electron 自带的 `ffmpeg.dll` 和 Chromium 声明，必须单独复核其义务。Web Host 与桌面包收集本文件及 Pix-H 许可证；[许可收集脚本](scripts/community_notices.py) 还将 CPython、指定 Python 依赖树的可用许可文件，以及 Web 生产依赖、esbuild、Vite 的许可文件放入 Host 的 `notices/`。它不是完整的物料清单，也不能替代适用的源码交付。
- 以下版本、哈希及清单是 **0.9.94 的历史审查快照**，用于识别风险，并非 0.9.95 的成品清单或放行记录。每次发行都应对照实际下载件重新审核。

## 0.9.94 审查基线

第三方代码、图标、数据、运行时和服务分别适用其原许可或服务条款。[当时的 Pix-H Community License §11](https://github.com/lorzenmei/pix-h/blob/c49dce7/LICENSE)不改变第三方独立授予的权利，包括其允许的商业使用与再分发。提及名称仅用于识别，不表示合作、背书或取得商标、专利、改编、再许可或商业授权。下列署名摘自对应版本的许可文件、源码或元数据；标为「作者」的项目不是版权归属结论。

核对基线：`c49dce7` 导出源码、[版本定义](src/core/version.py)、两份锁文件的 `npm ci` 环境、安装开发依赖的 Python 环境、打包日志及 **288 个文件名的 Windows 解包清单**。该候选为 Electron portable + onedir 后端；本文件未随该次构建打包。清单不展开 `app.asar`、PYZ、`base_library.zip` 或原生静态依赖，不能代替完整物料清单或发布验收。

**已在清单中确认：**

- 桌面层含 `LICENSE.electron.txt`、`LICENSES.chromium.html`、`ffmpeg.dll`、`resources/app.asar` 和 `resources/backend/pix_web_V0.9.94.exe`。
- 后端 `_internal/` 含 `bin/ffmpeg.exe.gz`、`bin/esbuild.exe`、Mermaid 及其许可、Web UI、插件、MCP 脚本、`certifi/cacert.pem`、`python311.dll`、`libcrypto-3.dll`、`libssl-3.dll`、`libffi-8.dll`、`sqlite3.dll`、UCRT、`VCRUNTIME140.dll`，以及 aiohttp、Crypto、cryptography、PyYAML 等原生模块。未见独立 `fitz`、PyMuPDF、MuPDF 库文件，仍须查归档和调用路径。
- Python 包中可见 attrs、cryptography、semantic-version、websockets 的许可文件；未见完整 CPython、Web 依赖、独立 FFmpeg 和 esbuild 许可集，亦未见对应源码交付说明。

## 发布前必须解决的问题

| 范围 | 证据与未决事项 | 放行条件 |
| --- | --- | --- |
| 源码和二进制 | 仓库已含 Mermaid 压缩 JS、图像、插件移植及适配片段。公开 Git、源码归档与提供浏览器 JS 下载本身也可能构成分发。 | 核对原始版本、嵌入依赖、署名及复制／改编权；许可不清的材料取得许可或移除、替换。不能只检查 EXE。 |
| PDF 功能 | PyMuPDF 包级声明与文件头不一致；冻结排除不等于不存在组合或用户本地调用。 | 明确版本和适用许可、组合范围与使用方式；未解决前不随包交付相关代码或库，不承诺有商业授权。 |
| 独立 FFmpeg | 0.9.94 候选包含启用 GPL 的静态构建。0.9.95 已删除采集逻辑。 | 验证最终 EXE、压缩副本及启动释放路径；独立审核 Electron DLL。 |
| Web、桌面与后端 | 0.9.95 收集本文件，仍需核对完整第三方许可目录。冻结字节码、压缩、内嵌、只发布一个 EXE 均不能代替通知和源码义务。 | 对照最终文件、嵌入代码及原生依赖补齐许可、NOTICE、变更说明和适用源码；验证接收者能实际取得。 |

## 一、仓库已有的资源和外部集成

### Mermaid

- [mermaid.min.js.gz](assets/uml/mermaid.min.js.gz) 解压后的 `getVersion` 数据和绘图调用均显示 **12.3.0**，不是 Web UI 锁文件中的 npm 依赖。压缩文件 SHA-256：`d985a520750534a44298adf60f667f42605ef500825ba5c890cff02ce0917df0`。需再比对上游发行件及改动。
- **MIT — Copyright (c) 2014 - 2026 Knut Sveidqvist**。保留随附的[完整许可](assets/uml/mermaid.LICENSE.txt)及 JS 尾部 `Bundled license information`；[后端](src/core/mermaid_engine.py)可展开该资源，[Web 路由](src/server/pix_features_routes.py)也可单独提供 JS。压缩包与浏览器交付均须使许可可得。
- 包内注释另列 **DOMPurify 3.4.17**（Cure53 and other contributors，Apache-2.0 / MPL-2.0，核对该版许可选项；不同于 Web UI 的 3.5.0）、regenerator-runtime（© 2014-present Facebook, Inc.，MIT）、Lodash ES 自定义构建（标注 4.18.1，OpenJS Foundation and other contributors，MIT；基于 Underscore.js 1.8.3，Jeremy Ashkenas、DocumentCloud、Investigative Reporters & Editors）。
- Cytoscape 内嵌注释还列出 Ralf S. Engelschall（2013–2014）、基于 jQuery 的事件代码、Gaetan Renaudeau、Koen Bok 等 MIT 片段。注释不是完整依赖清单，须按对应 Mermaid 构建还原其余依赖、完整许可及可能的 NOTICE，不能用 Mermaid 的 MIT 一并覆盖。

### 插件、品牌和外部程序

- `assets/deepseek-dsh.png` 经 [DeepSeekIcon.tsx](web-ui/src/components/DeepSeekIcon.tsx) 引用，与已有 `web-ui/dist/assets/deepseek-dsh-M2kmvcz2.png` 内容相同。须核查图像来源、复制权和品牌使用规范。`assets/web_plugins/dsh-pet.tsx` 自述为移植，`dsh-shell-wallpaper.tsx` 自述为替代实现；「不加载上游运行时」不能证明代码、画面、文案、角色或素材的权属。连同 `assets/extensions/`、`src/dsh_sidecar/`、内置 Skills、图标及测试素材逐项留存来源和修改记录。兼容 DeepSeek Harness 不等于取得其插件或素材授权。
- **Pi Coding Agent**：[上游仓库](https://github.com/earendil-works/pi)。本机外部 `@earendil-works/pi-coding-agent` 和其 `@earendil-works/pi-ai` 的 `package.json` 均为 **1.11.0 / MIT / 作者 Mario Zechner**。[Pi v1.11.0 原始许可](https://github.com/earendil-works/pi/blob/v1.11.0/LICENSE)的版权声明及 MIT 正文见下方附录。两个锁文件未锁定它们；[Pi 后端](src/core/pi_backend.py) 调用另装 CLI，也识别旧作用域 `@mariozechner`。安装向导或更新可取得其他版本，不表示将 Pi 完整包嵌入 EXE。扩展会导入 Pi，且 [plugin_runtime.py](src/plugins/plugin_runtime.py) 含匹配、替换本地 JS 的代码。须核对所复制片段及修改权限，按实际版本保留原版权、MIT 全文及嵌入依赖声明，不能用作者字段替代。
- 同一文件还涉及本机 Codex、`@oai/sky` 及其适配片段，须独立审核复制、修改与使用条款，不沿用 Pi 的许可。`assets/pix-gitlens/` 存在于源码树，但未被 spec 整目录列入；其 VS Code Server / GitLens 集成、系统 Node.js、Git、隧道工具、市场插件、模型 API、价格和模型目录数据等按实际取得方式另核。不得据此假定可代用户接受条款、镜像、修改或再分发。

## 二、Web UI 与桌面组件

[Web 锁文件](web-ui/package-lock.json) 有 163 个非根包位置，[桌面锁文件](desktop-electron/package-lock.json) 有 319 个，含开发、可选、嵌套和非 Windows 项，不是随包文件数。[构建脚本](build_web.bat) 也可复用已有依赖，重建时须重新核对。

### 浏览器资源

本地已有 `web-ui/dist/`：20 个 JS、13 个 CSS、1 个 HTML 和 1 个 PNG。主文件 `index-uyBOweBz.js` 可见 React、Scheduler、Lucide、DOMPurify 许可注释及 CodeMirror、KaTeX、Marked、modulepreload 等代码特征。下表版本按 lock，署名按 `web-ui/node_modules` 对应包的 `LICENSE*` 或源码；**依赖树内不代表全部代码均保留在产物中**。按后文许可要求保留原文，包括被压缩器移除的署名。

| 直接依赖及相关项 | 许可与署名 |
| --- | --- |
| `react`、`react-dom` 19.3.1；`scheduler` 0.28.0 | MIT — Meta Platforms, Inc. and affiliates. |
| `@codemirror/commands` 6.11.2、`state` 6.7.6、`view` 6.44.2、`language` 6.13.1、`streamparser` 6.0.0 | MIT — 2018–2021 Marijn Haverbeke and others |
| `@lezer/common` 1.5.7、`highlight` 1.2.5、`lr` 1.4.13；`style-mod` 4.1.5；`w3c-keyname` 2.2.8 | MIT — Marijn Haverbeke and others（分别为 2018、2018、2016） |
| `@marijn/find-cluster-break` 1.0.4、`crelt` 1.0.7 | MIT — Marijn Haverbeke（分别为 2024、2020） |
| `dompurify` 3.5.0 | MPL-2.0 **OR** Apache-2.0 — Cure53 and other contributors；记录所选路径。另有 regenerator-runtime 的 Facebook MIT 声明。 |
| `katex` 0.16.47；依赖树中的 `commander` 8.3.0 | MIT — 2013–2020 Khan Academy and other contributors；2011 TJ Holowaychuk。当前 [Markdown 渲染](web-ui/src/components/markdown.ts) 使用 MathML，现有 dist 未见独立字体；若改带字体另核。 |
| `marked` 15.0.12 | MIT — 2018+ MarkedJS、2011–2018 Christopher Jeffrey。`LICENSE.md` 另有 Markdown © 2004 John Gruber 的三条款声明，见附录。 |
| `lucide-react` 0.469.0 | ISC — Lucide Contributors 2022；源自 Feather 的部分属 Cole Bemis 2013–2022（MIT），保留两者。 |

### 工具不一定只在构建时使用

| 组件 | 许可、署名及打包边界 |
| --- | --- |
| `typescript` 5.9.3；`@types/react`、`@types/react-dom` 19.3.0、`@types/trusted-types` 2.0.7 | Microsoft Corporation；TypeScript 为 Apache-2.0，保留其 `LICENSE.txt`、`ThirdPartyNoticeText.txt`（如再分发）；类型包 MIT。脚本执行 `tsc --noEmit`，不是整套编译器随包的证据。 |
| `vite` 6.4.6、`@vitejs/plugin-react` 4.7.0 | MIT — 2019-present VoidZero Inc. and Vite contributors；2019-present Yuxi (Evan) You and Vite contributors。核查注入的预加载辅助代码；Vite `LICENSE.md` 另含打包依赖。`caniuse-lite` 1.0.30001826（作者 Ben Briggs）为 CC-BY-4.0，若分发相关数据须署名、标许可和变更。 |
| `esbuild`、`@esbuild/win32-x64` 0.24.2 | MIT — 2020 Evan Wallace。spec 检测并复制顶层 `web-ui/node_modules/@esbuild/win32-x64/esbuild.exe` 至 `bin/`，不是 Vite 内层 0.25.12。候选 SHA-256 `9007da27595b0f2961ef657d200bfa69fbe89bd3f4930ab017ed066a10231921`，内有 `go1.23.1`；另核 Go Authors 的 BSD 许可及内嵌依赖，不能只附 esbuild MIT。 |
| `electron-builder` 26.18.0 | MIT — 2015 Loopline Systems。构建工具本身与便携启动器、NSIS 插件、解包代码分开盘点；如有嵌入或复制的工具代码，按实际版本履约。 |

### Electron 的运行时与第二套 FFmpeg

[桌面配置](desktop-electron/package.json) 与 [构建入口](desktop-electron/build.cjs) 选择 Windows x64 portable，应用脚本进入 ASAR，`dist_web_sidecar/**` 进入 `resources/backend`，另带品牌图。Electron 虽列为开发依赖，**运行时是分发对象**。

本地缓存 `electron-v35.7.5-win32-x64.zip` 的 SHA-256 为 `b87b2d6167845ece1d373eb37f5ce49868a07ec90203de44b6bd415d6c673c6d`，与按桌面 lock 的 `integrity` 校验的 `electron` npm 包内 `checksums.json` 相符。这是输入证据，不是最终 EXE 校验值。

- **Electron 35.7.5 — MIT**，Copyright (c) Electron contributors；Copyright (c) 2013-2020 GitHub Inc. 保留 ZIP 的 `LICENSE`（锁定的 `app-builder-lib` 有更名为 `LICENSE.electron.txt` 的逻辑）和完整 `LICENSES.chromium.html`。后者可见 Chromium、Node.js、V8、Skia、libvpx 等条目，不能用 Electron 的 MIT 代替。另核 `d3dcompiler_47.dll`、EGL/GLES、Vulkan、SwiftShader、ICU 等文件及各自再分发条件。
- 该 ZIP 内 **`ffmpeg.dll`** 的 SHA-256 为 `99fbd8bd11696e24479d22e29b490c7e96c7d9875ab4392ff12307ddfb5a9503`。Chromium 声明列出 FFmpeg 默认 LGPL-2.1-or-later 及可选 GPL 等情形，不能据此断定 DLL 实际配置。核实源码修订、补丁、编译选项、组合方式及是否被替换。适用 LGPL 时，按具体版本履行声明、许可、对应库源码、替换或重新链接、允许为调试修改而反向工程等要求。**删除独立 EXE 不会删除此 DLL。**

## 三、后端、原生组件与文档工具

[requirements.txt](requirements.txt) 含范围约束，不是完整锁；[开发依赖](requirements-dev.txt) 另指定 PyInstaller。以下是 `.venv/pyvenv.cfg`、`Lib/site-packages/*.dist-info/{METADATA,LICENSE*,LICENCE*,COPYING,licenses/}` 与包内文件的本地快照，**不是 EXE 内已确认的版本**。

[PyInstaller spec](pix_web.spec) 同时支持 onedir 和 onefile，收集 `web-ui/dist`、`assets/{extensions,web_plugins,skills,phone,mcp,uml}`、`src/dsh_sidecar`、选定 `src/core` 源文件、图标和 `skills_catalog.json`，显式 `copy_metadata('semantic-version')`。数据目录与 Python 导入分析是两条路径；前者含脚本，不保证其依赖均进入 PYZ，后者也不保证保留 `.dist-info`、许可和第三方通知。

### 两项需要单独判断的许可

**1. FFmpeg 可执行文件与 imageio-ffmpeg**

- `imageio-ffmpeg` **0.8.2** 的 Python 包为 BSD-2-Clause，Copyright (c) 2019-2025, imageio。该许可不覆盖它提供的 FFmpeg 二进制。旧版 0.9.94 的 spec 优先使用已有 `assets/bin/ffmpeg.exe`，缺失时尝试从 `imageio_ffmpeg.get_ffmpeg_exe()` 复制，再生成或复用 `ffmpeg.exe.gz`。本次构建目录中的 EXE、解压后的 `.gz` 与下列 wheel 所装 EXE 的 SHA-256 相同。`excludes` 排除 `imageio_ffmpeg` **不会阻止该路径**。运行时 [model_capabilities.py](src/core/model_capabilities.py) 会展开并调用独立程序，也支持外部查找。
- 本地 wheel 所装 `imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe`，SHA-256 `3256173f3f8bffd7df12227c68adf68025edb1832273a9530688a7bb1ed8edec`。静态字符串显示 `9.0.2-essentials_build-www.gyan.dev`、the FFmpeg developers、`GPL version 3 or later`、`--enable-gpl --enable-version3 --enable-static`、`--enable-libx264`、`--enable-libx265`、`--enable-libxvid` 等。**按 GPL-3.0-or-later 处理，不按默认 LGPL 或包装器 BSD 放行。** `IMAGEIO_FFMPEG_EXE`、PATH、缓存可能改变来源；须以成品解压后的文件复验。
- 若分发，按 [GPLv3 §§4–6、10](https://www.gnu.org/licenses/gpl-3.0.html) 等适用条款保留版权、许可全文、免责和变更记录，提供与该构建匹配的完整对应源码（含所需静态依赖、修改、构建和安装脚本）。例如网络发布按 §6(d) 在同一下载处明确提供无额外费用的对应源码访问，并保障其持续可用；仅给项目首页、通用源码包或 Pix-H 的源码链接不够。另核各编解码库许可与专利。独立进程是否属于单纯聚合需按实际集成判断，不得将额外限制附加到 GPL 覆盖部分，也不能仅因同包就断定整个项目适用 GPL。参见 [FFmpeg Legal](https://ffmpeg.org/legal.html)。

**2. PyMuPDF / MuPDF**

- `pymupdf` **2.3**，其 `mupdf_info.py` 报 MuPDF **1.28.7**，有 `_mupdf.pyd`、`mupdfcpp64.dll`。`METADATA`、`COPYING` 写明 **GNU AGPL 3.0 或 Artifex 商业许可**，附 `licenses/GNU_AFFERO_GPL_3.0.txt`；但本地 `pymupdf/__init__.py` 文件头写 `SPDX-License-Identifier: GPL-3.0-only`。应向 [Artifex](https://artifex.com/licensing) 核实具体版本、逐文件范围、原生代码及模型权利，不能自行选取较宽松解释。未核实任何商业授权。`pymupdf4llm` 与 `pymupdf_layout` 2.3 元数据称其为空占位包，实际功能并入主包，不表示相关代码免许可。
- [文档 MCP](assets/mcp/artifacts_mcp_server.py) 与 `src/core/model_capabilities.py` 有实际导入；[插件运行时](src/plugins/plugin_runtime.py) 可选本机 Python 或冻结宿主。spec 排除了 `fitz`、`pymupdf`，但仍复制调用脚本。[PDF Skill](assets/skills/pdf/SKILL.md) 仅在所需运行库可用时支持相应功能。检查 PYZ、DLL、数据、模型、安装路径和用户另装情况下的组合关系。
- 若按 [AGPLv3](https://www.gnu.org/licenses/agpl-3.0.html) 分发覆盖作品，须满足许可、完整对应源码、不得附加限制等义务；修改版本向远程用户提供网络交互时还须核查 §13 的源码获取要求。若义务延伸至组合部分，不能只附 MIT 声明解决。须在明确兼容的方案、取得覆盖实际用途的书面许可、移除或替换之间作出决定；不能仅以动态导入或用户另装推定不适用。

### 运行时和直接依赖

| 组件与本地版本 | 许可与归属线索 | 分发时检查 |
| --- | --- | --- |
| CPython 3.11.9 | PSF License Version 2 及历史条款；Python Software Foundation、BeOpen、CNRI、Stichting Mathematisch Centrum 等 | 带上对应发行版完整 `LICENSE.txt`、适用变更摘要，逐一核对解释器 DLL、标准库、OpenSSL、SQLite、压缩库和 Microsoft 运行库的声明与再分发资格。 |
| PyInstaller 6.22.3（构建日志、`licenses/COPYING.txt`） | GPL-2.0-or-later + Bootloader Exception；2010–2023 PyInstaller Development Team、2005–2009 Giovanni Bajo、2002 McMillan Enterprises, Inc. | [例外](https://pyinstaller.org/en/stable/license.html)针对将编译的引导器及相关文件与其他程序组合分发，不豁免工具修改、单独分发或第三方依赖的义务。运行时钩子及部分附加模块另适用 Apache-2.0。 |
| `aiohttp` 3.14.5 | Apache-2.0 **AND** MIT — aio-libs contributors；内嵌 llhttp © 2018 Fedor Indutny | 两份均保留，含 `licenses/vendor/llhttp/LICENSE`。 |
| `certifi` 2026.11.20 | MPL-2.0；作者 Kenneth Reitz；Mozilla 根证书数据 | 连同实际 CA bundle 保留 `LICENSE` 来源及 MPL 声明，提供对应源码。 |
| `PyYAML` 6.0.5 | MIT — 2017–2021 Ingy döt Net；2006–2016 Kirill Simonov | 另核 `_yaml` 与 LibYAML。 |
| `semantic-version` 2.10.0 | BSD-2-Clause（按 `LICENSE` 两项条件）— The python-semanticversion project | 核对复制的元数据是否含完整许可。 |
| `psutil` 7.2.2 | BSD-3-Clause — 2009 Jay Loden, Dave Daeschler, Giampaolo Rodola | 包括 Windows 原生模块。 |
| `lark-oapi` 1.7.5 | MIT — 2023 Lark Technologies Pte. Ltd. | spec 隐式导入 `lark_oapi.ws.client`，部分 API 排除；SDK 许可不代表服务授权。 |
| `pywebpush` 2.5.0、`py-vapid` 1.9.6（传递依赖、显式收集） | MPL-2.0；作者 JR Conlin | 保留文件头和该版源码获取说明，冻结为字节码亦须核查。 |
| `python-docx` 1.2.0、`python-pptx` 1.0.2 | MIT — 2013 Steve Canny | spec 排除 `docx`、`pptx`。 |
| `openpyxl` 3.1.5、`XlsxWriter` 3.3.7 | MIT — 2010 openpyxl；BSD-2-Clause — 2013–2026 John McNamara | 前者显式排除，后者须查实际导入。 |
| `reportlab` 5.2.0 | BSD 三条款（按随包措辞）— 2000–2026 ReportLab Inc. | spec 排除；另核字体、图像及原生库许可。 |
| `pypdf` 7.4.2、`pdfplumber` 0.11.11 | BSD-3-Clause — 2006–2008 Mathieu Fenniak，贡献含 2007 Ashish Kulkarni、2014 Steve Witham；MIT — 2015 Jeremy Singer-Vine | 未显式排除也不等于已收集；注意 PDFium 及其依赖。 |
| `Pillow` 13.0.0 | MIT-CMU — 1997–2011 Secret Labs AB、1995–2011 Fredrik Lundh and contributors、2010 Jeffrey 'Alex' Clark and contributors | spec 排除 `PIL`；如分发须保留随附多组件许可及名称使用限制。 |

### 本地传递依赖索引

以下按 `.venv` 元数据与许可文件分组，供与最终归档逐一比对。原生 wheel 可能再含不出现在 Python 依赖树的代码。

| 组件与版本 | 许可及归属线索 |
| --- | --- |
| `aiosignal` 1.4.0、`frozenlist` 1.8.0；`multidict` 7.3.0；`yarl` 1.25.1、`propcache` 0.5.4 | Apache-2.0 — 2013–2019 Nikolay Kim and Andrew Svetlov；aio-libs contributors；后两者作者 Andrew Svetlov。 |
| `aiohappyeyeballs` 2.7.1、`typing_extensions` 4.16.0；`attrs` 26.1.0 | 前两者 PSF-2.0，保留历史条款；后者 MIT — 2015 Hynek Schlawack and the attrs contributors。 |
| `requests` 2.34.2、`requests-toolbelt` 1.0.0；`urllib3` 2.8.1、`charset-normalizer` 3.5.3 | Apache-2.0 — Kenneth Reitz；2014 Ian Cordasco, Cory Benfield。MIT — 2008–2020 Andrey Petrov and contributors；2025 TAHRI Ahmed R. |
| `websockets` 15.0.1、`idna` 3.22、`httpx` 0.29.0、`httpcore` 1.0.9 | BSD-3-Clause — Aymeric Augustin and contributors；2013–2026 Kim Davies and contributors；2019 / 2020 Encode OSS Ltd。 |
| `anyio` 4.16.0、`h11` 0.16.0、`http_ece` 1.2.3 | MIT — 2018 Alex Grönholm；2016 Nathaniel J. Smith and other contributors；2015 Martin Thomson。 |
| `cryptography` 51.0.1、`cffi` 2.1.1、`pycparser` 3.12 | Apache-2.0 OR BSD-3-Clause（Individual contributors）；MIT-0（作者 Armin Rigo、Maciej Fijalkowski）；BSD-3-Clause（2008–2027 Eli Bendersky）。`cryptography` 的 `sboms/sbom.json` 列出 OpenSSL 4.1.1，另有 `cryptography-rust.cyclonedx.json`，须另核所列库。 |
| `pycryptodome` 4.8.0 | BSD-2-Clause AND Unlicense AND MIT，按各文件署名；保留 `licenses/LICENSE.rst` 和 `src/*/LICENSE`，核对内嵌子项目的许可选项。 |
| `et_xmlfile` 2.0.0、`lxml` 6.2.1 | MIT — 2010 openpyxl，另见 `LICENCE.python`；BSD-3-Clause — 2004 Infrae 等，保留 `LICENSES.txt` 中 libxml2、libxslt 等独立声明。 |
| `pdfminer.six` 20260107、`pypdfium2` 5.16.0 | MIT — 2004–2016 Yusuke Shinyama；后者作者 pypdfium2-team，元数据列 BSD-3-Clause、Apache-2.0 和依赖许可。分别核对 `LICENSES/`、`BUILD_LICENSES/`、PDFium DLL 及适用的字体、图像库、数据声明。 |
| `networkx` 3.6.1、`numpy` 2.4.6、`onnxruntime` 1.32.0、`tabulate` 0.10.0 | BSD-3-Clause — NetworkX Developers；NumPy Developers（另有 0BSD、MIT、Zlib、CC0-1.0 及 wheel 内库）；MIT — Microsoft Corporation（作者）、Sergey Astanin and contributors。spec 排除 `numpy`，逐项确认其余文件、模型与加速库。 |
| `flatbuffers` 26.12.11、`protobuf` 7.37.1、`packaging` 26.4 | Apache-2.0（作者 Derek Bailey）；BSD-3-Clause（2008 Google Inc.）；Apache-2.0 OR BSD-2-Clause（Donald Stufft and individual contributors）。 |

构建日志确认 `pyinstaller-hooks-contrib` 2026.11（普通钩子 GPL-2.0-or-later，运行时钩子 Apache-2.0）。实际加入的 `pyi_rth_cryptography_openssl`、`pyi_rth_pkgutil`、`pyi_rth_multiprocessing`、`pyi_rth_inspect` 均为 Apache-2.0，© PyInstaller Development Team（分别为 2024、2021–2023、2017–2023、2021–2023）。构建环境另有 `altgraph` 0.17.5、`pefile` 2024.8.26、`pip` 24.0、`setuptools` 65.5.0（MIT）、`pywin32-ctypes` 0.2.3（BSD-3-Clause），不代表整包随附。

## 四、分发要求和验收

- **MIT、ISC、BSD**：按各版本保留版权、许可条件、免责及其他通知。BSD 二进制版在随附文档或其他材料中重现相应文本，三条款另禁止未经许可借名背书。MIT-CMU、PSF、CC BY 等按各自条款处理，不能统一替换为标准 MIT。
- **[Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0)**：附许可全文；修改过的文件显著注明变更，保留适用的来源、版权、专利、商标和署名通知；如原作附 `NOTICE`，按 §4 保留相关内容。
- **[MPL-2.0](https://www.mozilla.org/MPL/2.0/)**：保留通知，以 MPL 提供受覆盖文件及其修改的源码。交付可执行形式时告诉接收者如何合理、及时、以不高于分发成本的方式取得相应源码，不限制其源码权利。不等于要求所有独立文件采用 MPL。可从 [certifi](https://pypi.org/project/certifi/2026.11.20/#files)、[pywebpush](https://pypi.org/project/pywebpush/2.5.0/#files)、[py-vapid](https://pypi.org/project/py-vapid/1.9.6/#files) 核对候选来源；未验证链接可用性或源码与发行件一致性，不能用作已经履约的证明。
- **多许可**：`AND` 按组件和文件同时满足，`OR` 在相应授权范围内选择并记录路径。GPL、LGPL、AGPL 的具体要求见上文。许可不明、来源不明或权利冲突的内容应暂停分发。

发行负责人应按每个实际下载件逐项验收：

1. 记录提交、平台、工具链、实际安装清单、下载源与校验值。`build_web.bat` 会清理中间目录，须在清理前留存 `Analysis-*.toc`、`PYZ-*.toc`、`PKG-*.toc`、适用的 `COLLECT-*.toc`、sidecar、`win-unpacked` 清单；不能只看 requirements、lock 或排除项。
2. 解包复核最终便携 EXE、ASAR、后端归档、DLL/PYD、嵌套压缩文件、浏览器静态文件及首次启动后释放的副本。记录每项版本、文件路径、哈希、修改、版权、许可、NOTICE 和源码交付位置，核销多份 FFmpeg、MuPDF 及其依赖。对照实际成品重新生成物料清单。
3. 将适用声明、许可原文与获取对应源码的明确指引交到接收者手中；同时检查单文件、离线、浏览器及独立源码下载场景，不依赖临时目录、开发机 `.venv`、`node_modules` 或项目首页。对需要提供的源码验证可下载、版本匹配并可持续供应。未满足任一必需条件前，不发布相关下载件。

## 附录：部分上游许可原文

为便于随源码阅读，以下收录部分已核对的许可，重复的相同许可正文合并展示。各段仅适用于对应第三方内容，不对 Pix-H 本身授予这些许可。发行版仍须根据实际内容补齐未收录的文件及通知。

<details>
<summary>MIT — Pi、Mermaid、React、CodeMirror、KaTeX、esbuild 等（逐项署名）</summary>

```text
MIT License

Pi v1.11.0 (Pi Coding Agent / Pi AI)
Copyright (c) 2026 Earendil Inc.

Mermaid
Copyright (c) 2014 - 2026 Knut Sveidqvist

React / React DOM / Scheduler
Copyright (c) Meta Platforms, Inc. and affiliates.

CodeMirror packages
Copyright (C) 2018-2021 by Marijn Haverbeke <marijn@haverbeke.berlin> and others

Lezer packages / style-mod
Copyright (C) 2018 by Marijn Haverbeke <marijn@haverbeke.berlin> and others

w3c-keyname
Copyright (C) 2016 by Marijn Haverbeke <marijn@haverbeke.berlin> and others

@marijn/find-cluster-break
Copyright (C) 2024 by Marijn Haverbeke <marijn@haverbeke.berlin>

crelt
Copyright (C) 2020 by Marijn Haverbeke <marijn@haverbeke.berlin>

KaTeX
Copyright (c) 2013-2020 Khan Academy and other contributors

esbuild
Copyright (c) 2020 Evan Wallace

Vite core
Copyright (c) 2019-present, VoidZero Inc. and Vite contributors

@vitejs/plugin-react
Copyright (c) 2019-present, Yuxi (Evan) You and Vite contributors

llhttp (aiohttp)
Copyright © 2018 Fedor Indutny

lark-oapi
Copyright (c) 2023 Lark Technologies Pte. Ltd.

pyyaml
Copyright (c) 2017-2021 Ingy döt Net
Copyright (c) 2006-2016 Kirill Simonov

attrs
Copyright (c) 2015 Hynek Schlawack and the attrs contributors

anyio
Copyright (c) 2018 Alex Grönholm

h11
Copyright (c) 2016 Nathaniel J. Smith <njs@pobox.com> and other contributors

http-ece
Copyright (c) 2015 Martin Thomson

urllib3
Copyright (c) 2008-2020 Andrey Petrov and contributors.

charset-normalizer
Copyright (c) 2025 TAHRI Ahmed R.

regenerator-runtime (DOMPurify)
Copyright (c) 2014-present, Facebook, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

</details>

<details>
<summary>Lucide React — ISC / Feather 署名</summary>

```text
ISC License

Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT). All other copyright (c) for Lucide are held by Lucide Contributors 2022.

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
```

</details>

<details>
<summary>Marked / Markdown — MIT 及 Markdown 条款</summary>

```text
Copyright (c) 2018+, MarkedJS (https://github.com/markedjs/)
Copyright (c) 2011-2018, Christopher Jeffrey (https://github.com/chjj/)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.

Markdown

Copyright © 2004, John Gruber
http://daringfireball.net/
All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
* Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.
* Neither the name “Markdown” nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

This software is provided by the copyright holders and contributors “as is” and any express or implied warranties, including, but not limited to, the implied warranties of merchantability and fitness for a particular purpose are disclaimed. In no event shall the copyright owner or contributors be liable for any direct, indirect, incidental, special, exemplary, or consequential damages (including, but not limited to, procurement of substitute goods or services; loss of use, data, or profits; or business interruption) however caused and on any theory of liability, whether in contract, strict liability, or tort (including negligence or otherwise) arising in any way out of the use of this software, even if advised of the possibility of such damage.
```

</details>

<details>
<summary>Apache License 2.0 — 取自 DOMPurify 3.5.0 的 LICENSE</summary>

```text
Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright [yyyy] [name of copyright owner]

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
```

</details>

<details>
<summary>semantic-version、psutil — BSD 条款</summary>

```text
semantic-version
Copyright (c) The python-semanticversion project
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND
ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

psutil
BSD 3-Clause License

Copyright (c) 2009, Jay Loden, Dave Daeschler, Giampaolo Rodola
All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

 * Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

 * Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

 * Neither the name of the psutil authors nor the names of its contributors
   may be used to endorse or promote products derived from this software without
   specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

</details>

<details>
<summary>certifi — 根证书包来源及 MPL 声明</summary>

```text
This package contains a modified version of ca-bundle.crt:

ca-bundle.crt -- Bundle of CA Root Certificates

This is a bundle of X.509 certificates of public Certificate Authorities
(CA). These were automatically extracted from Mozilla's root certificates
file (certdata.txt).  This file can be found in the mozilla source tree:
https://hg.mozilla.org/mozilla-central/file/tip/security/nss/lib/ckfw/builtins/certdata.txt
It contains the certificates in PEM format and therefore
can be directly used with curl / libcurl / php_curl, or with
an Apache+mod_ssl webserver for SSL client authentication.
Just configure this file as the SSLCACertificateFile.#

***** BEGIN LICENSE BLOCK *****
This Source Code Form is subject to the terms of the Mozilla Public License,
v. 2.0. If a copy of the MPL was not distributed with this file, You can obtain
one at http://mozilla.org/MPL/2.0/.

***** END LICENSE BLOCK *****
@(#) $RCSfile: certdata.txt,v $ $Revision: 1.80 $ $Date: 2011/11/03 15:11:58 $
```

</details>
