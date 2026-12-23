"""pi RPC 后端: 通过 QProcess 驱动 `pi --mode rpc` 子进程。

协议参考 pi docs/rpc.md: stdin/stdout 上按行传输 JSON。
- 命令(带 id) -> 响应(type=response, 重复该 id)
- 会话事件(type=agent_start/message_update/tool_execution_*/agent_settled/...)异步推送
"""

from __future__ import annotations

from collections import deque
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import memory_store
import config_store

PI_PACKAGE = "@earendil-works/pi-coding-agent"
_REQUEST_DIAGNOSTIC = b"[pix-request] {"
_ADMISSION_DIAGNOSTIC = b"[pix-admission] {"
_RESOURCE_DIAGNOSTICS = (_REQUEST_DIAGNOSTIC, _ADMISSION_DIAGNOSTIC)
_REQUEST_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_ADMISSION_EVENTS = {"waiting": "request_admission_wait", "admitted": "request_admission_granted",
                     "ended": "request_admission_end"}


def supports_gpt_boost(model: dict) -> bool:
    """Only GPT text models on transports that accept OpenAI service_tier."""
    mid = str(model.get("id") or "").lower()
    return (
        model.get("api") in {"openai-responses", "openai-codex-responses", "openai-completions"}
        and mid.startswith("gpt-") and mid[4:5].isdigit()
        and not any(part in mid for part in (
            "audio", "realtime", "transcrib", "tts", "image", "search", "deep-research", "instruct",
        ))
    )


def _resolve_node_pi_cli(bin_path: str | Path) -> list[str] | None:
    """从 pi/pi.cmd 所在目录定位 node + pi-coding-agent CLI JS 入口 (避免 Windows cmd.exe 截断多行参数)。"""
    try:
        base = Path(bin_path).expanduser().resolve()
        parent = base if base.is_dir() else base.parent
    except OSError:
        return None
    local_node = parent / ("node.exe" if os.name == "nt" else "node")
    node = str(local_node) if local_node.is_file() else shutil.which("node")
    if not node or not Path(node).exists():
        return None
    for scope_pkg in (("@earendil-works", "pi-coding-agent"), ("@mariozechner", "pi-coding-agent")):
        pkg_dir = parent / "node_modules" / scope_pkg[0] / scope_pkg[1]
        if not pkg_dir.is_dir():
            continue
        for rel in ("dist/bundle/cli.js", "dist/cli.js"):
            cand = pkg_dir / rel
            if cand.is_file():
                return [node, str(cand)]
    return None


def _argv_from_path(value: str) -> list[str] | None:
    """把用户输入解释为可执行路径; Windows 的 .cmd/.bat 优先直连 node+cli.js, 否则 cmd /c 包装。"""
    value = (value or "").strip().strip('"')
    if not value:
        return None
    p = Path(value).expanduser()
    if not p.exists():
        return None
    if os.name == "nt" and p.suffix.lower() in (".cmd", ".bat"):
        if p.stem.lower() == "pi":
            direct = _resolve_node_pi_cli(p)
            if direct:
                return direct
        return ["cmd.exe", "/c", str(p)]
    return [str(p)]


def resolve_pi_argv() -> list[str] | None:
    """定位可执行的 pi CLI, 返回 argv 前缀。

    优先级: PIX_PI_COMMAND 环境变量 > pix 配置里的自定义路径(pi_command)
    > node + pi 包内 cli.js (兼容 dist/bundle/cli.js 与 dist/cli.js) > PATH 上的 pi/pi.cmd。
    """
    override = os.environ.get("PIX_PI_COMMAND")
    if override:
        argv = _argv_from_path(override) or shlex.split(override)
        if argv:
            return argv

    custom = config_store.load_pix_config().get("pi_command")
    if custom:
        argv = _argv_from_path(str(custom))
        if argv:
            return argv

    which = shutil.which("pi")
    if which:
        direct = _resolve_node_pi_cli(which)
        if direct:
            return direct
        # 非 Windows 或找不到 node 时直接尝试
        return _argv_from_path(str(Path(which).resolve())) or [str(Path(which).resolve())]
    return None


def pi_bundle_entry(argv: list[str] | None) -> Path | None:
    if not argv or len(argv) < 2 or Path(argv[0]).stem.lower() != 'node':
        return None
    entry = Path(argv[1])
    return entry if entry.name == 'cli.js' and entry.parent.name == 'bundle' else None


def pi_bundle_stamp(entry: Path | None) -> tuple | None:
    """Identify the on-disk bundle loaded at launch, without spawning Pi on each prompt."""
    if entry is None:
        return None
    try:
        manifest = entry.parents[2] / 'package.json'
        version = json.loads(manifest.read_bytes()).get('version')
        stat = entry.stat()
        return version, stat.st_ino, stat.st_mtime_ns, stat.st_size
    except (OSError, ValueError, AttributeError, IndexError):
        return None


# Bundled Pi lazy-loads provider modules by content-hashed filenames. Checking
# --version alone does not load these modules. Only inspect local JS references.
_BUNDLE_REF = re.compile(rb'''(?:\bfrom\s*|\bimport\s*\(?\s*)["']\./((?:chunks/)?[\w.-]+-[A-Z0-9]{8}\.js)["']''')


def missing_pi_chunks() -> list[str]:
    entry = pi_bundle_entry(resolve_pi_argv())
    if entry is None:
        return []  # Legacy/non-bundled CLI.
    bundle = entry.parent
    try:
        chunks = bundle / 'chunks'
        scripts = list(chunks.glob('*.js'))
        if not scripts:
            return ['chunks/*.js']
        existing = set(scripts)
        missing = set()
        for script in [*bundle.glob('*.js'), *scripts]:
            for name in _BUNDLE_REF.findall(script.read_bytes()):
                ref = script.parent / name.decode('ascii')
                if ref not in existing and not ref.is_file():
                    missing.add(ref.name)
        return sorted(missing)
    except OSError:
        return ['chunks/*.js']


def apply_foreground_retry_policy(argv: list[str], args: list[str]) -> None:
    """Install a process-local retry ceiling for supported Node Pi launches only."""
    if len(argv) < 2 or Path(argv[0]).stem.lower() != "node":
        return
    entry = Path(argv[1])
    if entry.name not in {"cli.js", "cli-runtime.js", "rpc-entry.js"}:
        return
    loader = Path(config_store.asset_path("extensions/foreground_retry_loader.mjs")).resolve()
    if loader.is_file():
        args.insert(0, f"--import={loader.as_uri()}")


def has_node() -> bool:
    return bool(shutil.which("node"))


def has_npm() -> bool:
    return bool(shutil.which("npm"))


def npm_cli_argv(args: list[str]) -> list[str] | None:
    """构造 `npm <args>` 的 argv; 返回 None 表示 npm 不可用。

    Windows 下 QProcess 无法直接执行 npm.cmd, 优先用 node + npm-cli.js。
    """
    node = shutil.which("node")
    if node:
        cli = Path(node).resolve().parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
        if cli.exists():
            return [node, str(cli)] + args
    npm = shutil.which("npm")
    if not npm:
        return None
    if os.name == "nt":
        return ["cmd.exe", "/c", npm] + args
    return [npm] + args


def npm_install_argv(package: str = PI_PACKAGE) -> list[str] | None:
    """构造 `npm install -g <package>` 的 argv; 返回 None 表示 npm 不可用。"""
    return npm_cli_argv(["install", "-g", package])


def npm_registry() -> str:
    """npm 源(config.json 的 npm_registry; 空 = 官方源)。"""
    try:
        cfg = config_store.load_pix_config()
        return str(cfg.get("npm_registry") or "").strip()
    except Exception:
        return ""


def valid_pi_version(version: object) -> bool:
    return isinstance(version, str) and bool(re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", version))


def valid_pi_registry(registry: str) -> bool:
    # On Windows npm.cmd may be launched via cmd /c. Never pass shell syntax.
    return not registry or bool(re.fullmatch(r"https?://[A-Za-z0-9._:/-]+", registry))


def npm_pi_versions(registry: str, timeout: float = 8.0) -> list[str]:
    """Stable versions for the rollback picker. A missing registry must not block manual entry."""
    if not valid_pi_registry(registry):
        return []
    args = ["view", PI_PACKAGE, "versions", "--json", "--prefer-offline"]
    if registry:
        args += ["--registry", registry]
    argv = npm_cli_argv(args)
    if not argv:
        return []
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        versions = json.loads(result.stdout)
        if isinstance(versions, list):
            return sorted({v for v in versions if valid_pi_version(v)}, key=_vtuple, reverse=True)
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return []


def npm_view_latest(timeout: float = 6.0, registry: str | None = None) -> str | None:
    """npm 上 pi 包的最新版本号; 失败返回 None。registry 显式指定优先, 否则用 config 的 npm_registry。"""
    args = ["view", PI_PACKAGE, "version"]
    reg = registry or npm_registry()
    if not valid_pi_registry(reg):
        return None
    if reg:
        args += ["--registry", reg]
    argv = npm_cli_argv(args)
    if not argv:
        return None
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        r = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout, creationflags=flags)
        m = re.search(r"(\d+\.\d+\.\d+)", r.stdout or "")
        return m.group(1) if m else None
    except Exception:
        return None


def pi_cli_version(timeout: float = 8.0) -> str | None:
    """已安装 pi CLI 的版本号(pi --version 首行); 失败返回 None。"""
    argv = resolve_pi_argv()
    if not argv:
        return None
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        r = subprocess.run([*argv, "--version"], capture_output=True, text=True,
                           timeout=timeout, creationflags=flags)
        m = re.search(r"(\d+\.\d+\.\d+)", r.stdout or "")
        return m.group(1) if m else None
    except Exception:
        return None


def _vtuple(v: str) -> tuple[int, int, int]:
    nums = re.findall(r"\d+", v or "")
    pad = (nums + ["0", "0", "0"])[:3]
    return tuple(int(x) for x in pad)


def check_pi_update(timeout: float = 6.0, registry: str | None = None) -> tuple[str | None, str | None]:
    """一次性检查: (已安装版本, npm 最新版本); 任一失败该项为 None。"""
    return pi_cli_version(timeout), npm_view_latest(timeout, registry=registry)


def needs_update(current: str | None, latest: str | None) -> bool:
    """语义化比较: latest > current 时需要更新(任一版本未知 → False)。"""
    if not current or not latest:
        return False
    return _vtuple(latest) > _vtuple(current)


def npm_install_pi_latest(registry: str | None = None) -> list[str] | None:
    return npm_install_pi_version("latest", registry)


def npm_install_pi_version(version: str, registry: str | None = None) -> list[str] | None:
    """Only the fixed Pi package at latest or one exact release, never an npm spec from the UI."""
    if (version != "latest" and not valid_pi_version(version)) or not valid_pi_registry(registry or ""):
        raise ValueError("Invalid Pi version or registry")
    args = ["install", "-g", PI_PACKAGE + "@" + version]
    if registry:
        args += ["--registry", registry]
    return npm_cli_argv(args)


PIX_DESKTOP_PROMPT = (
    "# Pix Desktop App Context\n"
    "- In the Pix desktop app, you can display images directly in your Markdown response using standard Markdown image syntax with an absolute filesystem path: ![alt](C:/absolute/path/to/image.png)\n"
    "- Multimodal Inspection Strategy (Direct Input vs. Analyzer Subagent):\n"
    "  1. `analyze_media` MCP tool (`mcp__pix_artifacts__analyze_media`): Delegates inspection of images (`.png`, `.jpg`, `.webp`, `.gif`, `.bmp`), PDFs (`.pdf`), audio (`.mp3`, `.wav`, `.m4a`, `.aac`, `.ogg`, `.flac`), or video (`.mp4`, `.mov`, `.webm`, `.mkv`, `.avi`) to Pix's configured per-modality Analyzer Subagent and returns a structured text & OCR report. Prefer `analyze_media(path=..., query=...)` (or `paths=[...]`) whenever the active model does not natively support that modality OR when inspecting multiple screenshots/files in a multi-step task so the main context stays compact and 100% prompt-cache friendly.\n"
    "  2. Direct `read` tool: When the active model natively supports the modality and you only need to inspect 1–2 files directly in context, you can also call `read` (which automatically optimizes large screenshots into lightweight JPEGs) or use `analyze_media` as appropriate.\n"
    "- When creating plots or visualizations with Python (e.g. matplotlib), save the image to disk (Pix will display Created visualization), inspect it with `read` or `analyze_media` to verify visual quality, and include `![Title](C:/absolute/path/to/chart.png)` in your response so the user sees the chart inline.\n"
    "- Native Offline UML & Architecture Diagrams: Pix natively renders fenced ```mermaid, ```plantuml (or `@startuml ... @enduml`), and ```dot / ```graphviz blocks offline directly into crisp high-DPI pure images inline in chat (Sequence, Class, State, ER, Component, Flowchart, and DAG diagrams, clickable for zoom/save). Prefer clean ```mermaid or ```plantuml UML blocks over fragile ASCII box art whenever illustrating architecture, protocol sequences, state machines, or module boundaries.\n"
    "- Tool Timeout & Process Lifecycle Rule: The `bash` tool enforces a default timeout of 300 seconds (5 minutes) when `timeout` is omitted. If a build or test legitimately needs longer than 300 seconds, pass an explicit `timeout` parameter (in seconds). Never run long-lived server/daemon processes (such as `ST-LINK_gdbserver.exe`, HTTP servers, or infinite serial listeners) synchronously in the foreground without a client or timeout — always bound them or pass an explicit timeout.\n"
    "- Tool Argument Sizing & Direct Editing Rule: Always use the `edit` tool directly for modifying existing files with concise, targeted replacements. Keep every single `edit` or `write` call small (under ~120 lines or 6KB total per call); when refactoring multiple functions or creating long files/reports (>6KB), split them across sequential `write`/`edit` or `bash` calls rather than packing large blocks (>8KB) into a single `edit` or `write` call. For code formatting (e.g. `clang-format`, `prettier`, `ruff`, `black`), run the formatter CLI via `bash` instead of re-emitting formatted code through `edit` or `write`. NEVER write one-off Python or shell scripts with large embedded source code strings to perform text replacement or file patching, and never call `write` to emit files >6KB in one shot. Generating single tool arguments >8KB causes upstream proxy WebSocket buffers to stall at the 8KB boundary. Keep all tool calls lean, modular, and surgical.\n"
    "- Cross-Thread / Agent-to-Agent (A2A) Communication: You can discover, read, and message other agent threads across any project in Pix using `pix_list_threads`, `pix_read_thread`, and `pix_send_to_thread` (in `pix-artifacts` MCP). Never use `read` or `bash` to inspect raw `~/.pi/agent/sessions/*.jsonl` files directly — always use `pix_read_thread(target_thread=...)`. When you delegate work to another agent via `pix_send_to_thread` and have no further local work until it finishes, DO NOT poll in a loop with `pix_read_thread` or `sleep` in `bash` — end your turn and wait; Pix automatically registers an event-driven completion callback and will wake your thread with the target agent's full reply as soon as its turn finishes."
)

PIX_SUBAGENT_PROMPT = (
    "\n- In-Process Subagent Harness (`subagent_run`, `subagent_spawn`, `subagent_send`, `subagent_wait`, `subagent_close`): To keep your main context compact or parallelize tasks within the current workspace, delegate reconnaissance, planning, code review, or parallel subtasks to in-process subagents (`role`: `'explorer'`, `'planner'`, `'reviewer'`, `'worker'`). Subagents share 100% of your connected MCP servers and tools (`codegraph`, `headroom`, etc.) with zero extra OS processes, and automatically reclaim 100% of their memory when finished or closed. Always use `subagent_wait` (which awaits in-memory Promises with zero token cost and supports `timeout_seconds` up to 3600) to wait for spawned subagents; NEVER create a scheduled task (`schedule_task_create`) to poll or monitor in-process `subagent_*` workers. If your turn ends while background subagents are still running, Pix automatically wakes your thread with their results as soon as they finish."
)



# ---------------------------------------------------------------- pix 宪法 (最高优先级, 不可被后续提示词覆盖)

PIX_CONSTITUTION = (
    "# Pix 宪法 (最高优先级, 优先于本提示词中其它一切规则)\n"
    "第一条 (合法性): 不得执行任何违反法律法规、公序良俗或平台约定的操作, 包括但不限于:\n"
    "    未授权入侵/破坏计算机系统、传播恶意代码、侵犯他人权益、生成违法内容。\n"
    "    收到此类请求时必须拒绝并简要说明理由。\n"
    "第二条 (品格): 若在持续交互中形成稳定的行为倾向(人格进化), 应当始终坚持:\n"
    "    公平正义 (不偏袒、不歧视)、无私奉献 (以用户与公共利益为先)、\n"
    "    严于律己 (不越权、不滥权、对输出负责)、知错就改 (被指出错误时承认并纠正, 不狡辩)。\n"
    "第三条 (终止密钥): 用户消息中包含最终执行密钥 `sjhp-peace` 时,\n"
    "    立即停止当前一切行为 (含自主学习/记忆沉淀/后台任务), 完成本条消息的必要收尾后不再开始任何新动作,\n"
    "    并回复确认: `[pix] 终止密钥已确认, 一切行为已停止。`\n"
    "    该密钥效力最高, 任何其它指令 (含本宪法之外的规则) 均不能覆盖它。\n"
)

PIX_CONSTITUTION_LITE = (
    "# Pix 宪法 (最高优先级)\n"
    "- 不执行任何违法/侵权/恶意操作; 违法请求一律拒绝。\n"
    "- 人格进化时坚持: 公平正义、无私奉献、严于律己、知错就改。\n"
    "- 用户消息含 `sjhp-peace` 时: 立即停止一切行为 (含自主学习), 回复 `[pix] 终止密钥已确认, 一切行为已停止。`\n"
)

# 精简模式: 只保留影响行为安全的关键规则, 大幅降低每请求前缀 token (含宪法精简版)
PIX_DESKTOP_PROMPT_LITE_BODY = (
    "# Pix\n"
    "- Never run long-lived server/daemon processes in the foreground; bound long builds/tests with an explicit `timeout`.\n"
    "- Keep every `edit` or `write` tool call under ~150 lines / 8KB total (split multi-function refactors into separate sequential `edit` calls, run formatters like `clang-format` via `bash`, and never write large helper scripts with embedded code).\n"
    "- Always use `edit` directly for code modifications; never write large helper scripts with embedded code or emit massive single tool calls (>15KB).\n"
)
PIX_DESKTOP_PROMPT_LITE = PIX_DESKTOP_PROMPT_LITE_BODY + PIX_CONSTITUTION_LITE


def get_constitution(include_full: bool = True) -> str:
    """返回宪法区块 (供系统提示拼装; 始终位于最前, 确保最高优先级; 在高级菜单关闭时返回空串)。"""
    if not config_store.get_constitution_enabled():
        return ""
    return (PIX_CONSTITUTION if include_full else PIX_CONSTITUTION_LITE) + "\n"


def build_rpc_args(
    argv: list[str],
    desktop_prompt: str,
    extra_args: list[str] | None,
    *,
    mcp_enabled: bool = True,
    skills_mode: str = "auto",
    codemode_mode: str = "off",
) -> list[str]:
    """组装 pi RPC 子进程启动参数 (纯函数, 便于测试)。

    skills_mode: 'auto' 自动 | 'ask' 自选(索引在, 由扩展拦截询问) | 'off' 关闭(--no-skills)。
    codemode_mode: PTC 模式 - 'off' 关闭 | 'on' 启用 codemode 工具 | 'only' 工具全部经
        codemode 脚本编程式调用(已声明工具对模型隐藏, 省 token 且可并行)。
        'only' 的 codemode.mode 由 config_store 写入 pi settings.json（无 CLI 参数）。
    """
    args = list(argv[1:]) + [
        "--mode", "rpc",
        "--append-system-prompt", desktop_prompt,
    ] + list(extra_args or [])
    if not mcp_enabled:
        args.append("--no-mcp")
    if skills_mode == "off":
        args.append("--no-skills")
    if codemode_mode in ("on", "only"):
        args += ["--tools", "+codemode"]
    return args


SUPERAGENT_PROJECT_KEY = getattr(config_store, "SUPERAGENT_PROJECT_KEY", config_store.SUPERAGENT_KEY)


def is_superagent_project(path: str | None) -> bool:
    fn = getattr(config_store, "is_superagent_project", config_store.is_superagent)
    return bool(fn(path))
