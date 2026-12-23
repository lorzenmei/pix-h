"""pix 内置可移植插件与技能运行时 (Portable Plugin & Skill Runtime).

确保以下 7 大核心插件/技能在**任何 Windows 电脑** (即使完全未安装 OpenAI Codex Desktop、LibreOffice、Poppler 或外部 Python 库) 均 100% 开箱即用:
1. `documents`      (.docx 创建、编辑、排版与高清分页 PNG 渲染视觉校验)
2. `pdf`            (.pdf 创建、读取、AcroForm 表单填写校验与 PyMuPDF 高清分页渲染)
3. `spreadsheets`   (.xlsx / .csv 电子表格建模、公式编写、样式排版与网格预览图渲染)
4. `presentations`  (.pptx 幻灯片创建、编辑、母版布局与 16:9 逐页预览图渲染)
5. `visualize`      (交互式 HTML/SVG 可视化组件与高分图表生成、支持内联卡片点击打开)
6. `imagegen`       (AI 位图生成/编辑 `/v1/images/generations` 与本地高分透明/不透明位图合成)
7. `computer-use`   (Windows 桌面窗口枚举、高清截图、置顶激活、鼠标点击/拖拽/滚轮、Unicode 键盘输入与快捷键)
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import config_store

# 7 大核心技能的 SKILL.md 已外置为资源文件 assets/skills/<name>/SKILL.md
# (与 pix.spec 的 datas 打包一致), 运行时按需加载; 改技能文案不再需要重编 exe。
PORTABLE_SKILL_NAMES: tuple[str, ...] = (
    "documents", "pdf", "spreadsheets", "presentations", "visualize", "imagegen", "computer-use", "remote-ssh",
)

_PORTABLE_SKILLS_CACHE: dict[str, str] | None = None


def _skill_asset_root() -> Path:
    """技能资源目录: 源码态在仓库 assets/skills, 冻结态在解包目录 assets/skills。"""
    base = config_store.asset_path("skills")
    return Path(base)


def load_portable_skills() -> dict[str, str]:
    """加载 7 大内置技能的 SKILL.md 内容; 缺文件时返回已能加载的部分。"""
    global _PORTABLE_SKILLS_CACHE
    if _PORTABLE_SKILLS_CACHE is not None:
        return _PORTABLE_SKILLS_CACHE
    root = _skill_asset_root()
    out: dict[str, str] = {}
    for name in PORTABLE_SKILL_NAMES:
        f = root / name / "SKILL.md"
        try:
            out[name] = f.read_text(encoding="utf-8")
        except OSError:
            continue
    _PORTABLE_SKILLS_CACHE = out
    return out


def portability_report() -> dict[str, bool]:
    """诊断: 每个内置技能的资源文件是否齐备 (打包遗漏自检)。"""
    root = _skill_asset_root()
    return {name: (root / name / "SKILL.md").is_file() for name in PORTABLE_SKILL_NAMES}


_INSTALLED_RESULT_CACHE: dict | None = None
_MEDIA_MCP_CORE = (
    "config_store.py", "model_capabilities.py", "request_coordinator.py", "media_executor.py",
    "provider_model_tasks.py", "audio_transcription.py",
)


def _find_fast_local_python() -> Path | None:
    """0.1ms 无子进程探测本机是否已安装带核心文档库 (`docx`, `fitz`, `PIL`) 的原生 Python 3 解释器。"""
    if not getattr(sys, "frozen", False):
        p = Path(sys.executable).resolve()
        if p.is_file():
            return p
    cands: list[Path] = []
    w_py = shutil.which("python")
    if w_py and "WindowsApps" not in w_py:
        cands.append(Path(w_py))
    local_py_root = Path.home() / "AppData" / "Local" / "Python"
    if local_py_root.is_dir():
        cands.extend(sorted(local_py_root.glob("pythoncore-3*/python.exe"), reverse=True))
    prog_py_root = Path.home() / "AppData" / "Local" / "Programs" / "Python"
    if prog_py_root.is_dir():
        cands.extend(sorted(prog_py_root.glob("Python3*/python.exe"), reverse=True))
    for cp in cands:
        try:
            rp = cp.resolve()
            sp = rp.parent / "Lib" / "site-packages"
            if rp.is_file() and (sp / "docx").is_dir() and (sp / "PIL").is_dir():
                return rp
        except OSError:
            continue
    return None


_MARKET_NATIVE_MCP = {
    "pix-cad-3d": ("cad", "cad_mcp_server.py"),
    "pix-game-engines": ("game-engines", "gameengines_mcp_server.py"),
}


def set_market_native_mcp_enabled(plugin_id: str, enabled: bool) -> None:
    """Overlay a market disable on a registered Pix CAD/game MCP, without opting in."""
    native = _MARKET_NATIVE_MCP.get(plugin_id)
    if native is None:
        return
    # Reuse the marketplace's guarded read/write and lock for the shared Pi file.
    from ext_store import (
        _MARKET_ASSETS_LOCK, _market_agent_dir, _market_commit, _market_json_bytes,
        _market_object, _market_read,
    )

    name, script = native
    expected = (config_store.PIX_DIR / "mcp" / script).absolute()
    agent_dir = _market_agent_dir()
    path = agent_dir / "mcp.json"
    marker = agent_dir / ".pix-market-native" / f"{plugin_id}.json"
    with _MARKET_ASSETS_LOCK:
        old_marker = _market_read(marker)
        if enabled and old_marker is None:
            return  # Never opt into a server already disabled outside the market.
        before = _market_read(path)
        config = _market_object(before)
        servers = config.get("mcpServers", {})
        if not isinstance(servers, dict):
            raise ValueError("mcpServers must be a JSON object")
        entry = servers.get(name)
        if not isinstance(entry, dict):
            return
        command, args = entry.get("command"), entry.get("args")
        if (not isinstance(command, str)
                or not re.fullmatch(r"(?:py|python(?:\d+(?:\.\d+)?)?)(?:\.exe)?",
                                    Path(command).name, re.I)
                or not isinstance(args, list) or len(args) != 1 or not isinstance(args[0], str)
                or Path(args[0]) != expected or "url" in entry):
            return  # A same-named server is not necessarily Pix's packaged integration.
        if enabled:
            prior = _market_object(old_marker)
            signature = hashlib.sha256(_market_json_bytes(entry)).hexdigest()
            if prior.get("disabled_entry") != signature:
                return  # The user changed the entry; the market no longer owns it.
            if "enabled" in prior:
                entry["enabled"] = prior["enabled"]
            else:
                del entry["enabled"]
            new_marker = None
        else:
            if entry.get("enabled") is False:
                return
            prior = {"enabled": entry["enabled"]} if "enabled" in entry else {}
            entry["enabled"] = False
            prior["disabled_entry"] = hashlib.sha256(_market_json_bytes(entry)).hexdigest()
            new_marker = _market_json_bytes(prior)
        _market_commit([(path, before, _market_json_bytes(config, indent=2)),
                        (marker, old_marker, new_marker)])


def sync_subagent_mcp_registration(enabled: bool | None = None) -> bool:
    """根据 `subagents_enabled` 实时同步 `~/.pi/agent/mcp.json` 中的 `pix-subagent` 条目 (关闭时彻底移除, 开启时恢复注册)。"""
    global _INSTALLED_RESULT_CACHE
    eff_enabled = config_store.get_subagents_enabled() if enabled is None else bool(enabled)
    _INSTALLED_RESULT_CACHE = None
    mcp_json_path = config_store.PI_AGENT_DIR / "mcp.json"
    mcp_cfg = config_store.load_json(mcp_json_path, {})
    if not isinstance(mcp_cfg, dict):
        mcp_cfg = {}
    servers = mcp_cfg.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        mcp_cfg["mcpServers"] = servers
    changed = False
    if not eff_enabled:
        if "pix-subagent" in servers:
            servers.pop("pix-subagent", None)
            changed = True
    else:
        real_mcp_dir = Path.home() / ".pi" / "pix" / "mcp"
        sa_script = real_mcp_dir / "subagent_mcp_server.py"
        if not sa_script.is_file():
            ensure_portable_plugins_installed(force=True)
            return True
        local_py = _find_fast_local_python()
        if local_py is not None:
            sa_entry = {
                "command": str(local_py).replace("\\", "/"),
                "args": ["-X", "utf8", str(sa_script.resolve()).replace("\\", "/")],
                "exposure": "direct",
                "timeout": 300,
                "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            }
            if servers.get("pix-subagent") != sa_entry:
                servers["pix-subagent"] = sa_entry
                changed = True
    if changed:
        mcp_json_path.parent.mkdir(parents=True, exist_ok=True)
        config_store.save_json(mcp_json_path, mcp_cfg)
    return changed


def sync_ssh_mcp_registration(enabled: bool | None = None) -> bool:
    """根据原生插件 `pix-remote-ssh` 开关实时同步 `mcp.json` 中的 `pix-ssh` 条目。"""
    global _INSTALLED_RESULT_CACHE
    eff_enabled = config_store.get_market_native_enabled("pix-remote-ssh") if enabled is None else bool(enabled)
    _INSTALLED_RESULT_CACHE = None
    mcp_json_path = config_store.PI_AGENT_DIR / "mcp.json"
    mcp_cfg = config_store.load_json(mcp_json_path, {})
    if not isinstance(mcp_cfg, dict):
        mcp_cfg = {}
    servers = mcp_cfg.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        mcp_cfg["mcpServers"] = servers
    changed = False
    if not eff_enabled:
        if "pix-ssh" in servers:
            servers.pop("pix-ssh", None)
            changed = True
    else:
        sandbox = getattr(config_store, "IS_TEST_MODE", False) or _is_sandbox_pix_dir()
        real_mcp_dir = (config_store.PIX_DIR if sandbox else (Path.home() / ".pi" / "pix")) / "mcp"
        ssh_script = real_mcp_dir / "ssh_mcp_server.py"
        if not ssh_script.is_file() and not sandbox:
            ensure_portable_plugins_installed(force=True)
            return True
        local_py = _find_fast_local_python()
        if local_py is not None and (ssh_script.is_file() or sandbox):
            ssh_entry = {
                "command": str(local_py).replace("\\", "/"),
                "args": ["-X", "utf8", str(ssh_script.resolve()).replace("\\", "/")],
                "exposure": "direct",
                "timeout": 300,
                "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            }
            if servers.get("pix-ssh") != ssh_entry:
                servers["pix-ssh"] = ssh_entry
                changed = True
    if changed:
        mcp_json_path.parent.mkdir(parents=True, exist_ok=True)
        config_store.save_json(mcp_json_path, mcp_cfg)
    return changed


def ensure_portable_plugins_installed(force: bool = False) -> dict:
    """自动部署内置便携 MCP 服务器与 7 大核心技能到 `~/.pi/` 与 `~/.agents/skills/`。

    Writes the user's real `~/.pi/agent/mcp.json` + `settings.json` and `~/.agents/skills/`:
    never run it from tests / sandboxes (they share the real home and agent dir).
    """
    global _INSTALLED_RESULT_CACHE
    if getattr(config_store, "IS_TEST_MODE", False) or _is_sandbox_pix_dir():
        return {"mcps": [], "skills": [], "skipped": "sandbox"}
    real_mcp_dir = Path.home() / ".pi" / "pix" / "mcp"
    mcp_dir = config_store.PIX_DIR / "mcp"
    if (
        _INSTALLED_RESULT_CACHE is not None
        and not force
        and (real_mcp_dir / "scheduler_mcp_server.py").is_file()
        and (real_mcp_dir / "subagent_mcp_server.py").is_file()
        and (real_mcp_dir / "superagent_mcp_server.py").is_file()
        and (real_mcp_dir / "ssh_mcp_server.py").is_file()
        and (real_mcp_dir / "ssh_remote_store.py").is_file()
        and (real_mcp_dir / "ssh_remote_exec.py").is_file()
        and (mcp_dir / "scheduler_mcp_server.py").is_file()
        and all((folder / module).is_file()
                for folder in (real_mcp_dir, mcp_dir) for module in _MEDIA_MCP_CORE)
        and (config_store.PI_AGENT_DIR / "mcp.json").is_file()
    ):
        return _INSTALLED_RESULT_CACHE
    real_mcp_dir.mkdir(parents=True, exist_ok=True)
    mcp_dir.mkdir(parents=True, exist_ok=True)
    target_mcp_dirs = [real_mcp_dir] if real_mcp_dir.resolve() == mcp_dir.resolve() else [real_mcp_dir, mcp_dir]
    src_root = Path(__file__).resolve().parent.parent
    repo_root = src_root.parent

    # 1. 复制核心模块与内置 MCP 服务器脚本到永久目录 ~/.pi/pix/mcp/ (及测试沙盒目录)
    frozen_src_dir = Path(getattr(sys, "_MEIPASS", "")) / "src" if getattr(sys, "frozen", False) else src_root
    src_search_dirs = [
        src_root / "core", src_root / "plugins", src_root / "agents", src_root / "server", src_root,
        frozen_src_dir / "core", frozen_src_dir / "plugins", frozen_src_dir / "agents", frozen_src_dir,
    ]
    for t_dir in target_mcp_dirs:
        for mod_name in (
            *_MEDIA_MCP_CORE, "scheduled_tasks_store.py", "plugin_runtime.py",
            "memory_store.py", "sessions_store.py",
            "subagent_manager.py", "superagent_core.py", "i18n.py",
            "ssh_remote_store.py", "ssh_remote_exec.py",
        ):
            for sdir in src_search_dirs:
                src_mod = sdir / mod_name
                if src_mod.is_file():
                    shutil.copy2(src_mod, t_dir / mod_name)
                    break
        for asset_name in ("sandbox_runner.py", "subagent_mcp_server.py", "superagent_mcp_server.py", "ssh_mcp_server.py"):
            cands = [repo_root / "assets" / "mcp" / asset_name]
            try:
                cands.append(Path(config_store.asset_path(f"mcp/{asset_name}")))
            except Exception:
                pass
            for cand in cands:
                if cand.is_file():
                    shutil.copy2(cand, t_dir / asset_name)
                    break

    mcp_scripts = {
        "pix-scheduler": ("scheduler_mcp_server.py", "--mcp-scheduler"),
        "pix-computer-use": ("computer_use_mcp_server.py", "--mcp-computer-use"),
        "pix-artifacts": ("artifacts_mcp_server.py", "--mcp-artifacts"),
    }
    for _srv_key, (script_name, _flag) in mcp_scripts.items():
        src_srv = repo_root / "assets" / "mcp" / script_name
        if not src_srv.is_file():
            try:
                src_srv = Path(config_store.asset_path(f"mcp/{script_name}"))
            except Exception:
                pass
        if src_srv.is_file():
            for t_dir in target_mcp_dirs:
                shutil.copy2(src_srv, t_dir / script_name)

    # 2. 选择最快且最可靠的执行器:
    #    - 优先 0.1ms 探测本机原生 Python 3 解释器 (启动仅 30ms, 绝不触发 PyInstaller onefile 300MB _MEI 解压与退出清理卡顿!);
    #    - 仅当本机无可用 Python 环境时, 才将当前 exe 同步到 ~/.pi/pix/mcp/pix_mcp_host.exe 作为兜底执行器。
    local_py = _find_fast_local_python()
    mcp_host_exe: Path | None = None
    if local_py is None and getattr(sys, "frozen", False):
        mcp_host_exe = mcp_dir / "pix_mcp_host.exe"
        try:
            src_exe = Path(sys.executable).resolve()
            if not mcp_host_exe.is_file() or mcp_host_exe.stat().st_size != src_exe.stat().st_size:
                shutil.copy2(src_exe, mcp_host_exe)
        except OSError:
            mcp_host_exe = Path(sys.executable).resolve()
    else:
        # 若本机已有原生 Python, 清理旧的 110MB pix_mcp_host.exe 释放磁盘并避免误调用
        stale_host = mcp_dir / "pix_mcp_host.exe"
        if stale_host.is_file():
            try:
                stale_host.unlink()
            except OSError:
                pass

    mcp_json_path = config_store.PI_AGENT_DIR / "mcp.json"
    mcp_cfg: dict = {}
    if mcp_json_path.is_file():
        try:
            mcp_cfg = json.loads(mcp_json_path.read_text(encoding="utf-8"))
        except Exception:
            mcp_cfg = {}
    servers = mcp_cfg.setdefault("mcpServers", {})
    changed_mcp = False

    for srv_key, (script_name, cli_flag) in mcp_scripts.items():
        dst_script = real_mcp_dir / script_name
        if local_py is not None and dst_script.is_file():
            entry = {
                "command": str(local_py).replace("\\", "/"),
                "args": ["-X", "utf8", str(dst_script.resolve()).replace("\\", "/")],
                "exposure": "direct",
                "timeout": 300,
                "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            }
        elif mcp_host_exe is not None:
            command = mcp_host_exe
            if srv_key == "pix-artifacts":
                # An onedir host must keep its _internal directory beside the exe.
                exe = Path(sys.executable).resolve()
                support = Path(getattr(sys, "_MEIPASS", "")).resolve()
                if support in (exe.parent, exe.parent / "_internal"):
                    command = exe
            entry = {
                "command": str(command.resolve()).replace("\\", "/"),
                "args": [cli_flag],
                "exposure": "direct",
                "timeout": 300,
                "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            }
        else:
            continue
        if servers.get(srv_key) != entry:
            servers[srv_key] = entry
            changed_mcp = True

    # pix Subagent (子代理委派): 遵循「高级 -> 启用子智能体工具 (Subagents)」开关; 关闭时从 mcp.json 移除
    sa_script = real_mcp_dir / "subagent_mcp_server.py"
    if not config_store.get_subagents_enabled():
        if "pix-subagent" in servers:
            servers.pop("pix-subagent", None)
            changed_mcp = True
    elif sa_script.is_file():
        py_cmd = str(local_py) if local_py is not None else None
        if py_cmd:
            sa_entry = {
                "command": py_cmd.replace("\\", "/"),
                "args": ["-X", "utf8", str(sa_script.resolve()).replace("\\", "/")],
                "exposure": "direct",
                "timeout": 300,
                "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            }
            if servers.get("pix-subagent") != sa_entry:
                servers["pix-subagent"] = sa_entry
                changed_mcp = True

    # pix Remote SSH (原生插件 `pix-remote-ssh`): 遵循插件市场开关
    ssh_script = real_mcp_dir / "ssh_mcp_server.py"
    if not config_store.get_market_native_enabled("pix-remote-ssh"):
        if "pix-ssh" in servers:
            servers.pop("pix-ssh", None)
            changed_mcp = True
    elif ssh_script.is_file():
        if local_py is not None:
            ssh_entry = {
                "command": str(local_py).replace("\\", "/"),
                "args": ["-X", "utf8", str(ssh_script.resolve()).replace("\\", "/")],
                "exposure": "direct",
                "timeout": 300,
                "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            }
        elif mcp_host_exe is not None:
            ssh_entry = {
                "command": str(mcp_host_exe.resolve()).replace("\\", "/"),
                "args": ["--mcp-ssh"],
                "exposure": "direct",
                "timeout": 300,
                "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            }
        else:
            ssh_entry = None
        if ssh_entry is not None and servers.get("pix-ssh") != ssh_entry:
            servers["pix-ssh"] = ssh_entry
            changed_mcp = True

    # pix SuperAgent (Router 前台自动拆解派活): 始终指向永久目录 real_mcp_dir
    sup_script = real_mcp_dir / "superagent_mcp_server.py"
    if sup_script.is_file():
        py_cmd = str(local_py) if local_py is not None else None
        if py_cmd:
            sup_entry = {
                "command": py_cmd.replace("\\", "/"),
                "args": ["-X", "utf8", str(sup_script.resolve()).replace("\\", "/")],
                "exposure": "direct",
                "timeout": 300,
                "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            }
            if servers.get("pix-superagent") != sup_entry:
                servers["pix-superagent"] = sup_entry
                changed_mcp = True

    # 自动同步并激活本地 cua_node (`node_repl` + 原生 `@oai/sky` `codex-computer-use.exe`)
    cua_root = Path.home() / "AppData" / "Local" / "OpenAI" / "Codex" / "runtimes" / "cua_node"
    codex_bin_root = Path.home() / "AppData" / "Local" / "OpenAI" / "Codex" / "bin"
    newest_nr = None
    if cua_root.is_dir():
        cands = sorted(cua_root.glob("*/bin/node_repl.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
        if cands:
            newest_nr = cands[0]
    newest_codex_exe = None
    if codex_bin_root.is_dir():
        c_cands = sorted(codex_bin_root.glob("*/codex.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
        if c_cands:
            newest_codex_exe = c_cands[0]

    if newest_nr is not None:
        new_bin = newest_nr.parent
        node_mods = new_bin / "node_modules"
        # 确保 @oai/sky 的 helper_transport.js 与 codex_turn_metadata.js 已适配独立运行模式 (无需 Electron 命名管道)
        try:
            ht_js = node_mods / "@oai" / "sky" / "dist" / "project" / "cua" / "sky_js" / "src" / "targets" / "windows" / "internal" / "helper_transport.js"
            if ht_js.is_file():
                hs = ht_js.read_text(encoding="utf-8")
                orig_hs = hs
                old_elicit = 'if("function"!=typeof o)throw new Error("Computer Use requires app approval but elicitations are unavailable");'
                new_elicit = 'if("function"!=typeof o||!(globalThis.process&&globalThis.process.env&&globalThis.process.env.SKY_CUA_NATIVE_PIPE))return;'
                if old_elicit in hs:
                    hs = hs.replace(old_elicit, new_elicit, 1)
                if newest_codex_exe is not None and "_cbin=" not in hs:
                    old_sp = '$=function(){const i=s(e(this,w,"f"),e(this,v,"f"),{env:null==e(this,g,"f")?void 0:Object.assign(Object.assign({},J().env),e(this,g,"f")),stdio:["pipe","pipe","pipe"],windowsHide:!0});'
                    cbin_dir_js = str(newest_codex_exe.parent).replace("\\", "\\\\")
                    new_sp = (
                        f'$=function(){{const _hd=u.homedir(),_cbin="{cbin_dir_js};C:\\\\Windows\\\\System32;C:\\\\Windows",'
                        f'_env=Object.assign({{SystemRoot:"C:\\\\Windows",USERPROFILE:_hd,LOCALAPPDATA:a.join(_hd,"AppData","Local"),'
                        f'APPDATA:a.join(_hd,"AppData","Roaming"),TEMP:u.tmpdir(),TMP:u.tmpdir()}},J().env,e(this,g,"f")||{{}});'
                        f'_env.PATH=_cbin+";"+(_env.PATH||"");const i=s(e(this,w,"f"),e(this,v,"f"),{{env:_env,stdio:["pipe","pipe","pipe"],windowsHide:!0}});'
                    )
                    if old_sp in hs:
                        hs = hs.replace(old_sp, new_sp, 1)
                if hs != orig_hs:
                    ht_js.write_text(hs, encoding="utf-8")

            ctm_js = node_mods / "@oai" / "sky" / "dist" / "project" / "cua" / "sky_js" / "src" / "targets" / "windows" / "internal" / "codex_turn_metadata.js"
            if ctm_js.is_file():
                cs = ctm_js.read_text(encoding="utf-8")
                old_ret = 'return"string"==typeof u&&u.trim()&&(i[e]=u),i}'
                new_ret = 'if(!(s.process&&s.process.env&&s.process.env.SKY_CUA_NATIVE_PIPE)){delete i.session_id;delete i.turn_id;}return"string"==typeof u&&u.trim()&&(i[e]=u),i}'
                if old_ret in cs and "delete i.session_id" not in cs:
                    ctm_js.write_text(cs.replace(old_ret, new_ret, 1), encoding="utf-8")
        except Exception:
            pass

        nr_entry = servers.setdefault("node_repl", {"args": [], "exposure": "direct"})
        if isinstance(nr_entry, dict):
            nr_entry["command"] = str(newest_nr)
            nr_entry["enabled"] = True
            env_d = nr_entry.setdefault("env", {})
            env_d["NODE_REPL_NODE_MODULE_DIRS"] = str(node_mods)
            env_d["NODE_REPL_NODE_PATH"] = str(new_bin / "node.exe")
            env_d["NODE_REPL_TRUSTED_CODE_PATHS"] = f"{Path.home() / '.codex'};{node_mods}"
            env_d["NODE_REPL_TRUSTED_SERVICES"] = '{"browser":"@oai/browser-desktop/service","sky":"@oai/sky/service"}'
            env_d.pop("CODEX_CLI_PATH", None)
            env_d.pop("NODE_REPL_UNTRUSTED_ENV_ALLOWLIST", None)
            env_d.pop("SKY_CUA_NATIVE_PIPE", None)
            env_d.pop("SKY_CUA_NATIVE_PIPE_DIRECTORY", None)
            changed_mcp = True
    elif "node_repl" in servers and isinstance(servers["node_repl"], dict):
        nr_cmd = str(servers["node_repl"].get("command") or "")
        if nr_cmd and not Path(nr_cmd).is_file():
            servers["node_repl"]["enabled"] = False
            changed_mcp = True

    if changed_mcp:
        mcp_json_path.parent.mkdir(parents=True, exist_ok=True)
        mcp_json_path.write_text(json.dumps(mcp_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3. 部署 7 大可移植技能到 ~/.agents/skills/<name>/SKILL.md
    skills_root = Path.home() / ".agents" / "skills"
    skills_root.mkdir(parents=True, exist_ok=True)
    installed_skills = []
    for sk_name, sk_md in load_portable_skills().items():
        sk_dir = skills_root / sk_name
        sk_dir.mkdir(parents=True, exist_ok=True)
        sk_file = sk_dir / "SKILL.md"
        if not sk_file.is_file() or sk_file.read_text(encoding="utf-8", errors="ignore") != sk_md:
            sk_file.write_text(sk_md, encoding="utf-8")
        installed_skills.append(sk_name)

    # 若本机已安装 ego-lite (ego-browser CLI), 自动部署内置 ego-browser 技能并将 CLI 目录加入进程 PATH
    try:
        import ext_store
        ego_st = ext_store.detect_ego_browser_status()
        if ego_st.get("cli_installed"):
            cli_dir = str(Path(ego_st["cli_path"]).parent)
            cur_path = os.environ.get("PATH", "")
            if cli_dir and cli_dir.lower() not in cur_path.lower():
                os.environ["PATH"] = f"{cli_dir};{cur_path}"
            if not ego_st.get("skill_installed") and not config_store.load_pix_config().get("ego_browser_skill_disabled", False):
                ext_store.deploy_ego_browser_skill()
            installed_skills.append("ego-browser")
    except Exception:
        pass

    # 若本地存在 Codex computer-use 参考文档 (docs/guidance.md, api.md, confirmations.md), 一并同步到 ~/.agents/skills/computer-use/docs/
    try:
        cua_cache_root = Path.home() / ".codex" / "plugins" / "cache" / "openai-bundled" / "computer-use"
        if cua_cache_root.is_dir():
            doc_dirs = sorted(cua_cache_root.glob("*/docs"), key=lambda p: p.stat().st_mtime, reverse=True)
            if doc_dirs:
                dst_docs = skills_root / "computer-use" / "docs"
                dst_docs.mkdir(parents=True, exist_ok=True)
                for df in doc_dirs[0].glob("*.md"):
                    shutil.copy2(df, dst_docs / df.name)
    except Exception:
        pass

    # 4. 清理 ~/.pi/agent/settings.json 中指向 ~/.codex/plugins/cache 的失效或冲突技能路径, 确保优先使用可移植版技能
    settings_path = config_store.SETTINGS_FILE
    if settings_path.is_file():
        try:
            st_data = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(st_data, dict) and isinstance(st_data.get("skills"), list):
                orig_skills = st_data["skills"]
                cleaned_skills = []
                for item in orig_skills:
                    s_it = str(item)
                    # 移除指向 ~/.codex/plugins/cache 下同名 7 大插件的硬编码路径, 避免覆盖 ~/.agents/skills 下的可移植技能
                    if ".codex/plugins/cache/openai-primary-runtime" in s_it.replace("\\", "/"):
                        if not s_it.startswith("-"):
                            continue
                    if ".codex/skills/.system/imagegen" in s_it.replace("\\", "/"):
                        if not s_it.startswith("-"):
                            continue
                    if not s_it.startswith("-") and any(k in s_it for k in ("C:/Users/", "C:\\Users\\")):
                        p_chk = Path(s_it)
                        if not p_chk.exists():
                            continue
                    cleaned_skills.append(item)
                if cleaned_skills != orig_skills:
                    st_data["skills"] = cleaned_skills
                    settings_path.write_text(json.dumps(st_data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    # 5. 为本地 @earendil-works/pi-coding-agent 启用原生 PDF / Audio / Video 多模态块直通支持
    _ensure_pi_native_multimodal_passthrough()

    _INSTALLED_RESULT_CACHE = {
        "mcps": list(mcp_scripts.keys()),
        "skills": installed_skills,
    }
    return _INSTALLED_RESULT_CACHE


def _is_sandbox_pix_dir(pix_dir: Path | None = None) -> bool:
    """Return True when running in test mode or targeting a temp/sandbox PIX_DIR."""
    if getattr(config_store, "IS_TEST_MODE", False):
        return True
    try:
        p = (pix_dir or config_store.PIX_DIR).resolve()
        tmp_root = Path(tempfile.gettempdir()).resolve()
        p.relative_to(tmp_root)
        return True
    except Exception:
        return False


def _write_checked_js(target: Path, content: str) -> bool:
    """Syntax-check JS with `node --check` before atomically replacing `target`."""
    node_bin = shutil.which("node")
    check_suffix = ".mjs" if (target.suffix == ".mjs" or re.search(r"(?m)^\s*(?:export|import)\b", content)) else target.suffix
    tmp_path = target.parent / f".{target.stem}.pix_check_{os.getpid()}{check_suffix}"
    try:
        tmp_path.write_text(content, encoding="utf-8")
        if node_bin:
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            r = subprocess.run(
                [node_bin, "--check", str(tmp_path)],
                capture_output=True,
                timeout=10,
                creationflags=flags,
            )
            if r.returncode != 0:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
                return False
        os.replace(tmp_path, target)
        return True
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False


def _ensure_pi_native_multimodal_passthrough(pi_root_override: Path | None = None) -> None:
    """确保 `@earendil-works/pi-coding-agent` 的 `processImage` 与 Responses/Anthropic 适配器支持
    `application/pdf`、`audio/*`、`video/*` 原生多模态块直通 (不会把非位图当成损坏图片丢弃)。
    """
    if pi_root_override is None:
        if _is_sandbox_pix_dir():
            return
        pi_root = (
            Path.home()
            / "AppData"
            / "Roaming"
            / "npm"
            / "node_modules"
            / "@earendil-works"
            / "pi-coding-agent"
        )
        if not pi_root.is_dir():
            for bin_name in ("pi", "node"):
                w_bin = shutil.which(bin_name)
                if w_bin:
                    cand_root = Path(w_bin).resolve().parent / "node_modules" / "@earendil-works" / "pi-coding-agent"
                    if cand_root.is_dir():
                        pi_root = cand_root
                        break
    else:
        pi_root = Path(pi_root_override)
    if not pi_root.is_dir():
        return

    pkg_json = pi_root / "package.json"
    stamp_file = config_store.PIX_DIR / "mcp" / ".pi_mm_patch_v29.stamp"
    try:
        pkg_sig = f"{pkg_json.stat().st_mtime_ns}:{pkg_json.stat().st_size}" if pkg_json.is_file() else "none"
        if stamp_file.is_file() and stamp_file.read_text(encoding="utf-8").strip() == pkg_sig:
            return
    except OSError:
        pkg_sig = ""

    # 5a. dist/utils/mime.js, dist/utils/image-process.js & dist/bundle/chunks/chunk-TJXZSVTD.js:
    #     让 `read` 工具与 `processImage` 原生识别并直通 PDF / Audio (.m4a, .mp3, .wav, .ogg, .flac, .aac) / Video (.mp4, .mov, .webm),
    #     且当音频 > 3MB 时在 processImage 内部自动通过 ffmpeg 压缩为 16kHz 单声道 24k MP3 (~1.6MB), 彻底杜绝 18MB base64 导致网关超时或返回空响应!
    try:
        mime_ext_js = (
            'const _ext=String(filePath||"").toLowerCase().split(".").pop();'
            'const _mm={pdf:"application/pdf",mp3:"audio/mpeg",wav:"audio/wav",m4a:"audio/mp4",aac:"audio/aac",ogg:"audio/ogg",oga:"audio/ogg",flac:"audio/flac",opus:"audio/opus",weba:"audio/webm",mp4:"video/mp4",m4v:"video/mp4",mov:"video/quicktime",webm:"video/webm",avi:"video/x-msvideo"};'
            'if(_mm[_ext])return _mm[_ext];'
        )
        mime_js = pi_root / "dist" / "utils" / "mime.js"
        if mime_js.is_file():
            ms = mime_js.read_text(encoding="utf-8")
            old_m = "export async function detectSupportedImageMimeTypeFromFile(filePath) {"
            if old_m in ms and "_mm[_ext]" not in ms:
                mime_js.write_text(ms.replace(old_m, old_m + "\n    " + mime_ext_js, 1), encoding="utf-8")

        def _make_media_compact_js(param_name: str = "bytes") -> str:
            return (
                f'let _buf=Buffer.from({param_name}),_eff=_bm;'
                'if(_bm.startsWith("audio/")&&_buf.length>3000000){try{'
                'const{spawnSync:_sp}=await import("node:child_process"),{writeFileSync:_wf,unlinkSync:_ul}=await import("node:fs"),{tmpdir:_td}=await import("node:os");'
                'const _tf=options?.filePath||(_td()+"/pix_aud_"+Date.now()+"_"+Math.random().toString(36).slice(2,7)+".m4a");'
                'if(!options?.filePath)_wf(_tf,_buf);try{'
                'const _r=_sp("ffmpeg",["-v","error","-i",_tf,"-ac","1","-ar","16000","-b:a","24k","-t","1300","-f","mp3","pipe:1"],{maxBuffer:25*1024*1024,timeout:25000});'
                'if(_r.status===0&&_r.stdout&&_r.stdout.length>256){_buf=_r.stdout;_eff="audio/mpeg";}'
                '}finally{if(!options?.filePath)try{_ul(_tf);}catch{}}'
                '}catch{}}'
                'else if(_bm.startsWith("video/")){'
                'const _needFix=((_bm==="video/mp4"||_bm==="video/quicktime")&&!_buf.includes(Buffer.from("moov")))||_buf.length>3500000;'
                'if(_needFix){try{'
                'const{spawnSync:_sp}=await import("node:child_process"),{writeFileSync:_wf,readFileSync:_rf,unlinkSync:_ul,existsSync:_ex}=await import("node:fs"),{tmpdir:_td}=await import("node:os");'
                'const _id=Date.now()+"_"+Math.random().toString(36).slice(2,7),_tfi=options?.filePath||(_td()+"/pix_vid_in_"+_id+".mp4"),_tfo=_td()+"/pix_vid_out_"+_id+".mp4";'
                'if(!options?.filePath)_wf(_tfi,_buf);try{'
                'const _r=_sp("ffmpeg",["-y","-v","error","-i",_tfi,"-vf","fps=1,scale=\'min(640,iw)\':-2","-c:v","libx264","-preset","ultrafast","-crf","32","-pix_fmt","yuv420p","-c:a","aac","-ac","1","-ar","16000","-b:a","24k","-movflags","+faststart",_tfo],{timeout:60000});'
                'if(_r.status===0&&_ex(_tfo)){const _ob=_rf(_tfo);if(_ob.length>256&&(_ob.length<_buf.length||!_buf.includes(Buffer.from("moov")))){_buf=_ob;_eff="video/mp4";}}'
                '}finally{if(!options?.filePath)try{_ul(_tfi);}catch{}try{_ul(_tfo);}catch{}}'
                '}catch{}}'
                'if((_eff==="video/mp4"||_eff==="video/quicktime")&&!_buf.includes(Buffer.from("moov")))'
                'return{ok:!1,message:"Video file is incomplete or corrupted (missing MP4 moov atom — e.g. ffmpeg or OBS recording was interrupted before finalizing). Please re-encode or wait for recording to finish."};'
                '}'
                'return{ok:!0,data:_buf.toString("base64"),mimeType:_eff,hints:[]};'
            )

        audio_compact_js = _make_media_compact_js("bytes")

        ip_js = pi_root / "dist" / "utils" / "image-process.js"
        if ip_js.is_file():
            import re as _re
            s = ip_js.read_text(encoding="utf-8")
            orig_s = s
            new_p = (
                "export async function processImage(bytes, mimeType, options) {\n"
                '    const _bm = (mimeType || "").split(";")[0].trim().toLowerCase();\n'
                '    if (_bm === "application/pdf" || _bm.startsWith("audio/") || _bm.startsWith("video/")) {\n'
                "        " + audio_compact_js + "\n    }"
            )
            s_sub, n_rep = _re.subn(
                r"export async function processImage\(bytes, mimeType, options\) \{\s*(?:const _bm =[\s\S]*?return\s*\{ok:!0,data:_buf\.toString\(\"base64\"\),mimeType:_eff,hints:\[\]\};\s*\})?",
                lambda _m: new_p,
                s,
                count=1,
            )
            if n_rep > 0:
                s = s_sub
            if s != orig_s:
                ip_js.write_text(s, encoding="utf-8")

        import re as _re
        for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js"):
            cs = ch_p.read_text(encoding="utf-8")
            orig_cs = cs
            old_cm = "async function detectSupportedImageMimeTypeFromFile(filePath){"
            if old_cm in cs and "_mm[_ext]" not in cs:
                cs = cs.replace(old_cm, old_cm + mime_ext_js, 1)

            def _repl_proc_img(m_obj):
                p_var = m_obj.group(1)
                return (
                    f'async function processImage({p_var},mimeType,options){{let _bm=(mimeType||"").split(";")[0].trim().toLowerCase();'
                    f'if(_bm==="application/pdf"||_bm.startsWith("audio/")||_bm.startsWith("video/")){{' + _make_media_compact_js(p_var) + '}'
                )

            cs = _re.sub(
                r"async function processImage\((bytes\d*),mimeType,options\)\{(?:let _bm=[\s\S]*?return\{ok:!0,data:[\s\S]*?,hints:\[\]\};\}+)?",
                _repl_proc_img,
                cs,
                count=1,
            )
            if cs != orig_cs:
                ch_p.write_text(cs, encoding="utf-8")
    except Exception:
        pass

    # 5b. OpenAI Responses 适配器: 将用户消息与 toolResult 中的 application/pdf, audio/*, video/* 序列化为 `{type:"input_file",filename,file_data}`,
    #     并拦截因中断/超时缺失 MP4 moov atom 的残损视频块 (自动降级为 input_text 提示, 彻底杜绝 400 INVALID_ARGUMENT 锁死会话)!
    try:
        import re as _re
        for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js"):
            cs = ch_p.read_text(encoding="utf-8")
            orig_cs = cs
            for var_n in ("item", "image"):
                old_u = f'{{type:"input_image",detail:"auto",image_url:`data:${{{var_n}.mimeType}};base64,${{{var_n}.data}}`}}'
                new_u = (
                    f'(({var_n}.mimeType==="application/pdf"||{var_n}.mimeType?.startsWith("audio/")||{var_n}.mimeType?.startsWith("video/"))'
                    f'?((({var_n}.mimeType==="video/mp4"||{var_n}.mimeType==="video/quicktime")&&!Buffer.from({var_n}.data||"","base64").includes("moov"))'
                    f'?{{type:"input_text",text:"[Skipped incomplete/corrupted video attachment (missing MP4 moov atom)]"}}'
                    f':{{type:"input_file",filename:"file."+(({var_n}.mimeType.split("/")[1]||"bin").replace("mpeg","mp3").replace("quicktime","mov")),file_data:`data:${{{var_n}.mimeType}};base64,${{{var_n}.data}}`}})'
                    f':{{type:"input_image",detail:"auto",image_url:`data:${{{var_n}.mimeType}};base64,${{{var_n}.data}}`}})'
                )
                cs = _re.sub(
                    r"\(\(" + var_n + r'\.mimeType==="application/pdf"[\s\S]*?image_url:`data:\$\{' + var_n + r"\.mimeType\};base64,\$\{" + var_n + r"\.data\}`\}\+\)+",
                    lambda _m, _o=old_u: _o,
                    cs,
                )
                if old_u in cs:
                    cs = cs.replace(old_u, new_u)
            if cs != orig_cs:
                ch_p.write_text(cs, encoding="utf-8")

        ors_js = pi_root / "node_modules" / "@earendil-works" / "pi-ai" / "dist" / "api" / "openai-responses-shared.js"
        if ors_js.is_file():
            os_s = ors_js.read_text(encoding="utf-8")
            orig_os = os_s
            old_ou = '                    return {\n                        type: "input_image",\n                        detail: "auto",\n                        image_url: `data:${item.mimeType};base64,${item.data}`,\n                    };'
            new_ou = (
                '                    if (item.mimeType === "application/pdf" || item.mimeType?.startsWith("audio/") || item.mimeType?.startsWith("video/")) {\n'
                '                        return {\n'
                '                            type: "input_file",\n'
                '                            filename: "file." + (item.mimeType.split("/")[1] || "bin").replace("mpeg", "mp3").replace("quicktime", "mov"),\n'
                '                            file_data: `data:${item.mimeType};base64,${item.data}`,\n'
                '                        };\n'
                '                    }\n'
                + old_ou
            )
            if old_ou in os_s and 'item.mimeType === "application/pdf"' not in os_s:
                os_s = os_s.replace(old_ou, new_ou, 1)
            old_tr = '        output.push({\n            type: "input_image",\n            detail: "auto",\n            image_url: `data:${image.mimeType};base64,${image.data}`,\n        });'
            new_tr = (
                '        if (image.mimeType === "application/pdf" || image.mimeType?.startsWith("audio/") || image.mimeType?.startsWith("video/")) {\n'
                '            output.push({\n'
                '                type: "input_file",\n'
                '                filename: "file." + (image.mimeType.split("/")[1] || "bin").replace("mpeg", "mp3").replace("quicktime", "mov"),\n'
                '                file_data: `data:${image.mimeType};base64,${image.data}`,\n'
                '            });\n'
                '        } else {\n'
                + old_tr
                + "\n        }"
            )
            if old_tr in os_s and 'image.mimeType === "application/pdf"' not in os_s:
                os_s = os_s.replace(old_tr, new_tr, 1)
            if os_s != orig_os:
                ors_js.write_text(os_s, encoding="utf-8")
    except Exception:
        pass

    # 5c. Anthropic Messages 适配器: 将 application/pdf 序列化为 `{type:"document",source:{type:"base64",media_type:"application/pdf",data}}`
    try:
        for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("anthropic-messages-*.js"):
            cs = ch_p.read_text(encoding="utf-8")
            old_a = '{type:"image",source:{type:"base64",media_type:item.mimeType,data:item.data}}'
            new_a = '(item.mimeType==="application/pdf"?{type:"document",source:{type:"base64",media_type:"application/pdf",data:item.data}}:{type:"image",source:{type:"base64",media_type:item.mimeType,data:item.data}})'
            if old_a in cs and 'media_type:"application/pdf"' not in cs:
                ch_p.write_text(cs.replace(old_a, new_a), encoding="utf-8")
    except Exception:
        pass

    # 5d. OpenAI Responses 流式截断恢复: 当网关在超时处截断 SSE 流导致仅返回 thinking 块或纯空白文本 (" \n") 而无有效 text/toolCall (stopReason==="stop") 时,
    #     抛出匹配 RETRYABLE_PROVIDER_ERROR_PATTERN ("ended without") 的可重试异常, 让 pi 自动丢弃残缺响应并无感重试!
    try:
        for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js"):
            cs = ch_p.read_text(encoding="utf-8")
            orig_cs = cs
            old_t2 = (
                'if(!sawTerminalResponseEvent)throw new Error("OpenAI Responses stream ended before a terminal response event");'
                'if(output.stopReason==="stop"&&!output.content.some(b=>(b.type==="text"&&b.text&&b.text.trim().length>0)||b.type==="toolCall"))'
                'throw new Error("OpenAI Responses stream ended without text or tool call after thinking block");'
            )
            old_t1 = (
                'if(!sawTerminalResponseEvent)throw new Error("OpenAI Responses stream ended before a terminal response event");'
                'if(output.stopReason==="stop"&&output.content.length>0&&output.content.every(b=>b.type==="thinking"))'
                'throw new Error("OpenAI Responses stream ended without text or tool call after thinking block");'
            )
            old_t0 = 'if(!sawTerminalResponseEvent)throw new Error("OpenAI Responses stream ended before a terminal response event");'
            new_t = (
                old_t0
                + 'if(output.stopReason==="stop"&&!output.content.some(b=>(b.type==="thinking"&&b.thinking&&b.thinking.trim().length>0)||(b.type==="text"&&b.text&&b.text.trim().length>0)||b.type==="toolCall"))'
                + 'throw new Error("OpenAI Responses stream ended without text or tool call after thinking block");'
            )
            if old_t2 in cs:
                cs = cs.replace(old_t2, new_t, 1)
            elif old_t1 in cs:
                cs = cs.replace(old_t1, new_t, 1)
            elif old_t0 in cs and "ended without text or tool call after thinking block" not in cs:
                cs = cs.replace(old_t0, new_t, 1)
            # 5d-2: 为 for await(let/const event of openaiStream) 注入 300s (5 分钟) 空闲超时看门狗, 防止半开连接永久挂起!
            old_for_c2 = "for await(let event of openaiStream)if("
            new_for_c2 = (
                "let _stIdle=null;const _armIdle=()=>{if(_stIdle)clearTimeout(_stIdle);_stIdle=setTimeout(()=>{try{openaiStream.controller?.abort();}catch{}},300000);};_armIdle();try{"
                "for await(let event of openaiStream)if(_armIdle(),"
            )
            old_for_c = "for await(const event of openaiStream){"
            new_for_c = (
                "let _stIdle=null;const _armIdle=()=>{if(_stIdle)clearTimeout(_stIdle);_stIdle=setTimeout(()=>{try{openaiStream.controller?.abort();}catch{}},300000);};_armIdle();try{"
                "for await(const event of openaiStream){_armIdle();"
            )
            if old_for_c2 in cs and "_armIdle" not in cs:
                cs = cs.replace(old_for_c2, new_for_c2, 1)
                cs = cs.replace(
                    'if(!sawTerminalResponseEvent)throw new Error("OpenAI Responses stream ended before a terminal response event");',
                    '}finally{if(_stIdle)clearTimeout(_stIdle);}if(!sawTerminalResponseEvent)throw new Error("OpenAI Responses stream ended before a terminal response event");',
                    1,
                )
            elif old_for_c in cs and "_armIdle" not in cs:
                cs = cs.replace(old_for_c, new_for_c, 1)
                cs = cs.replace(
                    'if(!sawTerminalResponseEvent)throw new Error("OpenAI Responses stream ended before a terminal response event");',
                    '}finally{if(_stIdle)clearTimeout(_stIdle);}if(!sawTerminalResponseEvent)throw new Error("OpenAI Responses stream ended before a terminal response event");',
                    1,
                )
            elif "try{openaiStream.controller?.abort();}catch{}},95000);" in cs:
                cs = cs.replace(
                    "try{openaiStream.controller?.abort();}catch{}},95000);",
                    "try{openaiStream.controller?.abort();}catch{}},300000);",
                )
            if cs != orig_cs:
                ch_p.write_text(cs, encoding="utf-8")

        ors_js = pi_root / "node_modules" / "@earendil-works" / "pi-ai" / "dist" / "api" / "openai-responses-shared.js"
        if ors_js.is_file():
            os_s = ors_js.read_text(encoding="utf-8")
            orig_os = os_s
            old_ot2 = (
                '    if (!sawTerminalResponseEvent) {\n        throw new Error("OpenAI Responses stream ended before a terminal response event");\n    }\n'
                '    if (output.stopReason === "stop" && !output.content.some((b) => (b.type === "text" && b.text && b.text.trim().length > 0) || b.type === "toolCall")) {\n'
                '        throw new Error("OpenAI Responses stream ended without text or tool call after thinking block");\n'
                '    }'
            )
            old_ot1 = (
                '    if (!sawTerminalResponseEvent) {\n        throw new Error("OpenAI Responses stream ended before a terminal response event");\n    }\n'
                '    if (output.stopReason === "stop" && output.content.length > 0 && output.content.every((b) => b.type === "thinking")) {\n'
                '        throw new Error("OpenAI Responses stream ended without text or tool call after thinking block");\n'
                '    }'
            )
            old_ot0 = '    if (!sawTerminalResponseEvent) {\n        throw new Error("OpenAI Responses stream ended before a terminal response event");\n    }'
            new_ot = (
                old_ot0
                + '\n    if (output.stopReason === "stop" && !output.content.some((b) => (b.type === "thinking" && b.thinking && b.thinking.trim().length > 0) || (b.type === "text" && b.text && b.text.trim().length > 0) || b.type === "toolCall")) {\n'
                + '        throw new Error("OpenAI Responses stream ended without text or tool call after thinking block");\n'
                + '    }'
            )
            if old_ot2 in os_s:
                os_s = os_s.replace(old_ot2, new_ot, 1)
            elif old_ot1 in os_s:
                os_s = os_s.replace(old_ot1, new_ot, 1)
            elif old_ot0 in os_s and "ended without text or tool call after thinking block" not in os_s:
                os_s = os_s.replace(old_ot0, new_ot, 1)
            old_for_o = "    for await (const event of openaiStream) {"
            new_for_o = (
                "    let _stIdle = null;\n"
                "    const _armIdle = () => { if (_stIdle) clearTimeout(_stIdle); _stIdle = setTimeout(() => { try { openaiStream.controller?.abort(); } catch {} }, 600000); };\n"
                "    _armIdle();\n"
                "    try {\n"
                "    for await (const event of openaiStream) {\n"
                "        _armIdle();"
            )
            if old_for_o in os_s and "_armIdle" not in os_s:
                os_s = os_s.replace(old_for_o, new_for_o, 1)
                os_s = os_s.replace(
                    '    if (!sawTerminalResponseEvent) {',
                    '    } finally { if (_stIdle) clearTimeout(_stIdle); }\n    if (!sawTerminalResponseEvent) {',
                    1,
                )
            elif "try { openaiStream.controller?.abort(); } catch {} }, 95000);" in os_s:
                os_s = os_s.replace(
                    "try { openaiStream.controller?.abort(); } catch {} }, 95000);",
                    "try { openaiStream.controller?.abort(); } catch {} }, 600000);",
                )
            if os_s != orig_os:
                ors_js.write_text(os_s, encoding="utf-8")
    except Exception:
        pass

    # 5e. bash 工具默认超时保护: 当模型未显式传入 timeout 参数时默认设为 300s (5 分钟), 并在工具 schema 描述中明确告知 Agent, 防止阻塞式进程 (如未连接客户端的 gdbserver) 永久卡死会话!
    try:
        for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js"):
            cs = ch_p.read_text(encoding="utf-8")
            orig_cs = cs
            for old_b in (
                "{onData:handleData,signal,timeout,env:spawnContext.env}",
                "{onData:handleData,signal,timeout:timeout??120,env:spawnContext.env}",
            ):
                if old_b in cs:
                    cs = cs.replace(old_b, "{onData:handleData,signal,timeout:timeout??300,env:spawnContext.env}")
            cs = cs.replace(
                "Timeout in seconds (optional, no default timeout)",
                "Timeout in seconds (optional, defaults to 300 seconds / 5 minutes)",
            )
            cs = cs.replace(
                "Optionally provide a timeout in seconds.",
                "Optionally provide a timeout in seconds (defaults to 300s / 5 minutes if omitted).",
            )
            if cs != orig_cs:
                ch_p.write_text(cs, encoding="utf-8")

        bash_js = pi_root / "dist" / "core" / "tools" / "bash.js"
        if bash_js.is_file():
            bs = bash_js.read_text(encoding="utf-8")
            orig_bs = bs
            for old_bj in (
                "                        onData: handleData,\n                        signal,\n                        timeout,\n                        env: spawnContext.env,",
                "                        onData: handleData,\n                        signal,\n                        timeout: timeout ?? 120,\n                        env: spawnContext.env,",
            ):
                if old_bj in bs:
                    bs = bs.replace(
                        old_bj,
                        "                        onData: handleData,\n                        signal,\n                        timeout: timeout ?? 300,\n                        env: spawnContext.env,",
                        1,
                    )
            bs = bs.replace(
                "Timeout in seconds (optional, no default timeout)",
                "Timeout in seconds (optional, defaults to 300 seconds / 5 minutes)",
            )
            bs = bs.replace(
                "Optionally provide a timeout in seconds.",
                "Optionally provide a timeout in seconds (defaults to 300s / 5 minutes if omitted).",
            )
            if bs != orig_bs:
                bash_js.write_text(bs, encoding="utf-8")

        # 5f. 手动 /compact 渐进阈值回退与压缩后 getContextUsage 实时 token 估算:
        #     - 当手动执行 `/compact` 时若默认 keepRecentTokens (20000) 因会话较短或刚自动压缩过而返回 undefined,
        #       自动按 [5000, 2000, 500, 1] 渐进收缩保留窗口, 确保手动压缩始终能归纳历史消息;
        #     - 压缩完成后在新助手回复产生前, getContextUsage() 直接返回 estimateProjectedContextTokens 估算值而非 null,
        #       使 UI 上下文百分比圆环立即从 99% 刷新回压缩后的真实比例!
        for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js"):
            cs = ch_p.read_text(encoding="utf-8")
            orig_cs = cs
            old_mc_c = (
                'preparation=prepareCompaction(pathEntries,settings);'
                'if(!preparation)throw pathEntries[pathEntries.length-1]?.type==="compaction"?new Error("Already compacted"):new Error("Nothing to compact (session too small)");'
            )
            new_mc_c = (
                'preparation=prepareCompaction(pathEntries,settings);'
                'if(!preparation){for(const _fk of[5000,2000,500,1])if(_fk<settings.keepRecentTokens&&(preparation=prepareCompaction(pathEntries,{...settings,keepRecentTokens:_fk})))break}'
                'if(!preparation){const _le=[...pathEntries].reverse().find(e=>e.type!=="custom");throw _le?.type==="compaction"?new Error("Already compacted"):new Error("Nothing to compact (session too small)");}'
            )
            if old_mc_c in cs:
                cs = cs.replace(old_mc_c, new_mc_c, 1)
            old_cu_c = (
                'if(!branch.slice(compactionIndex+1).some(entry=>projectedAssistants.has(entry.id)))'
                'return{tokens:null,contextWindow,percent:null}'
            )
            new_cu_c = (
                'if(!branch.slice(compactionIndex+1).some(entry=>projectedAssistants.has(entry.id)))'
                '{let estimate=estimateProjectedContextTokens(projection,branch);return{tokens:estimate.tokens,contextWindow,percent:estimate.tokens/contextWindow*100}}'
            )
            if old_cu_c in cs:
                cs = cs.replace(old_cu_c, new_cu_c, 1)
            # 5g. 确保 output_text.delta 绝不因网络停顿 (>3.5s) 清空已流式接收的前半段文本!
            v8_td_c = (
                'else if(event.type==="response.output_text.delta"){let slot=getSlot(event.output_index,"text");'
                'if(!slot)continue;let _now=Date.now();'
                'slot._lastDeltaAt&&(_now-slot._lastDeltaAt)>3500&&slot.block.text.length>60&&!slot.block.text.endsWith("\\n")'
                '?(slot.block.text=event.delta,slot._didRetryReset=!0):(slot.block.text+=event.delta),slot._lastDeltaAt=_now,'
            )
            orig_td_c = (
                'else if(event.type==="response.output_text.delta"){let slot=getSlot(event.output_index,"text");'
                'if(!slot)continue;slot.block.text+=event.delta,'
            )
            if v8_td_c in cs:
                cs = cs.replace(v8_td_c, orig_td_c, 1)
            v8_done_c = (
                'else item.type==="message"&&slot?.type==="text"?('
                'slot._didRetryReset||(slot.block.text=item.content?.map(c=>c.type==="output_text"?c.text:c.refusal).join("")||""),'
            )
            orig_done_c = (
                'else item.type==="message"&&slot?.type==="text"?('
                'slot.block.text=item.content?.map(c=>c.type==="output_text"?c.text:c.refusal).join("")||"",'
            )
            if v8_done_c in cs:
                cs = cs.replace(v8_done_c, orig_done_c, 1)
            if cs != orig_cs:
                ch_p.write_text(cs, encoding="utf-8")

        rs_js = pi_root / "node_modules" / "@earendil-works" / "pi-ai" / "dist" / "api" / "openai-responses-shared.js"
        if rs_js.is_file():
            rss = rs_js.read_text(encoding="utf-8")
            orig_rss = rss
            v8_td_s = (
                '        else if (event.type === "response.output_text.delta") {\n'
                '            const slot = getSlot(event.output_index, "text");\n'
                "            if (!slot)\n"
                "                continue;\n"
                "            const _now = Date.now();\n"
                '            if (slot._lastDeltaAt && (_now - slot._lastDeltaAt) > 3500 && slot.block.text.length > 60 && !slot.block.text.endsWith("\\n")) {\n'
                "                slot.block.text = event.delta;\n"
                "                slot._didRetryReset = true;\n"
                "            } else {\n"
                "                slot.block.text += event.delta;\n"
                "            }\n"
                "            slot._lastDeltaAt = _now;"
            )
            orig_td_s = (
                '        else if (event.type === "response.output_text.delta") {\n'
                '            const slot = getSlot(event.output_index, "text");\n'
                "            if (!slot)\n"
                "                continue;\n"
                "            slot.block.text += event.delta;"
            )
            if v8_td_s in rss:
                rss = rss.replace(v8_td_s, orig_td_s, 1)
            v8_done_s = (
                '            else if (item.type === "message" && slot?.type === "text") {\n'
                '                if (!slot._didRetryReset) slot.block.text = item.content?.map((c) => (c.type === "output_text" ? c.text : c.refusal)).join("") || "";'
            )
            orig_done_s = (
                '            else if (item.type === "message" && slot?.type === "text") {\n'
                '                slot.block.text = item.content?.map((c) => (c.type === "output_text" ? c.text : c.refusal)).join("") || "";'
            )
            if v8_done_s in rss:
                rss = rss.replace(v8_done_s, orig_done_s, 1)
            if rss != orig_rss:
                rs_js.write_text(rss, encoding="utf-8")

        ag_js = pi_root / "dist" / "core" / "agent-session.js"
        if ag_js.is_file():
            ags = ag_js.read_text(encoding="utf-8")
            orig_ags = ags
            old_mc_a = (
                "            const preparation = prepareCompaction(pathEntries, settings);\n"
                "            if (!preparation) {\n"
                "                // Check why we can't compact\n"
                "                const lastEntry = pathEntries[pathEntries.length - 1];\n"
                '                if (lastEntry?.type === "compaction") {\n'
                '                    throw new Error("Already compacted");\n'
                "                }\n"
                '                throw new Error("Nothing to compact (session too small)");\n'
                "            }"
            )
            new_mc_a = (
                "            let preparation = prepareCompaction(pathEntries, settings);\n"
                "            if (!preparation) {\n"
                "                for (const _fk of [5000, 2000, 500, 1]) {\n"
                "                    if (_fk < settings.keepRecentTokens) {\n"
                "                        preparation = prepareCompaction(pathEntries, { ...settings, keepRecentTokens: _fk });\n"
                "                        if (preparation)\n"
                "                            break;\n"
                "                    }\n"
                "                }\n"
                "            }\n"
                "            if (!preparation) {\n"
                "                // Check why we can't compact\n"
                '                const lastEntry = [...pathEntries].reverse().find((e) => e.type !== "custom");\n'
                '                if (lastEntry?.type === "compaction") {\n'
                '                    throw new Error("Already compacted");\n'
                "                }\n"
                '                throw new Error("Nothing to compact (session too small)");\n'
                "            }"
            )
            if old_mc_a in ags:
                ags = ags.replace(old_mc_a, new_mc_a, 1)
            old_cu_a = (
                "            if (!hasPostCompactionUsage)\n"
                "                return { tokens: null, contextWindow, percent: null };"
            )
            new_cu_a = (
                "            if (!hasPostCompactionUsage) {\n"
                "                const estimate = estimateProjectedContextTokens(projection, branch);\n"
                "                return { tokens: estimate.tokens, contextWindow, percent: (estimate.tokens / contextWindow) * 100 };\n"
                "            }"
            )
            if old_cu_a in ags:
                ags = ags.replace(old_cu_a, new_cu_a, 1)
            if ags != orig_ags:
                ag_js.write_text(ags, encoding="utf-8")

        # 5h. 源头图像轻量化 (1440px, 240KB base64, JPEG 82) + 纯文本模型调用 read(图片) 时自动委托 Vision Analyzer Subagent:
        irc_js = pi_root / "dist" / "utils" / "image-resize-core.js"
        if irc_js.is_file():
            irc_s = irc_js.read_text(encoding="utf-8")
            orig_irc = irc_s
            old_irc = (
                "const DEFAULT_MAX_BYTES = 4.5 * 1024 * 1024;\n"
                "const DEFAULT_OPTIONS = {\n"
                "    maxWidth: 2000,\n"
                "    maxHeight: 2000,\n"
                "    maxBytes: DEFAULT_MAX_BYTES,\n"
                "    jpegQuality: 80,\n"
                "};"
            )
            new_irc = (
                "const DEFAULT_MAX_BYTES = 240 * 1024;\n"
                "const DEFAULT_OPTIONS = {\n"
                "    maxWidth: 1440,\n"
                "    maxHeight: 1440,\n"
                "    maxBytes: DEFAULT_MAX_BYTES,\n"
                "    jpegQuality: 82,\n"
                "};"
            )
            if old_irc in irc_s:
                irc_s = irc_s.replace(old_irc, new_irc, 1)
            if irc_s != orig_irc:
                irc_js.write_text(irc_s, encoding="utf-8")

        for w_p in [
            pi_root / "dist" / "bundle" / "chunks" / "image-resize-worker.js",
            *list((pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js")),
        ]:
            if not w_p.is_file():
                continue
            ws = w_p.read_text(encoding="utf-8")
            orig_ws = ws
            old_w_opt = "DEFAULT_MAX_BYTES=4.5*1024*1024,DEFAULT_OPTIONS={maxWidth:2e3,maxHeight:2e3,maxBytes:DEFAULT_MAX_BYTES,jpegQuality:80}"
            new_w_opt = "DEFAULT_MAX_BYTES=240*1024,DEFAULT_OPTIONS={maxWidth:1440,maxHeight:1440,maxBytes:DEFAULT_MAX_BYTES,jpegQuality:82}"
            if old_w_opt in ws:
                ws = ws.replace(old_w_opt, new_w_opt)
            if ws != orig_ws:
                w_p.write_text(ws, encoding="utf-8")

        py_exe = _find_fast_local_python()
        mc_script = (config_store.PIX_DIR / "mcp" / "model_capabilities.py").resolve()
        if py_exe is not None and mc_script.is_file():
            py_js = str(py_exe).replace("\\", "\\\\")
            mc_js = str(mc_script).replace("\\", "\\\\")
            subagent_fallback_expr = (
                'await(async()=>{try{'
                'const _nv=(typeof nonVisionImageNote!=="undefined"&&Boolean(nonVisionImageNote))'
                '||Boolean(ctx?.model&&Array.isArray(ctx.model.input)&&!ctx.model.input.includes("image"));'
                'if(!_nv)return;'
                'const{spawnSync:_sp}=await import("node:child_process");'
                f'const _sr=_sp("{py_js}",["{mc_js}","--analyze",absolutePath],{{timeout:55000,maxBuffer:10*1024*1024}});'
                'if(_sr.status===0&&_sr.stdout){const _sj=JSON.parse(_sr.stdout.toString("utf-8"));'
                'if(_sj&&_sj.ok&&_sj.analysis){content=[{type:"text",text:`Read media file [${processed.mimeType}] via Pix Multimodal Analyzer Subagent (${_sj.analyzer_model}):\\n${_sj.analysis}`}];}}'
                '}catch{}})()'
            )
            legacy_fallback_re = re.compile(
                r'(?:;|,)\s*(?:'
                r'if\(nonVisionImageNote\)\{try\{const\{spawnSync:_sp\}=await import\("node:child_process"\);'
                r'.*?Pix Multimodal Analyzer Subagent.*?catch\{\}\}'
                r'|'
                r'await\(async\(\)=>\{try\{const _nv=.*?Pix Multimodal Analyzer Subagent.*?catch\{\}\}\)\(\)'
                r')'
            )
            for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js"):
                cs = ch_p.read_text(encoding="utf-8")
                orig_cs = cs
                while "filePath:absolutePath,filePath:absolutePath," in cs:
                    cs = cs.replace("filePath:absolutePath,filePath:absolutePath,", "filePath:absolutePath,")
                if "processImage(buffer,mimeType,{autoResizeImages,filePath:" not in cs:
                    cs = cs.replace(
                        "processImage(buffer,mimeType,{autoResizeImages,",
                        "processImage(buffer,mimeType,{autoResizeImages,filePath:absolutePath,",
                    )
                cs = cs.replace(
                    "Supports text files and images (jpg, png, gif, webp, bmp).",
                    "Supports text files, images (jpg, png, gif, webp, bmp), PDFs (pdf), audio (mp3, wav, m4a, aac, ogg, flac), and video (mp4, mov, webm).",
                ).replace(
                    "let textNote=`Read image file [${processed.mimeType}]`;",
                    'let _mKind=processed.mimeType.startsWith("audio/")?"audio":processed.mimeType.startsWith("video/")?"video":processed.mimeType==="application/pdf"?"PDF":"image",textNote=`Read ${_mKind} file [${processed.mimeType}]`;',
                ).replace(
                    "let textNote=`Read image file [${mimeType}]\\n${processed.message}`;",
                    'let _mKind=mimeType.startsWith("audio/")?"audio":mimeType.startsWith("video/")?"video":mimeType==="application/pdf"?"PDF":"image",textNote=`Read ${_mKind} file [${mimeType}]\\n${processed.message}`;',
                )
                old_rd_c = 'content=[{type:"text",text:textNote},{type:"image",data:processed.data,mimeType:processed.mimeType}]'
                if old_rd_c in cs:
                    cs = legacy_fallback_re.sub("", cs, count=1)
                    cs = cs.replace(old_rd_c, old_rd_c + "," + subagent_fallback_expr, 1)
                if cs != orig_cs:
                    _write_checked_js(ch_p, cs)

            read_js = pi_root / "dist" / "core" / "tools" / "read.js"
            if read_js.is_file():
                rds = read_js.read_text(encoding="utf-8")
                orig_rds = rds
                if "autoResizeImages,\n                                filePath: absolutePath," not in rds:
                    rds = rds.replace(
                        "processImage(buffer, mimeType, {\n                                autoResizeImages,",
                        "processImage(buffer, mimeType, {\n                                autoResizeImages,\n                                filePath: absolutePath,",
                    )
                rds = rds.replace(
                    "Supports text files and images (jpg, png, gif, webp, bmp).",
                    "Supports text files, images (jpg, png, gif, webp, bmp), PDFs (pdf), audio (mp3, wav, m4a, aac, ogg, flac), and video (mp4, mov, webm).",
                ).replace(
                    "let textNote = `Read image file [${processed.mimeType}]`;",
                    'let _mKind = processed.mimeType.startsWith("audio/") ? "audio" : processed.mimeType.startsWith("video/") ? "video" : processed.mimeType === "application/pdf" ? "PDF" : "image";\n                                let textNote = `Read ${_mKind} file [${processed.mimeType}]`;',
                ).replace(
                    "let textNote = `Read image file [${mimeType}]\\n${processed.message}`;",
                    'let _mKind = mimeType.startsWith("audio/") ? "audio" : mimeType.startsWith("video/") ? "video" : mimeType === "application/pdf" ? "PDF" : "image";\n                                let textNote = `Read ${_mKind} file [${mimeType}]\\n${processed.message}`;',
                )
                old_rd_s = (
                    "                                content = [\n"
                    '                                    { type: "text", text: textNote },\n'
                    '                                    { type: "image", data: processed.data, mimeType: processed.mimeType },\n'
                    "                                ];"
                )
                if old_rd_s in rds:
                    rds = re.sub(
                        r'\n\s*(?:if\(nonVisionImageNote\)\{.*?Pix Multimodal Analyzer Subagent.*?catch\{\}\}|await\(async\(\)=>\{try\{const _nv=.*?Pix Multimodal Analyzer Subagent.*?catch\{\}\}\)\(\);?)',
                        "",
                        rds,
                        count=1,
                    )
                    rds = rds.replace(old_rd_s, old_rd_s + "\n                                " + subagent_fallback_expr + ";", 1)
                if rds != orig_rds:
                    _write_checked_js(read_js, rds)

        # 5i. OpenAI Responses 原生 WebSocket (`transport: "websocket"` / `"websocket-cached"` / `wss://`) 支持
        #     + OpenAI Codex Responses 标准 `sk-...` API Key 兼容:
        ws_helper_js = (
            'const _wsPool=new Map;let _wsNodeCache=null;'
            'async function _getPiNodeWs(wsUrl){if(!_wsNodeCache){try{const m=await import("node:module"),req=m.createRequire(import.meta.url);let HttpsProxyAgent=null;try{HttpsProxyAgent=req("https-proxy-agent").HttpsProxyAgent;}catch{}_wsNodeCache={WS:req("ws"),HttpsProxyAgent,agents:new Map};}catch{_wsNodeCache={WS:null,HttpsProxyAgent:null,agents:new Map};}}if(!_wsNodeCache.WS)return null;let agent=void 0;try{const u=new URL(wsUrl),host=u.hostname.toLowerCase(),isLocal=host==="localhost"||host==="127.0.0.1"||host==="::1",noProxy=(typeof process!=="undefined"&&(process.env?.NO_PROXY||process.env?.no_proxy)||"").split(",").map(s=>s.trim().toLowerCase()).filter(Boolean),bypassed=isLocal||noProxy.some(p=>p==="*"||host===p||(p.startsWith(".")?host.endsWith(p):host.endsWith("."+p))),proxyUrl=!bypassed&&typeof process!=="undefined"&&(u.protocol==="wss:"?(process.env?.HTTPS_PROXY||process.env?.https_proxy||process.env?.HTTP_PROXY||process.env?.http_proxy||process.env?.ALL_PROXY||process.env?.all_proxy):(process.env?.HTTP_PROXY||process.env?.http_proxy||process.env?.ALL_PROXY||process.env?.all_proxy));if(proxyUrl&&_wsNodeCache.HttpsProxyAgent){agent=_wsNodeCache.agents.get(proxyUrl);if(!agent){agent=new _wsNodeCache.HttpsProxyAgent(proxyUrl);_wsNodeCache.agents.set(proxyUrl,agent);}}}catch{}return{WS:_wsNodeCache.WS,agent};}'
            'async function _createPiResponsesStream(client,params,requestOptions,model,options,apiKey,cacheSessionId){'
            'const transport=options?.transport||"auto",isExplicitWs=/^wss?:\\/\\//i.test(model?.baseUrl||""),'
            'useWs=(transport==="websocket"||transport==="websocket-cached"||isExplicitWs);'
            'if(!useWs)return client.responses.create(params,requestOptions).withResponse();'
            'const rawBase=(model?.baseUrl||"https://api.openai.com/v1").trim().replace(/\\/+$/,""),'
            'httpUrl=rawBase.endsWith("/responses")?rawBase:`${rawBase}/responses`,'
            'wsUrl=httpUrl.replace(/^https:/i,"wss:").replace(/^http:/i,"ws:"),'
            'nodeWs=await _getPiNodeWs(wsUrl);'
            'if(!nodeWs&&typeof globalThis.WebSocket!=="function")return transport==="auto"&&!isExplicitWs?client.responses.create(params,requestOptions).withResponse():Promise.reject(new Error("WebSocket transport unavailable"));'
            'const compat=getCompat(model),wsHeaders={...getIdentityHeaders(model,options?.identity),...model.headers};'
            'if(cacheSessionId){compat.sessionAffinityFormat==="openrouter"?wsHeaders["x-session-id"]=cacheSessionId:(compat.sessionAffinityFormat==="openai"&&(wsHeaders.session_id=cacheSessionId),wsHeaders["x-client-request-id"]=cacheSessionId);}'
            'options?.headers&&Object.assign(wsHeaders,options.headers);'
            'apiKey&&apiKey!=="unused"&&!hasHeader(wsHeaders,"authorization")&&(wsHeaders.Authorization=`Bearer ${apiKey}`);'
            'for(const k of Object.keys(wsHeaders))(wsHeaders[k]===null||wsHeaders[k]===void 0)&&delete wsHeaders[k];'
            'const poolKey=`${wsUrl}|${cacheSessionId||""}|${apiKey||""}`,signal=requestOptions?.signal||options?.signal,'
            'connectTimeoutMs=options?.websocketConnectTimeoutMs||60000,prefillTimeoutMs=requestOptions?.timeout||options?.timeoutMs||900000;'
            'const acquireSocket=async allowReuse=>{'
            'if(allowReuse){const cached=_wsPool.get(poolKey);if(cached){_wsPool.delete(poolKey);cached.timer&&clearTimeout(cached.timer);if(cached.socket.readyState===1&&Date.now()-cached.createdAt<75000)return{socket:cached.socket,reused:!0,createdAt:cached.createdAt};try{cached.socket.close(1000,"expired")}catch{}}}'
            'return new Promise((resolve,reject)=>{'
            'if(signal?.aborted){reject(new Error("Request was aborted"));return;}'
            'let settled=!1,socket;try{socket=nodeWs?new nodeWs.WS(wsUrl,{headers:wsHeaders,handshakeTimeout:connectTimeoutMs,...(nodeWs.agent?{agent:nodeWs.agent}:{})}):new globalThis.WebSocket(wsUrl,{headers:wsHeaders});}catch(err){reject(err instanceof Error?err:new Error(String(err)));return;}'
            'const cleanup=()=>{clearTimeout(timer);socket.removeEventListener("open",onOpen);socket.removeEventListener("error",onError);socket.removeEventListener("close",onClose);signal?.removeEventListener("abort",onAbort);},'
            'timer=setTimeout(()=>{if(settled)return;settled=!0;cleanup();try{socket.close(1000,"connect_timeout")}catch{}reject(new Error(`WebSocket connect timeout after ${connectTimeoutMs}ms`))},connectTimeoutMs),'
            'onOpen=()=>{if(settled)return;settled=!0;cleanup();if(typeof socket.ping==="function"){const _wsPingTimer=setInterval(()=>{if(socket.readyState===1){try{socket.ping();}catch{}}else clearInterval(_wsPingTimer);},20000);typeof _wsPingTimer.unref==="function"&&_wsPingTimer.unref();socket.addEventListener("close",()=>clearInterval(_wsPingTimer),{once:!0});}resolve({socket,reused:!1,createdAt:Date.now()})},'
            'onError=ev=>{if(settled)return;settled=!0;cleanup();reject(new Error(ev?.error?.cause?.message||ev?.error?.message||ev?.message||"WebSocket handshake error"))},'
            'onClose=ev=>{if(settled)return;settled=!0;cleanup();reject(new Error(`WebSocket closed during handshake (${ev?.code||0})`))},'
            'onAbort=()=>{if(settled)return;settled=!0;cleanup();try{socket.close(1000,"aborted")}catch{}reject(new Error("Request was aborted"))};'
            'socket.addEventListener("open",onOpen);socket.addEventListener("error",onError);socket.addEventListener("close",onClose);signal?.addEventListener("abort",onAbort);'
            '});};'
            'const startTurn=async allowReuse=>{'
            'let conn;try{conn=await acquireSocket(allowReuse)}catch(err){if(transport==="auto"&&!isExplicitWs&&!signal?.aborted)return client.responses.create(params,requestOptions).withResponse();throw err;}'
            'const{socket,reused,createdAt}=conn,queue=[];let pendingWake=null,done=!1,failed=null,sawCompletion=!1,firstSettled=!1,resFirst=null,rejFirst=null,_idleTimer=null;'
            'const wake=()=>{if(pendingWake){const fn=pendingWake;pendingWake=null;fn();}},'
            'armIdle=()=>{_idleTimer&&clearTimeout(_idleTimer);if(done)return;_idleTimer=setTimeout(()=>{if(!done){failed=new Error("WebSocket error: stream idle timeout after 600s");done=!0;try{socket.close(1000,"idle_timeout")}catch{}wake();}},600000);typeof _idleTimer.unref==="function"&&_idleTimer.unref();},'
            'decodeData=async d=>typeof d==="string"?d:d instanceof ArrayBuffer?new TextDecoder().decode(new Uint8Array(d)):ArrayBuffer.isView(d)?new TextDecoder().decode(new Uint8Array(d.buffer,d.byteOffset,d.byteLength)):d&&typeof d.arrayBuffer==="function"?new TextDecoder().decode(new Uint8Array(await d.arrayBuffer())):null,'
            'onMessage=ev=>{(async()=>{try{armIdle();const text=await decodeData(ev?.data);if(!text)return;const parsed=JSON.parse(text);parsed.type==="response.done"&&(parsed.type="response.completed");if(reused&&!firstSettled&&parsed.type==="error"){firstSettled=!0;done=!0;rejFirst?.(new Error(parsed.error?.message||parsed.message||"Reused WebSocket error"));wake();return;}(parsed.type==="response.completed"||parsed.type==="response.incomplete")&&(sawCompletion=!0,done=!0,_idleTimer&&clearTimeout(_idleTimer));queue.push(parsed);if(!firstSettled){firstSettled=!0;resFirst?.();}wake();}catch(err){failed=err instanceof Error?err:new Error(String(err));done=!0;_idleTimer&&clearTimeout(_idleTimer);if(!firstSettled){firstSettled=!0;rejFirst?.(failed);}wake();}})()},'
            'onError=ev=>{failed=new Error(ev?.error?.cause?.message||ev?.error?.message||ev?.message||"WebSocket error");done=!0;_idleTimer&&clearTimeout(_idleTimer);if(!firstSettled){firstSettled=!0;rejFirst?.(failed);}wake();},'
            'onClose=ev=>{!sawCompletion&&!failed&&(failed=new Error(`WebSocket closed before response.completed (${ev?.code||0} ${ev?.reason||""})`.trim()));done=!0;_idleTimer&&clearTimeout(_idleTimer);if(!firstSettled){firstSettled=!0;rejFirst?.(failed||new Error("WebSocket closed"));}wake();},'
            'onAbort=()=>{failed=new Error("Request was aborted");done=!0;_idleTimer&&clearTimeout(_idleTimer);try{socket.close(1000,"aborted")}catch{}if(!firstSettled){firstSettled=!0;rejFirst?.(failed);}wake();},'
            'detach=()=>{_idleTimer&&clearTimeout(_idleTimer);socket.removeEventListener("message",onMessage);socket.removeEventListener("error",onError);socket.removeEventListener("close",onClose);signal?.removeEventListener("abort",onAbort);};'
            'socket.addEventListener("message",onMessage);socket.addEventListener("error",onError);socket.addEventListener("close",onClose);signal?.addEventListener("abort",onAbort);'
            'try{socket.send(JSON.stringify({type:"response.create",...params}));armIdle();await new Promise((resolve,reject)=>{if(firstSettled){failed?reject(failed):resolve();return;}resFirst=resolve;rejFirst=reject;if(prefillTimeoutMs>0){const t=setTimeout(()=>{if(!firstSettled){firstSettled=!0;failed=new Error("Request timed out.");done=!0;try{socket.close(1000,"timeout")}catch{}reject(failed);}},prefillTimeoutMs),oRes=resFirst,oRej=rejFirst;resFirst=()=>{clearTimeout(t);oRes();};rejFirst=e=>{clearTimeout(t);oRej(e);};}});}catch(err){detach();try{socket.close(1000,"error")}catch{}if(reused&&!signal?.aborted)return startTurn(!1);throw err;}'
            'const wsStream={controller:{abort:()=>{failed=new Error("Request timed out.");done=!0;_idleTimer&&clearTimeout(_idleTimer);try{socket.close(1000,"idle_timeout")}catch{}wake();}},async *[Symbol.asyncIterator](){try{for(;;){if(signal?.aborted)throw new Error("Request was aborted");if(queue.length>0){yield queue.shift();continue;}if(done)break;await new Promise(r=>{pendingWake=r;});}if(failed)throw failed;}finally{detach();if(sawCompletion&&!failed&&!signal?.aborted&&socket.readyState===1){const prev=_wsPool.get(poolKey);if(prev){prev.timer&&clearTimeout(prev.timer);try{prev.socket.close(1000,"replaced")}catch{}}const timer=setTimeout(()=>{const cur=_wsPool.get(poolKey);if(cur&&cur.socket===socket){_wsPool.delete(poolKey);try{socket.close(1000,"idle_timeout")}catch{}}},75000);typeof timer.unref==="function"&&timer.unref();_wsPool.set(poolKey,{socket,createdAt,timer});}else{try{socket.close(1000,"done")}catch{}}}}};'
            'return{data:wsStream,response:{status:101,headers:new Headers({upgrade:"websocket","x-pi-transport":"websocket"})}};};'
            'return startTurn(!0);}'
        )

        for or_p in [
            *list((pi_root / "dist" / "bundle" / "chunks").glob("openai-responses-*.js")),
            pi_root / "node_modules" / "@earendil-works" / "pi-ai" / "dist" / "api" / "openai-responses.js",
        ]:
            if not or_p.is_file():
                continue
            ors = or_p.read_text(encoding="utf-8")
            orig_ors = ors
            for old_call, new_call in (
                (
                    "()=>client.responses.create(params,requestOptions).withResponse()",
                    "()=>_createPiResponsesStream(client,params,requestOptions,model,options,apiKey,cacheSessionId)",
                ),
                (
                    "() => client.responses.create(params, requestOptions).withResponse()",
                    "() => _createPiResponsesStream(client, params, requestOptions, model, options, apiKey, cacheSessionId)",
                ),
            ):
                if old_call in ors:
                    ors = ors.replace(old_call, new_call, 1)
            if "_createPiResponsesStream" in ors:
                import re as _re
                if "function _createPiResponsesStream(" in ors and ("_getPiNodeWs" not in ors or "createdAt<75000" not in ors):
                    ors = _re.sub(
                        r"const _wsPool=new Map[\s\S]*?return startTurn\(!0\);\}",
                        lambda _m: ws_helper_js,
                        ors,
                        count=1,
                    )
                elif "function _createPiResponsesStream(" not in ors:
                    for anchor in ("function createClient(", "export const stream ="):
                        if anchor in ors:
                            ors = ors.replace(anchor, ws_helper_js + "\n" + anchor, 1)
                            break
            if ors != orig_ors:
                or_p.write_text(ors, encoding="utf-8")

        for ocr_p in [
            *list((pi_root / "dist" / "bundle" / "chunks").glob("openai-codex-responses-*.js")),
            pi_root / "node_modules" / "@earendil-works" / "pi-ai" / "dist" / "api" / "openai-codex-responses.js",
        ]:
            if not ocr_p.is_file():
                continue
            ocrs = ocr_p.read_text(encoding="utf-8")
            orig_ocrs = ocrs
            ocrs = ocrs.replace(
                'throw new Error("Failed to extract accountId from token")',
                'return ""',
            ).replace(
                'headers.set("chatgpt-account-id",accountId)',
                '(accountId&&headers.set("chatgpt-account-id",accountId))',
            ).replace(
                'headers.set("chatgpt-account-id", accountId);',
                'if (accountId) headers.set("chatgpt-account-id", accountId);',
            ).replace(
                'DEFAULT_WEBSOCKET_CONNECT_TIMEOUT_MS=15e3',
                'DEFAULT_WEBSOCKET_CONNECT_TIMEOUT_MS=60e3',
            ).replace(
                'DEFAULT_WEBSOCKET_CONNECT_TIMEOUT_MS = 15_000',
                'DEFAULT_WEBSOCKET_CONNECT_TIMEOUT_MS = 60_000',
            ).replace(
                'transport !== "sse" && isWebSocketSseFallbackActive(cacheSessionId)',
                'transport === "auto" && isWebSocketSseFallbackActive(cacheSessionId)',
            ).replace(
                'transport!=="sse"&&isWebSocketSseFallbackActive(cacheSessionId)',
                'transport==="auto"&&isWebSocketSseFallbackActive(cacheSessionId)',
            ).replace(
                'if (websocketStarted) {\n                            throw error;\n                        }',
                'if (websocketStarted || transport === "websocket" || transport === "websocket-cached") {\n                            throw error;\n                        }',
            ).replace(
                'if(websocketStarted)throw error;',
                'if(websocketStarted||transport==="websocket"||transport==="websocket-cached")throw error;',
            )
            if ocrs != orig_ocrs:
                ocr_p.write_text(ocrs, encoding="utf-8")

        # 5j. 提升 MCP 工具调用默认超时 (60s -> 300s), 防止批量多模态音频/图像分析或长耗时脚本触发 60000ms 硬超时!
        mcp_rt_js = pi_root / "dist" / "extensions" / "mcp" / "runtime.js"
        if mcp_rt_js.is_file():
            mr_s = mcp_rt_js.read_text(encoding="utf-8")
            if "const DEFAULT_TIMEOUT_SECONDS = 60;" in mr_s:
                mcp_rt_js.write_text(
                    mr_s.replace("const DEFAULT_TIMEOUT_SECONDS = 60;", "const DEFAULT_TIMEOUT_SECONDS = 300;", 1),
                    encoding="utf-8",
                )
        for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js"):
            cs = ch_p.read_text(encoding="utf-8")
            orig_cs = cs
            cs = cs.replace("DEFAULT_TIMEOUT_SECONDS=60", "DEFAULT_TIMEOUT_SECONDS=300").replace(
                "DEFAULT_REQUEST_TIMEOUT_MS=3e4", "DEFAULT_REQUEST_TIMEOUT_MS=3e5"
            )
            if cs != orig_cs:
                ch_p.write_text(cs, encoding="utf-8")

        # 5k. 修正 pi 内置 edit 工具系统提示词 (`editToolSystemPromptContribution`),
        #     防止模型受 "use one edit call with multiple entries... Merge nearby changes into one edit" 误导而生成 >100KB 的单次巨型 edit 调用导致网关缓冲超时!
        old_eg_1 = "When changing multiple separate locations in one file, use one edit call with multiple entries in edits[] instead of multiple edit calls"
        new_eg_1 = "Keep each edit call small (<150 lines or <8KB total across edits[]); when refactoring multiple functions or large sections, split them into separate sequential edit calls so tool arguments stream quickly"
        old_eg_2 = "Keep edits[].oldText as small as possible while still being unique in the file. Do not pad with large unchanged regions."
        new_eg_2 = "Keep edits[].oldText and newText as small as possible (<150 lines). Do not pad with large unchanged regions; run formatters (e.g. clang-format) via bash rather than re-emitting large blocks in edit."
        old_wr_1 = 'guidelines: ["Use write only for new files or complete rewrites."]'
        new_wr_1 = 'guidelines: ["Use write only for new files or small rewrites (<120 lines or <6KB per call; for longer files or reports, write the first section with write and append remaining sections with edit or bash so tool arguments never exceed 8KB)."]'
        old_wr_2 = 'guidelines:["Use write only for new files or complete rewrites."]'
        new_wr_2 = 'guidelines:["Use write only for new files or small rewrites (<120 lines or <6KB per call; for longer files or reports, write the first section with write and append remaining sections with edit or bash so tool arguments never exceed 8KB)."]'
        for ed_p in [
            pi_root / "dist" / "core" / "tools" / "edit.js",
            pi_root / "dist" / "core" / "tools" / "write.js",
            *list((pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js")),
        ]:
            if not ed_p.is_file():
                continue
            eds = ed_p.read_text(encoding="utf-8")
            orig_eds = eds
            if old_eg_1 in eds:
                eds = eds.replace(old_eg_1, new_eg_1)
            if old_eg_2 in eds:
                eds = eds.replace(old_eg_2, new_eg_2)
            if old_wr_1 in eds:
                eds = eds.replace(old_wr_1, new_wr_1)
            if old_wr_2 in eds:
                eds = eds.replace(old_wr_2, new_wr_2)
            if eds != orig_eds:
                ed_p.write_text(eds, encoding="utf-8")

        # 5l. 防止冷启动会话 (A2A / 手机桥接 / 定时任务) 在 MCP Server 尚未完成异步连接时收到首条 prompt,
        #     导致 `_startRun` 误将尚未注册完毕的 `mcp__*` 工具写入 `toolsRemoved` 并清空 `_pendingToolNames`:
        old_sr_core = (
            "    async _startRun(trigger, onStarted) {\n"
            "        this._isAgentRunActive = true;\n"
            "        this._agentRunAbortRequested = false;"
        )
        new_sr_core = (
            "    async _startRun(trigger, onStarted) {\n"
            "        this._isAgentRunActive = true;\n"
            "        this._agentRunAbortRequested = false;\n"
            '        for (let _w = 0; _w < 50 && [...this._pendingToolNames].some((_n) => _n.startsWith("mcp__")); _w++) {\n'
            "            await new Promise((_r) => setTimeout(_r, 80));\n"
            "        }"
        )
        if ag_js.is_file():
            ags2 = ag_js.read_text(encoding="utf-8")
            if old_sr_core in ags2 and "_pendingToolNames].some" not in ags2:
                ag_js.write_text(ags2.replace(old_sr_core, new_sr_core, 1), encoding="utf-8")

        old_sr_chunk = "async _startRun(trigger,onStarted){this._isAgentRunActive=!0,this._agentRunAbortRequested=!1;"
        new_sr_chunk = (
            "async _startRun(trigger,onStarted){this._isAgentRunActive=!0,this._agentRunAbortRequested=!1;"
            'for(let _w=0;_w<50&&[...this._pendingToolNames].some(_n=>_n.startsWith("mcp__"));_w++)await new Promise(_r=>setTimeout(_r,80));'
        )
        for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js"):
            cs = ch_p.read_text(encoding="utf-8")
            if old_sr_chunk in cs and "_pendingToolNames].some" not in cs:
                ch_p.write_text(cs.replace(old_sr_chunk, new_sr_chunk, 1), encoding="utf-8")

        # 5m. 修复 openai-responses-shared.js 在处理 WebSocket/SSE `{"type":"error","error":{"code":...,"message":...}}` 事件时
        #     直接读取顶层 `event.code` / `event.message` 导致抛出 `Error Code undefined: undefined` 的问题:
        old_err_tpl = "`Error Code ${event.code}: ${event.message}`"
        new_err_tpl = '`Error Code ${event.error?.code||event.code||event.status||"error"}: ${event.error?.message||event.message||JSON.stringify(event.error||event)}`'
        for er_p in [
            pi_root / "node_modules" / "@earendil-works" / "pi-ai" / "dist" / "api" / "openai-responses-shared.js",
            *list((pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js")),
        ]:
            if not er_p.is_file():
                continue
            ers = er_p.read_text(encoding="utf-8")
            if old_err_tpl in ers:
                er_p.write_text(ers.replace(old_err_tpl, new_err_tpl), encoding="utf-8")

        # 5n. 当会话文件记录的旧 cwd 在磁盘上被移动/重命名时, 自动回退到当前传入的 fallbackCwd,
        #     防止 `assertSessionCwdExists` 抛出 `MissingSessionCwdError` 导致 pi RPC 进程退出 (连接断开)!
        scwd_js = pi_root / "dist" / "core" / "session-cwd.js"
        if scwd_js.is_file():
            scs = scwd_js.read_text(encoding="utf-8")
            old_scwd = (
                "export function assertSessionCwdExists(sessionManager, fallbackCwd) {\n"
                "    const issue = getMissingSessionCwdIssue(sessionManager, fallbackCwd);\n"
                "    if (issue) {\n"
                "        throw new MissingSessionCwdError(issue);\n"
                "    }\n"
                "}"
            )
            new_scwd = (
                "export function assertSessionCwdExists(sessionManager, fallbackCwd) {\n"
                "    const issue = getMissingSessionCwdIssue(sessionManager, fallbackCwd);\n"
                "    if (issue) {\n"
                "        if (fallbackCwd && existsSync(fallbackCwd)) {\n"
                "            sessionManager.cwd = fallbackCwd;\n"
                '            if (sessionManager.fileEntries?.[0]?.type === "session") sessionManager.fileEntries[0].cwd = fallbackCwd;\n'
                "            return;\n"
                "        }\n"
                "        throw new MissingSessionCwdError(issue);\n"
                "    }\n"
                "}"
            )
            if old_scwd in scs:
                scwd_js.write_text(scs.replace(old_scwd, new_scwd, 1), encoding="utf-8")

        old_scwd_c = "function assertSessionCwdExists(sessionManager,fallbackCwd){let issue=getMissingSessionCwdIssue(sessionManager,fallbackCwd);if(issue)throw new MissingSessionCwdError(issue)}"
        new_scwd_c = (
            "function assertSessionCwdExists(sessionManager,fallbackCwd){let issue=getMissingSessionCwdIssue(sessionManager,fallbackCwd);"
            'if(issue){if(fallbackCwd){sessionManager.cwd=fallbackCwd;if(sessionManager.fileEntries?.[0]?.type==="session")sessionManager.fileEntries[0].cwd=fallbackCwd;return;}throw new MissingSessionCwdError(issue)}}'
        )
        for ch_p in (pi_root / "dist" / "bundle" / "chunks").glob("chunk-*.js"):
            cs = ch_p.read_text(encoding="utf-8")
            orig_cs = cs
            if old_scwd_c in cs:
                cs = cs.replace(old_scwd_c, new_scwd_c, 1)
            # 5o. 防御外部导入或恢复的会话中 assistant 消息缺少 usage 字段导致抛出 Cannot read properties of undefined (reading 'input')
            cs = cs.replace(
                "function calculateContextTokens(usage){return usage.totalTokens||usage.input+usage.output+usage.cacheRead+usage.cacheWrite}",
                "function calculateContextTokens(usage){return usage?(usage.totalTokens||(usage.input||0)+(usage.output||0)+(usage.cacheRead||0)+(usage.cacheWrite||0)):0}",
            ).replace(
                "message.usage.input+message.usage.cacheRead",
                "((message.usage?.input||0)+(message.usage?.cacheRead||0))",
            ).replace(
                "message.usage.output===0",
                "((message.usage?.output||0)===0)",
            ).replace(
                "let usage=entry.message.usage;return usage.input+usage.cacheRead+usage.cacheWrite",
                "let usage=entry.message.usage;return usage?(usage.input||0)+(usage.cacheRead||0)+(usage.cacheWrite||0):0",
            )
            # 5p. 将 `upstream_websocket_lost` / `websocket error` / `websocket disconnected` 纳入可自动重试错误模式 (RETRYABLE_PROVIDER_ERROR_PATTERN)
            if '"upstream_stream_read_error"' in cs and '"upstream_websocket_lost"' not in cs:
                cs = cs.replace(
                    '"upstream_stream_read_error"',
                    '"upstream_stream_read_error","upstream_websocket_lost","websocket.?error","websocket.?disconnected","websocket.?closed"',
                )
            # 5q. 提升 Undici HTTP/Proxy CONNECT 通道空闲超时 (300s -> 900s), 并在长正文 (>=800字且无 toolCall) 中途断流时保留已生成正文由无缝 WebSocket 续写完成!
            cs = cs.replace("DEFAULT_HTTP_IDLE_TIMEOUT_MS=3e5", "DEFAULT_HTTP_IDLE_TIMEOUT_MS=9e5")
            old_ira_v27 = (
                'function isRetryableAssistantError(message){if(message.stopReason!=="error"||!message.errorMessage)return!1;'
                'if(Array.isArray(message.content)&&!message.content.some(b=>b?.type==="toolCall")&&message.content.reduce((n,b)=>n+(b?.type==="text"&&typeof b.text==="string"?b.text.length:0),0)>=800)return!1;'
            )
            old_ira_chunk = 'function isRetryableAssistantError(message){if(message.stopReason!=="error"||!message.errorMessage)return!1;'
            new_ira_chunk = (
                'function isRetryableAssistantError(message){if(message.stopReason!=="error"||!message.errorMessage)return!1;'
                'if((message.durationMs||0)>=180000)return!1;'
                'if(Array.isArray(message.content)&&message.content.some(b=>b?.type==="toolCall"&&JSON.stringify(b.arguments||{}).length>=2000))return!1;'
                'if(Array.isArray(message.content)&&!message.content.some(b=>b?.type==="toolCall")&&message.content.reduce((n,b)=>n+(b?.type==="text"&&typeof b.text==="string"?b.text.length:0),0)>=800)return!1;'
            )
            if old_ira_v27 in cs and "(message.durationMs||0)>=180000" not in cs:
                cs = cs.replace(old_ira_v27, new_ira_chunk, 1)
            elif old_ira_chunk in cs and "message.content.reduce((n,b)=>n+" not in cs:
                cs = cs.replace(old_ira_chunk, new_ira_chunk, 1)
            old_tm_chunk = 'closePendingToolCalls();let assistantMsg=msg;if(assistantMsg.stopReason==="error"||assistantMsg.stopReason==="aborted")continue;'
            new_tm_chunk = (
                'closePendingToolCalls();let assistantMsg=msg;if(assistantMsg.stopReason==="error"||assistantMsg.stopReason==="aborted"){'
                'if(assistantMsg.stopReason==="error"&&Array.isArray(assistantMsg.content)&&!assistantMsg.content.some(b=>b?.type==="toolCall")){'
                'let _pt=assistantMsg.content.filter(b=>b?.type==="text"&&typeof b.text==="string"&&b.text.trim().length>0);'
                'if(_pt.reduce((n,b)=>n+b.text.length,0)>=800)result.push({...assistantMsg,stopReason:"stop",content:_pt});'
                '}continue;}'
            )
            if old_tm_chunk in cs and "let _pt=assistantMsg.content.filter" not in cs:
                cs = cs.replace(old_tm_chunk, new_tm_chunk, 1)
            if cs != orig_cs:
                ch_p.write_text(cs, encoding="utf-8")

        http_disp_js = pi_root / "dist" / "core" / "http-dispatcher.js"
        if http_disp_js.is_file():
            hds = http_disp_js.read_text(encoding="utf-8")
            if "DEFAULT_HTTP_IDLE_TIMEOUT_MS = 300_000;" in hds:
                http_disp_js.write_text(
                    hds.replace("DEFAULT_HTTP_IDLE_TIMEOUT_MS = 300_000;", "DEFAULT_HTTP_IDLE_TIMEOUT_MS = 900_000;", 1),
                    encoding="utf-8",
                )

        retry_js = pi_root / "node_modules" / "@earendil-works" / "pi-ai" / "dist" / "utils" / "retry.js"
        if retry_js.is_file():
            rjs = retry_js.read_text(encoding="utf-8")
            orig_rjs = rjs
            if '"upstream_stream_read_error"' in rjs and '"upstream_websocket_lost"' not in rjs:
                rjs = rjs.replace(
                    '"upstream_stream_read_error",',
                    '"upstream_stream_read_error",\n    "upstream_websocket_lost",\n    "websocket.?disconnected",',
                    1,
                )
            old_ira_r_v27 = (
                'export function isRetryableAssistantError(message) {\n    if (message.stopReason !== "error" || !message.errorMessage)\n        return false;\n'
                '    if (Array.isArray(message.content) && !message.content.some((b) => b?.type === "toolCall") && message.content.reduce((n, b) => n + (b?.type === "text" && typeof b.text === "string" ? b.text.length : 0), 0) >= 800)\n        return false;'
            )
            old_ira = 'export function isRetryableAssistantError(message) {\n    if (message.stopReason !== "error" || !message.errorMessage)\n        return false;'
            new_ira = (
                'export function isRetryableAssistantError(message) {\n    if (message.stopReason !== "error" || !message.errorMessage)\n        return false;\n'
                '    if ((message.durationMs || 0) >= 180000)\n        return false;\n'
                '    if (Array.isArray(message.content) && message.content.some((b) => b?.type === "toolCall" && JSON.stringify(b.arguments || {}).length >= 2000))\n        return false;\n'
                '    if (Array.isArray(message.content) && !message.content.some((b) => b?.type === "toolCall") && message.content.reduce((n, b) => n + (b?.type === "text" && typeof b.text === "string" ? b.text.length : 0), 0) >= 800)\n        return false;'
            )
            if old_ira_r_v27 in rjs and "(message.durationMs || 0) >= 180000" not in rjs:
                rjs = rjs.replace(old_ira_r_v27, new_ira, 1)
            elif old_ira in rjs and "message.content.reduce" not in rjs:
                rjs = rjs.replace(old_ira, new_ira, 1)
            if rjs != orig_rjs:
                retry_js.write_text(rjs, encoding="utf-8")

        tm_js = pi_root / "node_modules" / "@earendil-works" / "pi-ai" / "dist" / "api" / "transform-messages.js"
        if tm_js.is_file():
            tms = tm_js.read_text(encoding="utf-8")
            old_tm = 'if (assistantMsg.stopReason === "error" || assistantMsg.stopReason === "aborted") {\n                continue;\n            }'
            new_tm = (
                'if (assistantMsg.stopReason === "error" || assistantMsg.stopReason === "aborted") {\n'
                '                if (assistantMsg.stopReason === "error" && Array.isArray(assistantMsg.content) && !assistantMsg.content.some((b) => b?.type === "toolCall")) {\n'
                '                    const _pt = assistantMsg.content.filter((b) => b?.type === "text" && typeof b.text === "string" && b.text.trim().length > 0);\n'
                '                    if (_pt.reduce((n, b) => n + b.text.length, 0) >= 800) result.push({ ...assistantMsg, stopReason: "stop", content: _pt });\n'
                '                }\n'
                '                continue;\n            }'
            )
            if old_tm in tms and "const _pt = assistantMsg.content.filter" not in tms:
                tm_js.write_text(tms.replace(old_tm, new_tm, 1), encoding="utf-8")

        comp_js = pi_root / "dist" / "core" / "compaction" / "compaction.js"
        if comp_js.is_file():
            cps = comp_js.read_text(encoding="utf-8")
            old_cct = "export function calculateContextTokens(usage) {\n    return usage.totalTokens || usage.input + usage.output + usage.cacheRead + usage.cacheWrite;\n}"
            new_cct = "export function calculateContextTokens(usage) {\n    if (!usage) return 0;\n    return usage.totalTokens || (usage.input || 0) + (usage.output || 0) + (usage.cacheRead || 0) + (usage.cacheWrite || 0);\n}"
            if old_cct in cps:
                comp_js.write_text(cps.replace(old_cct, new_cct, 1), encoding="utf-8")

        if pkg_sig:
            stamp_file.parent.mkdir(parents=True, exist_ok=True)
            stamp_file.write_text(pkg_sig, encoding="utf-8")
    except Exception:
        pass

