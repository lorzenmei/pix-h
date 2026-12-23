#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bench_codemode.py — pi codemode(PTC) A/B 基准:对照"原生逐个工具调用"与"脚本化工具调用"的轮次/token/费用。

原理:用 PI_CODING_AGENT_DIR 把 pi 指向临时配置副本(复制 auth/models/settings,不碰真实配置),
按变体注入 defaultTools 与 codemode.mode;每个变体在全新工作区跑同一个任务,经 RPC 驱动并采集
get_session_stats / get_messages 与事件流,输出对照表。

用法:
    python scripts/bench_codemode.py --dry-run            # 只看计划不花钱
    python scripts/bench_codemode.py                      # 默认 off,only 各 1 次
    python scripts/bench_codemode.py --variants off,on,only --repeats 2

说明:三态变体的 defaultTools 统一为 ["read","ls","grep","find"](刻意不装 bash/powershell,
排除"shell 一行命令聚合"这条捷径,隔离出纯"逐文件内容进上下文 vs 沙箱内消化"的机制差异;
对应真实场景 = 受限工具集 / 重 MCP 环境)。仅读取文件,不修改任何文件。
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import random
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO / "scripts" / "bench_results"
HOME_AGENT = Path(os.environ.get("PI_CODING_AGENT_DIR") or (Path.home() / ".pi" / "agent"))

VARIANTS = ("off", "on", "only")

TASK = (
    "统计当前目录下所有 .csv 文件：输出一个 Markdown 表格，列出每个文件的文件名、行数（不含表头）、"
    "amount 列数值的总和（保留 2 位小数）；表格最后一行输出所有文件的总计。"
    "只输出这个表格和一句总结，不要修改任何文件。"
)


# --------------------------------------------------------------------------- pi 定位（镜像 src/pi_backend.py 优先级）

def _argv_from_path(value: str) -> list[str] | None:
    value = (value or "").strip().strip('"')
    if not value:
        return None
    p = Path(value).expanduser()
    if not p.exists():
        return None
    if os.name == "nt" and p.suffix.lower() in (".cmd", ".bat"):
        return ["cmd.exe", "/c", str(p)]
    return [str(p)]


def resolve_pi_argv() -> list[str] | None:
    override = os.environ.get("PIX_PI_COMMAND")
    if override:
        argv = _argv_from_path(override) or shlex.split(override)
        if argv:
            return argv
    which = shutil.which("pi")
    if which:
        pkg_cli = (
            Path(which).resolve().parent / "node_modules" / "@earendil-works"
            / "pi-coding-agent" / "dist" / "bundle" / "cli.js"
        )
        node = shutil.which("node")
        if pkg_cli.exists() and node:
            return [node, str(pkg_cli)]
        return [str(Path(which).resolve())]
    return None


# --------------------------------------------------------------------------- 隔离环境构造

def make_agent_dir(variant: str, root: Path) -> Path:
    """临时 agent 目录:复制 auth/models,改写 settings(defaultTools + codemode.mode)。"""
    d = root / f"agent-{variant}"
    d.mkdir(parents=True, exist_ok=True)
    for name in ("auth.json", "models.json", "models-store.json"):
        src = HOME_AGENT / name
        if src.exists():
            shutil.copy2(src, d / name)
    settings: dict = {}
    src_settings = HOME_AGENT / "settings.json"
    if src_settings.exists():
        try:
            settings = json.loads(src_settings.read_text(encoding="utf-8"))
        except Exception:
            settings = {}
    # 剥离干扰项:packages(第三方扩展)/mcp 面统一,双变体等价
    settings.pop("packages", None)
    tools = list(settings.get("defaultTools") or [])
    tools = [t for t in tools if isinstance(t, str)]
    # 统一基线工具集:刻意无 bash/powershell,隔离 PTC 机制差异
    tools = ["read", "ls", "grep", "find"]
    if variant != "off":
        tools = tools + ["+codemode"]
        settings["codemode"] = {"mode": "on" if variant == "on" else "only"}
    else:
        settings.pop("codemode", None)
    settings["defaultTools"] = tools
    (d / "settings.json").write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    return d


def gen_workspace(path: Path, n_files: int, repeat: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    notes = ["", "VIP", "已发货", "加急", "礼盒包装"]
    for i in range(1, n_files + 1):
        rng = random.Random(1000 + repeat * 1000 + i)
        rows = rng.randint(120, 320)
        lines = ["order_id,date,region,amount,qty,note"]
        for r in range(rows):
            lines.append(
                f"ORD{i:02d}{r:05d},2026-0{rng.randint(1,9)}-{rng.randint(10,28)},"
                f"{rng.choice(['east','west','south','north'])},{rng.uniform(5, 500):.2f},"
                f"{rng.randint(1, 9)},{rng.choice(notes)}"
            )
        (path / f"sales_{i:02d}.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- RPC 驱动

class Rpc:
    def __init__(self, argv: list[str], cwd: Path, env: dict):
        self.proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(cwd), env=env,
        )
        self.q: queue.Queue = queue.Queue()
        self.stderr_tail: list[str] = []
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:  # 二进制 readline:只按 LF 分帧,规避 U+2028 陷阱
            line = line.strip()
            if not line:
                continue
            try:
                self.q.put(json.loads(line))
            except Exception:
                self.q.put({"type": "_unparsable", "raw": line[:200].decode("utf-8", "replace")})

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            text = line.decode("utf-8", "replace").rstrip()
            self.stderr_tail.append(text)
            del self.stderr_tail[:-40]  # 只留尾部 40 行

    def request(self, cmd: dict, rid: str, timeout: float) -> dict | None:
        assert self.proc.stdin is not None
        cmd = {"id": rid, **cmd}
        self.proc.stdin.write((json.dumps(cmd, ensure_ascii=False) + "\n").encode("utf-8"))
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                rec = self.q.get(timeout=min(1.0, deadline - time.time()))
            except queue.Empty:
                if self.proc.poll() is not None:
                    return None
                continue
            if rec.get("type") == "response" and rec.get("id") == rid:
                return rec
            self.q.put(rec)  # 非目标响应/事件放回,交给事件循环
            time.sleep(0.02)
        return None

    def wait_settled(self, timeout: float, counters: dict) -> bool:
        deadline = time.time() + timeout
        last_beat = time.time()
        while time.time() < deadline:
            try:
                rec = self.q.get(timeout=min(1.0, max(0.0, deadline - time.time())))
            except queue.Empty:
                if self.proc.poll() is not None:
                    return False
            else:
                t = rec.get("type", "")
                counters[t] = counters.get(t, 0) + 1
                counters["_last"] = t
                if t == "tool_execution_start" and rec.get("parentToolCallId"):
                    counters["nested_tool_calls"] += 1
                if t == "agent_settled":
                    return True
            if time.time() - last_beat >= 20:
                last_beat = time.time()
                print(f"  ...运行中 {int(timeout - (deadline - time.time()))}s "
                      f"事件={sum(v for k, v in counters.items() if not str(k).startswith('_'))} "
                      f"嵌套={counters['nested_tool_calls']} 最近事件={counters.get('_last', '-')}", flush=True)
        return False

    def close(self, force: bool = False) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:
            force = True
        if force:
            try:
                self.proc.kill()
            except Exception:
                pass


def walk_nested_calls(o) -> int:
    if isinstance(o, dict):
        n = 0
        for k, v in o.items():
            if k == "nestedCalls" and isinstance(v, list):
                n += len(v)
            else:
                n += walk_nested_calls(v)
        return n
    if isinstance(o, list):
        return sum(walk_nested_calls(v) for v in o)
    return 0


def run_variant(pi_argv: list[str], variant: str, repeat: int, args) -> dict:
    root = Path(tempfile.mkdtemp(prefix=f"pix-bench-{variant}-r{repeat}-"))
    agent_dir = make_agent_dir(variant, root)
    ws = root / "ws"
    gen_workspace(ws, args.files, repeat)
    sess = root / "sess"
    sess.mkdir(parents=True, exist_ok=True)

    argv = pi_argv + ["--mode", "rpc", "--session-dir", str(sess)]
    if args.model:
        argv += ["--model", args.model]
    env = dict(os.environ)
    env["PI_CODING_AGENT_DIR"] = str(agent_dir)

    m: dict = {"variant": variant, "repeat": repeat, "ok": False}
    t0 = time.time()
    rpc = Rpc(argv, cwd=ws, env=env)
    try:
        st = rpc.request({"type": "get_state"}, "s1", 20)
        model = (st or {}).get("data", {}).get("model") or {}
        m["model"] = f"{model.get('provider', '?')}/{model.get('id', '?')}"
        resp = rpc.request({"type": "prompt", "message": TASK}, "p1", 30)
        disp = ((resp or {}).get("data") or {}).get("disposition")
        if not (resp or {}).get("success") or disp not in ("started", "queued"):
            m["error"] = f"prompt 未被接受: {resp}"
            return m
        counters: dict = {"nested_tool_calls": 0}
        settled = rpc.wait_settled(args.timeout, counters)
        m["wall_s"] = round(time.time() - t0, 1)
        if not settled:
            m["error"] = f"超时({args.timeout}s)或进程退出; stderr 尾部: {' | '.join(rpc.stderr_tail[-3:])}"
            return m
        stats = rpc.request({"type": "get_session_stats"}, "g1", 30)
        msgs = rpc.request({"type": "get_messages"}, "g2", 60)
        d = (stats or {}).get("data") or {}
        tk = d.get("tokens") or {}
        cu = d.get("contextUsage") or {}
        m.update({
            "ok": True,
            "turns": d.get("assistantMessages"),
            "tool_calls": d.get("toolCalls"),
            "nested_calls": walk_nested_calls((msgs or {}).get("data", {}).get("messages", [])),
            "nested_events": counters.get("nested_tool_calls", 0),
            "tok_in": tk.get("input"), "tok_out": tk.get("output"),
            "cache_read": tk.get("cacheRead"), "cache_write": tk.get("cacheWrite"),
            "tok_total": tk.get("total"),
            "cost_usd": d.get("cost"),
            "ctx_pct": cu.get("percent"), "ctx_tokens": cu.get("tokens"),
            "compactions": counters.get("compaction_start", 0),
        })
        (ws / "_answer.md").write_text("", encoding="utf-8")  # 占位,防止误删工作区
    finally:
        rpc.close(force=not m.get("ok"))
        m["workdir"] = str(root)
    return m


# --------------------------------------------------------------------------- 汇总输出

ROWS = [
    ("墙钟时间(s)", "wall_s", "{:.1f}"),
    ("轮次(assistant 消息数=模型请求次数)", "turns", "{:.1f}"),
    ("transcript 可见工具调用", "tool_calls", "{:.1f}"),
    ("脚本内子调用(nestedCalls)", "nested_calls", "{:.1f}"),
    ("嵌套调用事件数", "nested_events", "{:.1f}"),
    ("输入 tokens(含逐轮重发)", "tok_in", "{:,.0f}"),
    ("cacheRead tokens", "cache_read", "{:,.0f}"),
    ("输出 tokens", "tok_out", "{:,.0f}"),
    ("tokens 总计", "tok_total", "{:,.0f}"),
    ("费用(USD, 接入点口径)", "cost_usd", "{:.4f}"),
    ("上下文占用(%, 会话末)", "ctx_pct", "{:.1f}"),
    ("上下文占用(tokens, 会话末)", "ctx_tokens", "{:,.0f}"),
    ("自动压缩触发次数", "compactions", "{:.1f}"),
]

def fmt(v, f):
    return "—" if v is None else f.format(float(v))

def print_report(runs: list[dict]) -> str:
    variants = [v for v in VARIANTS if any(r["variant"] == v for r in runs)]
    lines = ["", "## codemode(PTC) A/B 对照", ""]
    lines.append("| 指标 | " + " | ".join(variants) + " |")
    lines.append("|---|" + "---|" * len(variants))
    for label, key, f in ROWS:
        cells = []
        for v in variants:
            vals = [r[key] for r in runs if r["variant"] == v and r.get("ok") and r.get(key) is not None]
            cells.append(fmt(sum(vals) / len(vals), f) if vals else "—")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    ok_line = "| 成功运行次数 | " + " | ".join(
        f"{sum(1 for r in runs if r['variant'] == v and r.get('ok'))}/{sum(1 for r in runs if r['variant'] == v)}"
        for v in variants) + " |"
    lines.append(ok_line)
    model_line = "| 模型 | " + " | ".join(
        next((r.get("model", "?") for r in runs if r["variant"] == v), "?") for v in variants) + " |"
    lines.append(model_line)
    lines.append("")
    lines.append("> 工具集统一为 read/ls/grep/find(无 bash/powershell),以隔离\"逐文件内容进上下文 vs 沙箱内消化\"的机制差异;")
    lines.append("> off=原生逐个工具调用, on=混合(codemode 可用), only=仅脚本(工具对模型隐藏)。任务: 汇总 12 个 CSV 的行数与 amount 总和。")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="pi codemode(PTC) A/B 基准")
    ap.add_argument("--variants", default="off,only", help="逗号分隔: off,on,only")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--files", type=int, default=12, help="工作区 CSV 文件数")
    ap.add_argument("--timeout", type=int, default=480, help="单次运行 agent_settled 超时(秒)")
    ap.add_argument("--model", default=None, help="覆盖模型(id, 否则用 settings 默认)")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划, 不启动 pi")
    ap.add_argument("--keep", action="store_true", help="保留临时工作区(调试用)")
    args = ap.parse_args()

    pi_argv = resolve_pi_argv()
    if not pi_argv:
        print("未找到 pi(可设 PIX_PI_COMMAND 环境变量)", file=sys.stderr)
        return 2

    variants = [v.strip() for v in args.variants.split(",") if v.strip() in VARIANTS]
    if not variants:
        print("无有效变体", file=sys.stderr)
        return 2

    try:
        ver = subprocess.run(pi_argv + ["--version"], capture_output=True, text=True, timeout=20)
        pi_version = (ver.stdout or ver.stderr).strip().splitlines()[-1] if (ver.stdout or ver.stderr) else "?"
    except Exception:
        pi_version = "?"

    print(f"pi: {' '.join(pi_argv)}  (version: {pi_version})")
    print(f"agent 目录(基): {HOME_AGENT}")
    print(f"变体: {variants}  重复: {args.repeats}  文件数: {args.files}  单次超时: {args.timeout}s")
    print(f"任务: {TASK[:60]}...")
    if args.dry_run:
        for v in variants:
            with tempfile.TemporaryDirectory() as td:
                ad = make_agent_dir(v, Path(td))
                s = json.loads((ad / "settings.json").read_text(encoding="utf-8"))
                print(f"  [{v}] defaultTools={s.get('defaultTools')} codemode={s.get('codemode')}")
        print("dry-run 完成, 未启动 pi。")
        return 0

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    runs: list[dict] = []
    for v in variants:
        for r in range(1, args.repeats + 1):
            print(f"\n=== 运行 variant={v} repeat={r} ... ===", flush=True)
            m = run_variant(pi_argv, v, r, args)
            runs.append(m)
            if m.get("ok"):
                print(f"  完成: {m['wall_s']}s 轮次={m['turns']} 工具调用={m['tool_calls']} "
                      f"嵌套子调用={m['nested_calls']} tokens={m['tok_total']:,} cost=${m['cost_usd']:.4f}")
            else:
                print(f"  失败: {m.get('error')}")
            if not args.keep:
                shutil.rmtree(m.get("workdir", ""), ignore_errors=True)

    report = print_report(runs)
    print(report)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    (RESULTS_DIR / f"bench_{ts}.md").write_text(report, encoding="utf-8")
    (RESULTS_DIR / f"bench_{ts}.json").write_text(json.dumps(runs, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n结果已保存: {RESULTS_DIR / f'bench_{ts}.md'}")
    return 0 if all(r.get("ok") for r in runs) else 1


if __name__ == "__main__":
    sys.exit(main())
