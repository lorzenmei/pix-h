# Pix-H 插件清单和 DSH 预检

「已安装插件」使用 `GET /api/plugins/inventory` 汇总本机市场订阅、Web 插件和 DSH 原包。每项使用 `runtime:id` 标识；同名改造版和原包是两项，分别启停。不会迁移目录。原生功能停用后随原生市场的订阅语义不再计入，旧版 Skill 订阅只读。

- `dsh-market` 是 Pix 目录与 Skill 的本地标识，不是 npm 包。社区版为 `@dsh-market/plugin`；DeepSeek 官方实验组合包为 `@deepseek-ai/dsh-experimental-plugin-market-bundle`。两者不是同一项目。本轮只支持前者的固定版本。
- `python main.py plugin --profile web --plan --json add "@dsh-market/plugin@0.4.25"` 只查 npm 元数据。检查 `missing_capabilities` 和 `limitations`；`ready` 只表示通过静态检查，不代表入口文件存在、依赖齐全或功能可用。离线预检不联网，返回 `unresolved`。
- **去掉 --plan 可能直接安装并执行第三方 npm 代码。** 只安装可信包。直装、AI 改造、Pix 本地替代是不同路径。已启用不等于已挂载；运行中、已挂载也不表示完整兼容。

## 市场操作

- **发现**：搜索框输入时只筛选本地目录，回车或「在线搜索」才联网。粘贴精确 npm 引用或添加命令后可选「安装预检」。预检和安装分开，只有明确确认才安装。精选之外的项目可在「查看全部」找到。
- **已安装**：按来源管理，每个组合包只显示一张卡。打开「详情」查看依赖、服务、子组件失败原因、设置与重载；组合包按父项整体启停和卸载。
- **原生与局域网**：订阅或配置原生功能，展开「局域网共享」后再同步、发布。AI 工作室在「发现」页按需打开，生成的草稿必须审阅确认。

## Bundle 与 Cordis 兼容范围

源码环境更新依赖：`.venv/Scripts/python.exe -m pip install -r requirements.txt`。启动或重载 Sidecar 时，Pix 从已安装包的 `dsh.bundle.patch` 展开静态声明，生成当前进程的临时加载计划。原始安装记录仍以父包为单位。示例：

```yaml
- insert:
    - id: viewer
      name: '@example/viewer'
    - id: provider
      name: '@example/service'
      config: { mode: local }
```

只允许父包自身或已声明的本地 npm 依赖，核对包名和版本范围。支持嵌套、提升依赖、静态 config 及布尔 disabled；最多 64 项、6 层，每个补丁限 64 KiB。拒绝 JS 标签、锚点、任意路径和非 insert 操作。没有独立入口的组合包也可以预检；该阶段只看 npm 声明，不下载归档、不解析依赖或运行插件。实际加载与预检是两回事。

后端按所需服务启动 apply；ctx.inject 的回调可等待提供者。服务失效时先清理消费者，其他插件继续工作。前端按子项 client.inject 与模块服务依赖挂载。无效的子项不会被当成就绪；状态为「缺少依赖」时请在详情查看缺少的服务。仅支持上述 Cordis 接口子集，不模拟不存在的工具、会话或配置服务。第三方代码不在沙箱内；不要安装不可信包。

## Pix-H Client Compatibility SDK（统一前端兼容层）

原版 DSH 客户端（`lib/client.js`）通过 `window.__ModuleLoader__` 和 `require()` 取得 DSH 的前端包。SDK 在 Pix 渲染进程内提供这些包，不修改上游代码，也不引入第二套 React。内核文件：`web-ui/src/kernel/dshStore.ts`、`dshForms.ts`、`dshSessions.ts`，并由 `dshModuleLoader.ts` 注入每个插件的 `ctx`。

| DSH 前端接口 | SDK 实现 | 说明 |
| --- | --- | --- |
| `@deepseek-ai/dsh-client-store` | `createSnapshotStore` / `createAsyncStore` / `createActionStore`、`useStore` | 快照按 `Object.is` 去重，同步通知，`batch()` 合并通知；hook 绑定宿主 React，供 `useSyncExternalStore` 使用。 |
| `ctx.configForms.get(entry)` | `ConfigFormRegistry` | 首次读取时经 `/api/dsh-runtime/client-config/{id}` 从 Node 激活态取 Schema 与当前值；未声明的 entry 返回 `undefined`，与上游一致。 |
| `SettingsFormModel` / `settingsTextField` 等 | `dshForms.ts`，`dsh-client-ui-settings` 与 `ui-primitives` 均提供 | `shell()` 给出 `writable/dirty/invalid/saving/failed`，`field()` 给出 `text/overridden`，`actions()` 提供 `use/edit/save/resetField`。草稿留在浏览器，显式保存才经 `/api/dsh-runtime/settings/{id}` 走插件自身的 `settings.mutate`，只允许该 entry 自己的别名。 |
| `settings.section` 的 `hooks` | 自动转成 `use<Key>(selector)` | 上游设置页以 `props.useAgenteroSettings(...)` 订阅表单状态；快照做两层浅比较，避免嵌套字段对象造成的重渲染循环。 |
| `ctx.sessions.list` / `ctx.sessions.scope(id)` | `SessionsBridge` | 只暴露当前选中的对话，id 为会话文件的 SHA-256（与后端 Gateway 一致），不泄露路径。`scope(id).get('conversation').send(text)` 走 Pix 正常发送路径；切换对话后旧 id 立即失效。 |
| `ctx.sidebarRight.openResource(address)` | 资源标签页 | 按插件 `sidebarRightTabs.register({patterns})` 的通配匹配打开标签，`title(address)` 以资源地址计算标签名，`useTabInfo().tab.navigation.address` 传给面板。 |
| `ctx.slots.entries(name)` / `subscribe(name)` | Dynamic Slots 消费端 | 可读取、订阅任意已声明插槽，含其他插件自定义的名称（如 `agentero.pdf.notes`）。 |
| 自定义插槽名（`<plugin>.<area>.<name>`） | Dynamic Slots 提供端 | 点分小写名称直接视为合法插槽，不再报「Unsupported slot」；`kind: 'single'` 的插槽只暴露排序最前的一个提供者，其余在其注销后接替。 |
| `@deepseek-ai/dsh-client-locale` / `ui-settings` / `store` 等 | 内置包 | 出现在 `client_inject` 中时视为已满足，不再要求安装对应的 provider 插件。 |

### 停用组合包里的单个组件

组合包（如 Agentero 的 host / library / notes / pdf）可以按组件停用：插件详情里每个组件一行，右侧「停用组件」。停用记在安装记录的 `disabled_entries` 里（`POST /api/plugins/manage {op:'toggle-entry', key, version, entry, enabled}`），**不改包里的任何文件**，重装和升级都保留，随时可以「启用组件」恢复。被停用组件的前端不再挂载、面板消失，宿主和其它组件不受影响（例如停用「笔记」和「文献」面板后，host 里的笔记工具和路由照常工作）。不能停用全部组件——那应该停用整个插件。

### 面板隔离

右侧栏标签页、插件详情里的设置区都由 `PluginErrorBoundary` 包裹。上游面板自己抛错时（Agentero 在未配置资料库、或宿主后端因未授权而阻塞时就是这样），只有该面板显示「渲染异常」和原因，对话、输入区和其它插件不受影响。没有这层隔离时，一次抛错会把整个 React 树卸载，输入框变成死 DOM：输入法仍能往里打字，但文字永远不会出现。

依赖的提供方后端被阻塞时，客户端报「`<包名> is not running (blocked)`」而不是「Missing client dependency」，并保留在详情里；授权后 Sidecar 重载，整个组合包按新状态重新挂载。

```bash
# 需要已构建的 web-ui/dist、Electron 和本机固定版 Agentero；真实后端 + 隔离 HOME，不联网。
PIX_TEST_AGENTERO_UPSTREAM=1 .venv/Scripts/python.exe -B -m unittest \
  tests.test_dsh_gateway.GatewayTests.test_throwing_panel_survives_uninstall_and_chat_switch \
  tests.test_dsh_gateway.GatewayTests.test_fully_mounted_agentero_survives_uninstall_and_chat_switch
```

### 行内配置（plugins.row.config）

上游在 `plugins.row.config` 注册的表单（Agentero 的 key 是 `agentero-dsh#agentero-host`）直接出现在「已安装」列表的插件行里：默认以 `view="summary"` 显示插件自己的一行摘要，点「配置」就地展开成完整表单，不需要进设置页。详情对话框里也有同一份。客户端按子包 id 挂载，匹配时同时认父包和子包的 id。

### 资源地址与 PDF 验收

`openDshResource(address)` 是宿主侧入口：任何插件或 Pix 自己都可以按地址打开标签页，由声明了匹配 `patterns` 的标签接管（Agentero 文献面板就是这样把论文交给 PDF 标签的）。glob 里 `**` 跨 `/`，单个 `*` 不跨。标签页组件通过 `useTabInfo().tab.navigation.address` 拿到当前地址，标题函数也按该地址计算。

用固定生成的两页 PDF（第 2 页带 `PIXPDFMARKER`）在隔离 Electron 里验收：`pdfium.wasm`（4.5 MB）与 PDF 字节均经 Pix 代理取回，pdfium 编译成功，两页各渲染为位图瓦片（底图 1620×2292），采样到 3495 个深色像素。已知上游问题：Agentero 调用了 `@embedpdf/engines` 2.14.4 不存在的 `engine.whenReady()`，worker 引擎永远回退到主线程引擎；这不影响渲染，Pix 不修改上游。

### Sessions Bridge 的第三个验收对象：dsh-session-copy

从社区目录 680 个 `session` 类插件中筛出 218 个声明 `conversation` 相关依赖的，选了无运行时依赖、功能最贴近「只读当前会话」的 `dsh-session-copy@1.8.1`（MIT）。它的宿主半通过 `sessionQuery.readSession(sessionId)` 读完整日志，客户端半在会话头加「复制与分享」菜单。为此 Gateway 的 `sessionQuery` 增加了 `readSession` / `readSurface`：

- 返回 DSH 事件日志（`session/title`、`turn/start`、`user/message`、`assistant/message`、`turn/end`、`compaction/summary`）和 `session {id,title,cwd}`，与 UI 走同一条活动分支（fork/压缩后不会泄露被丢弃的分支）
- 用户文本放在 `data.content`、助手文本放在 `data.message.content`，这是上游消费方的实际契约
- 身份校验与 `messages` 一致（调用方给的必须是所选会话的 SHA-256），上限 4000 条事件 / 64 KiB 文本，思考与工具记录不导出
- Gateway 抛出的错误带 `status`，上游可据此区分「会话变了」与「日志不可读」

验收结果：客户端 `mounted`，会话头出现「复制与分享」菜单（复制深度链接 / 复制 Markdown / 导出 Markdown 文件 / 选择消息 / 复制目录），插件自己生成的 Markdown 含真实用户文本 `abc` 与助手回复 `ok`、工作目录 `C:\probe`，不含思考内容；换一个会话 id 被拒绝；卸载后插槽清零。`dsh-prompt-bar@0.9.2` 也可安装，它依赖 Pix 没有的 `remote.session`，按其设计可选探测后跳过。

Dynamic Slots 只让声明、提供与消费成为可能；一个自定义插槽要显示在 Pix 界面上，仍需有组件去渲染它（插件自己的面板，或未来的宿主插槽）。`plugins.row.config` 目前仅注册不渲染。

### Agentero 0.2.0 全链路验收

隔离环境：真实 Node Sidecar、临时资料库、四个**原版**客户端（SHA-256 固定）在隔离 Electron 窗口中运行，网络只允许本地测试后端。

| 组件 | 上一阶段 | 现在 | 验证到的实际交互 |
| --- | --- | --- | --- |
| `agentero-dsh-host` | 缺少 `configForms` | 已挂载 | 设置页以中文本地化渲染；资料库路径显示在输入框；保存 `agenteroBin` 后 Node 激活态返回新值 |
| `agentero-dsh-library` | 缺少 `dsh-client-store` | 已挂载 | 面板渲染；论文列表因缺少外部 `agentero` CLI 返回 502，错误原样透出 |
| `agentero-dsh-notes` | 插槽不支持 | 已挂载 | 列出并渲染临时资料库中的真实笔记；向 PDF 面板提供 `agentero.pdf.notes` |
| `agentero-dsh-pdf` | 依赖未满足 | 已挂载 | 面板渲染，`useTabInfo` 与资源地址可用；未加载真实 PDF 文件 |

卸载后 `shell.overlay`、`sidebar.right.tab`、`settings.section`、`agentero.pdf.notes` 全部释放。未验证：真实 PDF 渲染、标注与翻译（需要模型）、`agentero` CLI 安装与论文导入。

```bash
.venv/Scripts/python.exe -B -m unittest tests.test_dsh_gateway
node --test web-ui/tests/dsh-sdk.test.mjs web-ui/tests/dsh-bundle-client.test.mjs
# 可选：本机已安装固定版 Agentero 时，从本机复制到临时目录，不下载、不调用模型。
PIX_TEST_AGENTERO_UPSTREAM=1 .venv/Scripts/python.exe -B -m unittest tests.test_dsh_gateway
PIX_TEST_AGENTERO_UPSTREAM=1 node --test web-ui/tests/agentero-upstream.test.mjs
```

## Pix-H Capability Gateway（后端兼容子集）

在 **插件市场 → 已安装 → DSH 原包 → 详情 → 网关权限** 中勾选并确认。只有已启用且有后端入口的包显示这组权限。授权以安装记录为单位，覆盖整个组合包；同一包重新启用会恢复授权，重新安装、版本变化或组合内容变化后需重新确认。权限保存在运行时目录的 `capabilities.json`，不写回 `installed.json` 或 `~/.dsh`。**这不是沙箱**：Node 插件有本地进程权限，客户端与 Pix 共用渲染页面；只安装和授权可信代码。

| 服务 | 语义 |
| --- | --- |
| `ctx.settings` | 无需授权。配置按 Schema 默认值、Bundle 配置、持久化覆盖值合并。支持 `mutate(自身名称, [{op: 'set', path: ['key'], value}])` 和 `delete` 操作；一批全部成功才落盘。`.volatile()` 字段通过 `config.key.get()` 读最新值，其他字段在重新激活时刷新。 |
| `ctx.storage` | 无需授权。与 settings 分开，均支持同步 `get(key, fallback)`、`has`、`set`、`delete`、`keys`、`entries`、`clear`。按父包、入口 ID、组件包名隔离，JSON 每份上限 1 MiB，写入临时文件后替换。`dsh-runtime/plugin-data/` 在停用、卸载和升级后保留，不用于保存密钥。 |
| `ctx.sessionQuery` | 默认关闭。`await current()` 返回 `{id}` 或 `null`，`list()` 至多一个当前会话，`messages(id, limit)` 只读当前分支最近最多 20 条用户/助手文本，每条最多 2048 字符。不提供文件路径、工具记录、图片或思考块，不切换会话。 |
| `ctx.tools` | 默认关闭。`register({name, description, parameters, execute(args, {signal}), output: {render(args, value)}})` 返回注销函数。参数使用对象 JSON Schema，结果为文本块。网关加命名空间；`assets/extensions/dsh_bridge.mjs` 在前台 Pi 进程启动时载入，非无工具模式、非 codemode-only。停用、撤权、重载会使旧注册失效，新增工具需新启动 Pi 会话。已注册不等于某个运行中的模型已加载。 |
| `ctx.agents` | 默认关闭。`await current()` 获取当前会话代理，HTTP/命令处理期间也可同步 `get(id)`。`inject({role:'user',content:[{type:'text',text}]})` 仅请求用户确认追加草稿，**不自动发送**。回执仅表示提交审核，不表示用户接受。 |
| `ctx.agents.run` | 需额外授权，可能计费。`await ctx.agents.run(prompt)` 返回 `{text}`。Pi CLI 独立单轮任务，默认模型、临时工作目录、无工具、无扩展、不保存会话；最多 16000 字符、90 秒、256 KiB 输出，单包并发 1、全局 2。非完整 DSH 多智能体服务。旧 `llm.stream` 使用原提供商通道，也需此授权；不再通过 `credentials.resolve` 导出原始密钥。 |

服务缺失时仍由 Cordis 阻止声明了必需依赖的 `apply()`。授权前先确认 `requires`、包版本与代码；修改权限会重新激活相应后端。取消所有勾选再保存即撤销可选权限。权限约束 Pix 提供的接口，不限制第三方模块自行使用文件或网络。

### Agentero 0.2.0：第二个验收对象

隔离验证后端只需 `agents` 和 `tools`，无需读取会话或付费调用。四个子组件可激活，五个工具可进入新 Pi 进程的活动工具列表；验证了临时资料库选择、重启组件后的配置读取、笔记工具和引用审核请求。**不代表整包可用**：原版客户端仍缺 `dsh-client-ui-settings`、`dsh-client-store` 等接口，笔记插槽只部分支持，PDF 依赖未满足。未验证真实模型、CLI 安装、论文导入或翻译。

```bash
.venv/Scripts/python.exe -B -m unittest tests.test_dsh_gateway tests.test_dsh_agent
node --test tests/dsh_persistence.test.mjs tests/dsh_cordis.test.mjs
# 可选：本机已安装固定版 Agentero 和 Pi CLI 时，仅从本机复制文件到临时目录，不下载、不调用模型。
PIX_TEST_AGENTERO_UPSTREAM=1 .venv/Scripts/python.exe -B -m unittest tests.test_dsh_gateway
PIX_TEST_AGENTERO_UPSTREAM=1 node --test web-ui/tests/agentero-upstream.test.mjs
```

## 首个受限适配：DSH Market 0.4.25

1. Pix 插件市场 → 发现 → **DSH Market 社区版 → 安装预检** → 检查版本并点「确认安装并启用」。也可在源码环境执行 `python main.py plugin --profile web add "@dsh-market/plugin@0.4.25"`。两者都安装受限适配版，其他版本会拒绝。若有旧 npm 直装记录会提示先处理，不覆盖旧包。
2. 通过左侧 **DSH Market** 进入独立主页面。支持精选、搜索、标签筛选、收藏和已装列表。选择「在 Pix 中预检」只跳转到 Pix，不直接安装；「已装 → 管理」定位到对应来源的插件。左侧原有「插件市场」入口保留。
3. 在「已安装插件」中停用或卸载。页面卸载时释放插槽，停用后保留本地客户端供重新启用。浏览器收藏独立保存。

使用 [2BingLing/dsh-market](https://github.com/2BingLing/dsh-market)（MIT）的 npm 社区客户端，按用户操作下载。`src/plugins/dsh_market_adapter.py` 在安装时核验归档 SHA-512 和脚本 SHA-256，原件单独保存在 Pix 运行时目录；每次提供脚本时重新核验并适配固定接口，不执行上游 Node 宿主及其安装脚本。客户端在 Pix 渲染页面运行，不是隔离沙箱。版本升级需重新审阅、固定摘要并运行验收。

目录沿用 Pix 现有 DSH 社区索引和精选记录，非上游个性化数据源。首次打开联网查询，缓存约 10 分钟；失败时只显示精选并标注。`/api/plugins/market-data` 只提供只读数据，不读取对话，不支持 AI 代装、自动更新、GitHub 登录、整合包、修改 DSH Profile。启停、卸载与直装走 `/api/plugins/manage`，按运行时和插件 ID 分发。原生订阅、局域网发布、AI 草稿安装仍使用各自的审核入口。

### 验收

```bash
.venv/Scripts/python.exe -B -m unittest tests.test_dsh_bundle tests.test_plugin_inventory tests.test_dsh_market_adapter tests.test_dsh_sidecar tests.test_dsh_preflight
node --test tests/dsh_cordis.test.mjs web-ui/tests/dsh-bundle-client.test.mjs web-ui/tests/ported-features.test.mjs
# Windows Git Bash；需已安装 web-ui 和 desktop-electron 依赖，显式允许下载固定版客户端。
PIX_TEST_DSH_MARKET_UPSTREAM=1 .venv/Scripts/python.exe -B -m unittest tests.test_dsh_market_adapter
```

真实客户端验收在临时运行时目录和隔离 Electron 用户目录进行，社区索引用固定数据，页面网络限制到本地测试服务，不安装其他第三方包。

---

## 历史实现：Archify 兼容版（旧桌面市场）

以下流程及测试数据仅供追溯，不适用于当前 Web/Electron 直装路径。下文无 `--plan` 的安装命令不要用于只读验证。

## 从 Pix 桌面市场安装

1. 打开 **Pix 插件市场**，选择 **全部插件** 或 **DSH 生态**，把下面一整行粘贴到市场搜索框（不是聊天输入框，也不用在终端执行 `dsh`）：

   ```text
   dsh plugin --profile web add @tt-a1i/archify-dsh@1.1.0
   ```

2. 点击 **在线查找 DSH 插件**（或按 Enter）。粘贴/输入只筛选本地列表；显式查找才联网，而且不会安装。也可用 `archify` 关键词查询公开社区目录；目录结果只是线索，不能直接作为安装凭据。
3. 在 Archify 1.1.0 卡片上点击 **AI 自动改造并安装**。Pix 以官方 npm 的精确包名、版本和声明的归档完整性摘要核对已审阅的兼容方案，通过后才安装。Archify 1.1.0 只有一个已审阅的映射，不需要配置或调用模型。这个入口无需映射报告、代码预览或手改 JSON。
4. 出现安装完成后，可在市场的 **已订阅** 中找到它，也从这里卸载。查找成功、预检通过与安装完成是三个不同状态。

也可以粘贴 `@tt-a1i/archify-dsh@1.1.0`。省略版本会查询 npm 的 `latest`，但新版不会因为包名相同就自动获得安装许可；建议固定已审阅的 `1.1.0`。`--profile web` 只是兼容 DSH 添加命令的来源标签（源码 CLI 会在结果中回显），不是目标配置，也不会启用 Web 渲染。不会写入 `~/.dsh/profiles/web` 或任何 DSH profile；目标始终是 `pix-local`。

## 从源码或未来的 Windows console 产物安装

在仓库根目录，用项目 Python 环境运行源码入口：

```shell
python main.py plugin --profile web add "@tt-a1i/archify-dsh@1.1.0" --json
```

未来若通过独立的 `pix_cli.spec` 发布 Windows console 版，从产物目录运行（PowerShell）：

```powershell
.\pix.exe plugin --profile web add "@tt-a1i/archify-dsh@1.1.0" --json
```

上述是 **console** 产物的命令，不是现有 GUI EXE 的发布声明；本次验收不打包。CLI 与市场共用同一个安装服务，不启动桌面。默认是实际安装；追加 `--plan` 只预检，不写安装资产，也不会返回内部提交令牌。`--offline` 只禁用联网，不等于 `--plan`；全新 CLI 进程若没有可用的精确解析结果，会返回 `unresolved`，不会用社区目录冒充官方解析。以成功退出且结果为 `status: "installed"`、`installed: true` 判断实际安装；仅预检成功会报告 `ready`，仍未安装。

## 安装了什么，没有安装什么

- **实装的是 Pix 本地 Skill，不是原版 Archify。** 市场写入本地安装注册表，并在当前 Pi agent 技能目录写入 `skills/<插件 ID>/SKILL.md`。重载市场会恢复登记的 Skill；通过市场卸载会移除未被自行修改的受管资产。安装不会自动生成任何图。
- **实际用途**：Skill 指引用户在选定项目中打开 Pix 原生的「工程神经流程图（2D 架构与任务对比）」，核对真实源码根目录与入口，查看上下游静态依赖，标注待验证项；图可用时，可通过 Pix 自己的功能导出 PNG、SVG 或 Pix JSON。静态依赖不等于控制流、执行顺序或数据流。
- **未移植**：Archify 的原生 Node 渲染器、运行时、Web 产物、时序图和数据流图。Pix 不下载 npm 归档，不安装/执行第三方包或上游 Skill，不运行 npm、Node、Cordis 或 `cordis.patch.yml` 中的宿主表达式。npm 元数据中的摘要是与审阅值比较的准入条件，不代表 Pix 下载或校验过归档文件。

## 验收

在仓库根目录、已安装测试依赖的项目环境（如 `.venv`）中运行：

```shell
python -m pytest -q tests/test_archify_market_e2e.py tests/test_dsh_market_discovery.py tests/test_dsh_auto_adapt.py tests/test_dsh_market_install.py tests/test_dsh_market_ui.py tests/test_dsh_plugin_command.py tests/test_language_switch.py
```

本轮在项目 `.venv` 中运行上述命令，**170 项通过**。端到端用例使用手写 npm 元数据、format-1 社区目录、临时 Pix 根和网络/模型替身，经市场对话框和源码 CLI 验证真实 Skill 落盘、注册、重载和卸载，且不调用真实模型、不写用户环境、不执行第三方代码。还验证失败不破坏已装版本、非法添加命令零出站，以及 Pix 原生插件和局域网插件的订阅流程。

**历史用例（单列，未全过）**：在同一环境单独运行 `python -m pytest -q tests/test_plugin_market.py`，得到 **16 项通过、7 项失败**。该文件在本次工作树中未被跟踪，未修改，不计入上述验收。失败集中在旧接口和行为契约：

| 测试 | 复现结果 |
| --- | --- |
| `test_cordis_runtime_requires_explicit_pix_replacement` | 拒绝结果没有旧的 `adaptation_report` 字段（`KeyError`）。 |
| `test_dsh_declarations_auto_adapt_and_disconnect_observer` | 直接订阅并自动安装社区 DSH 观察器被拒绝。 |
| `test_dsh_online_refresh_ingests_metadata_only` | 传入自定义社区目录 URL 被拒绝（`ValueError`）。 |
| `test_offscreen_market_tabs_search_and_subscription` | 不再有 `refresh_dsh` 按钮属性。 |
| `test_offscreen_dsh_market_direct_subscription_and_catalog`、`test_offscreen_dsh_patch_preview_and_install`、`test_offscreen_dsh_ai_save_publish_lan_and_hot_update` | 无法导入旧的 `DshPluginAdaptDialog`。 |
