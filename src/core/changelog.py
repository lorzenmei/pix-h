"""pix 更新日志: git 推送历史 → 面向用户的精简更新记录(含使用/复现示例)。

数据源: 当前仓库 main 分支最近 N 条 commit(排除 merge);
条目结构: {hash, date, message, usage?} — usage 由 _USAGE_HINTS 按关键词匹配补充,
帮助用户了解"怎么用/怎么验证"。
"""

from __future__ import annotations

import re
import subprocess
from datetime import datetime
from pathlib import Path
import sys

import config_store

_MEM: tuple[str, list[dict]] | None = None  # (HEAD hash, entries) — 避免每次打开都跑 git
MAX_ENTRIES = 30


def _repo_cwd() -> str | None:
    if getattr(sys, "frozen", False):
        cand = Path(sys.executable).resolve().parent
        if (cand / ".git").exists():
            return str(cand)
        return None
    cand = Path(__file__).resolve().parent.parent.parent
    return str(cand) if (cand / ".git").exists() else None

# 关键词 → 使用/复现说明(展示给其他用户: 如何用上新功能 / 如何验证修复)
_USAGE_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("phone", "手机", "隧道", "cpolar", "公网"),
     "手机端: 设置 → 手机监控端 → 复制地址(或点状态栏 🟢/🔵) → 手机浏览器打开;"
     " 出门用流量请启用公网隧道(自启开关在同一页)。"),
    (("fix", "修复"),
     "复现验证: 按描述场景操作一遍, 确认问题不再出现; 遇到异常时对话框/状态栏会显示具体原因。"),
    (("feat", "新增", "add"),
     "使用: 功能入口一般在 设置 / 工具菜单或侧栏; 找不到时用 Ctrl+K 搜索相关名称。"),
    (("性能", "perf", "优化"),
     "验证: 重复执行原卡顿操作对比流畅度; 无需任何配置, 升级后自动生效。"),
    (("模型", "glm", "思考", "model"),
     "使用: 顶部模型按钮选择模型; 缺价模型的花费会按官方目录价自动估算(本地单价设置可覆盖)。"),
    (("飞书", "feishu"),
     "使用: 设置 → 飞书远程桥 启用并绑定单聊; 手机发文字即可给目标工程派任务。"),
    (("安全", "security", "凭据"),
     "说明: 自动生效; 敏感信息(API Key 等)不会再出现在对话/日志中, 可在高级菜单开关。"),
]


def _usage_for(message: str) -> str:
    low = message.lower()
    for keys, hint in _USAGE_HINTS:
        if any(k in low for k in keys):
            return hint
    return "说明: 升级后自动生效, 无需额外操作。"


def _git_available() -> bool:
    try:
        subprocess.run(["git", "--version"], capture_output=True, timeout=6,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def _clean_subject(sha: str, subject: str) -> str:
    """精简提交标题: 去版本号前缀/常规 chore 与 merge 噪音保留语义。"""
    s = subject.strip()
    s = re.sub(r"^(?:V[\d.]+[A-Za-z]?|\d+(?:\.\d+)*[A-Za-z]?)\s*", "", s)
    return s


def _run_git_log(limit: int) -> list[dict]:
    fmt = "%h\x1f%ad\x1f%s"
    cwd = _repo_cwd()
    if cwd is None:
        return []
    out = subprocess.run(
        ["git", "log", f"-{limit * 2}", "--no-merges", "--date=format:%m-%d %H:%M", f"--pretty={fmt}"],
        cwd=cwd, capture_output=True, text=True, timeout=10, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if out.returncode != 0:
        return []
    entries: list[dict] = []
    for line in out.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 3:
            continue
        sha, date, subject = parts
        subject = _clean_subject(sha, subject)
        if not subject:
            continue
        entries.append({"hash": sha, "date": date, "message": subject,
                        "usage": _usage_for(subject)})
        if len(entries) >= limit:
            break
    return entries


def load(force: bool = False) -> list[dict]:
    """最近更新条目(时间倒序); 优先读缓存, HEAD 变化才重跑 git。"""
    global _MEM
    if not force and _MEM is not None:
        return _MEM[1]
    cwd = _repo_cwd()
    if cwd is None:
        _MEM = ("", [])
        return []
    try:
        head = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=cwd, capture_output=True, text=True,
            timeout=6, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        head = ""
    if not force and _MEM is not None and _MEM[0] == head:
        return _MEM[1]
    entries = _run_git_log(MAX_ENTRIES) if (head or _git_available()) else []
    _MEM = (head, entries)
    return entries


def latest_line() -> str:
    """状态栏/通知用的一句话摘要: 最新一条更新; 无 git 环境返回空。"""
    entries = load()
    if not entries:
        return ""
    e = entries[0]
    return f"{e['date']} {e['hash']} {e['message']}"
