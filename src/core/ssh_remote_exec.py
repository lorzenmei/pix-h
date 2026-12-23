"""SSH / SCP / Tar-Sync execution engine and Ubuntu development environment inspector.

Pure Python standard library + system OpenSSH (`ssh` / `scp`).
Supports both SSH key auth and password auth (via ephemeral `SSH_ASKPASS` helper with secret
passed exclusively through child process environment variables).
"""
from __future__ import annotations

from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Any, Iterator

import ssh_remote_store as store

DEFAULT_SYNC_EXCLUDES: tuple[str, ...] = (
    ".git", ".venv", "venv", "__pycache__", "node_modules", ".idea", ".vscode",
    "dist", "dist_electron", "build", "Build", ".pytest_cache", ".mypy_cache",
    "*.pyc", "*.pyo", "*.exe", "*.dll", "*.pdb", "nul",
)
_MAX_OUTPUT_CHARS = 120_000


def find_ssh_binaries() -> dict[str, str]:
    """Locate OpenSSH `ssh` and `scp` executables (preferring native Windows OpenSSH on NT)."""
    ssh_bin = ""
    scp_bin = ""
    if os.name == "nt":
        sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        win_ssh = sys_root / "System32" / "OpenSSH" / "ssh.exe"
        win_scp = sys_root / "System32" / "OpenSSH" / "scp.exe"
        if win_ssh.is_file():
            ssh_bin = str(win_ssh)
        if win_scp.is_file():
            scp_bin = str(win_scp)
    if not ssh_bin:
        ssh_bin = shutil.which("ssh") or ""
    if not scp_bin:
        scp_bin = shutil.which("scp") or ""
    return {"ssh": ssh_bin, "scp": scp_bin}


def _posix_path_expr(path: str) -> str:
    """Convert a remote path (supporting `~` and `~/...`) into a safe POSIX shell expression."""
    raw = str(path or "~").strip() or "~"
    if raw == "~":
        return '"$HOME"'
    if raw.startswith("~/"):
        return '"$HOME"/' + shlex.quote(raw[2:])
    return shlex.quote(raw)


def _truncate(text: str, limit: int = _MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = limit // 2
    tail = limit - head
    return text[:head] + f"\n... [truncated {len(text) - limit} chars] ...\n" + text[-tail:], True


@contextmanager
def ssh_auth_env(host_rec: dict[str, Any]) -> Iterator[tuple[dict[str, str], bool]]:
    """Prepare child process env and optional ephemeral `SSH_ASKPASS` script when password is set."""
    env = dict(os.environ)
    password = store.unprotect_secret(str(host_rec.get("password_enc") or ""))
    use_password = bool(password) and host_rec.get("auth_mode") != "key"
    helper_path: Path | None = None
    try:
        if use_password:
            suffix = ".cmd" if os.name == "nt" else ".sh"
            fd, tmp_name = tempfile.mkstemp(prefix="pix_askpass_", suffix=suffix)
            helper_path = Path(tmp_name)
            if os.name == "nt":
                py_exe = Path(sys.executable)
                if not getattr(sys, "frozen", False) and py_exe.is_file():
                    script = f'@"{py_exe}" -c "import os,sys;sys.stdout.write(os.environ.get(\'PIX_SSH_PASS\',\'\'))"\r\n'
                else:
                    script = '@powershell -NoProfile -NonInteractive -Command "[Console]::Out.Write($env:PIX_SSH_PASS)"\r\n'
                with os.fdopen(fd, "w", encoding="ascii", newline="") as fh:
                    fh.write(script)
            else:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write("#!/bin/sh\nprintf '%s' \"$PIX_SSH_PASS\"\n")
                os.chmod(helper_path, 0o700)
            env["SSH_ASKPASS"] = str(helper_path)
            env["SSH_ASKPASS_REQUIRE"] = "force"
            env["DISPLAY"] = env.get("DISPLAY") or "pix:0"
            env["PIX_SSH_PASS"] = password
        yield env, use_password
    finally:
        if helper_path is not None:
            try:
                helper_path.unlink(missing_ok=True)
            except OSError:
                pass


def build_ssh_argv(
    host_rec: dict[str, Any],
    remote_cmd: str,
    *,
    use_password: bool = False,
    ssh_bin: str = "",
) -> list[str]:
    binary = ssh_bin or find_ssh_binaries()["ssh"]
    if not binary:
        raise RuntimeError("未检测到 OpenSSH (`ssh`) 客户端，请确认系统已安装 OpenSSH。")
    timeout = max(3, min(60, int(host_rec.get("connect_timeout") or 10)))
    strict = str(host_rec.get("strict_host_key") or "accept-new")
    argv = [
        binary,
        "-p", str(int(host_rec.get("port") or 22)),
        "-o", f"ConnectTimeout={timeout}",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3",
        "-o", f"StrictHostKeyChecking={strict}",
        "-o", "LogLevel=ERROR",
    ]
    if use_password:
        argv += ["-o", "BatchMode=no", "-o", "NumberOfPasswordPrompts=1"]
    else:
        argv += ["-o", "BatchMode=yes"]
    identity = str(host_rec.get("identity_file") or "").strip()
    if identity:
        argv += ["-i", str(Path(identity).expanduser())]
    target = f"{host_rec['user']}@{host_rec['host']}"
    argv.append(target)
    argv.append(remote_cmd)
    return argv


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def run_ssh_raw(
    host_rec: dict[str, Any],
    remote_cmd: str,
    *,
    timeout: int = 60,
    stdin_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Execute a raw remote shell command via OpenSSH and return structured stdout/stderr/exit."""
    t0 = time.monotonic()
    with ssh_auth_env(host_rec) as (env, use_password):
        argv = build_ssh_argv(host_rec, remote_cmd, use_password=use_password)
        try:
            proc = subprocess.run(
                argv,
                input=stdin_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=max(3, min(1800, int(timeout or 60))),
                env=env,
                creationflags=_creation_flags(),
            )
            dur = int((time.monotonic() - t0) * 1000)
            stdout, out_trunc = _truncate(proc.stdout.decode("utf-8", errors="replace"))
            stderr, err_trunc = _truncate(proc.stderr.decode("utf-8", errors="replace"))
            return {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "stdout": stdout,
                "stderr": stderr,
                "truncated": out_trunc or err_trunc,
                "duration_ms": dur,
            }
        except subprocess.TimeoutExpired as exc:
            dur = int((time.monotonic() - t0) * 1000)
            out_s = (exc.stdout or b"").decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else str(exc.stdout or "")
            err_s = (exc.stderr or b"").decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else str(exc.stderr or "")
            return {
                "ok": False,
                "exit_code": 124,
                "stdout": _truncate(out_s)[0],
                "stderr": (_truncate(err_s)[0] + f"\n[Timeout after {timeout}s]").strip(),
                "truncated": False,
                "duration_ms": dur,
            }
        except OSError as exc:
            return {
                "ok": False,
                "exit_code": -1,
                "stdout": "",
                "stderr": str(exc),
                "truncated": False,
                "duration_ms": int((time.monotonic() - t0) * 1000),
            }


def exec_remote(
    host_id_or_ref: str,
    command: str,
    *,
    cwd: str = "",
    timeout: int = 90,
    source: str = "ui",
    confirm_dangerous: bool = False,
    project_path: str = "",
) -> dict[str, Any]:
    """Execute a command in `cwd` on a registered SSH host with safety checks and audit history."""
    host_rec = store.get_host(host_id_or_ref, project_path=project_path, include_secrets=True)
    if host_rec is None:
        raise ValueError("未找到目标 SSH 主机，请先添加或指定主机。")
    cmd = str(command or "").strip()
    if not cmd:
        raise ValueError("执行命令不能为空")
    danger = store.detect_dangerous_command(cmd)
    if danger and not confirm_dangerous:
        return {
            "ok": False,
            "blocked": True,
            "danger_reason": danger,
            "exit_code": -2,
            "stdout": "",
            "stderr": f"高危指令已拦截 ({danger})。如确认执行，请显式传入 confirm_dangerous=true。",
            "host": store.public_host(host_rec),
        }

    eff_cwd = str(cwd or host_rec.get("default_cwd") or "~").strip() or "~"
    wrapped = f"cd {_posix_path_expr(eff_cwd)} 2>/dev/null || true; {cmd}"
    res = run_ssh_raw(host_rec, wrapped, timeout=timeout)
    if res["ok"]:
        store.update_host_status(host_rec["id"], status="online", error="", connected=True)
    elif res["exit_code"] == 255:
        store.update_host_status(host_rec["id"], status="error", error=res["stderr"] or "SSH connection failed")
    preview = (res["stdout"] or res["stderr"] or "").strip()
    store.append_history(
        host_id=host_rec["id"],
        host_label=host_rec["name"],
        command=cmd,
        cwd=eff_cwd,
        exit_code=res["exit_code"],
        duration_ms=res["duration_ms"],
        source=source,
        output_preview=preview,
    )
    return {**res, "cwd": eff_cwd, "host": store.public_host(host_rec)}


def test_connection(host_id_or_ref: str) -> dict[str, Any]:
    host_rec = store.get_host(host_id_or_ref, include_secrets=True)
    if host_rec is None:
        raise ValueError(f"未找到 SSH 主机: {host_id_or_ref}")
    probe = "printf 'PIX_OK|%s|%s|%s\\n' \"$(whoami)\" \"$(hostname)\" \"$(uname -srm)\""
    res = run_ssh_raw(host_rec, probe, timeout=max(5, int(host_rec.get("connect_timeout") or 10)))
    if res["ok"] and "PIX_OK|" in res["stdout"]:
        parts = res["stdout"].strip().splitlines()[-1].split("|")
        info = {
            "remote_user": parts[1] if len(parts) > 1 else host_rec["user"],
            "hostname": parts[2] if len(parts) > 2 else host_rec["host"],
            "uname": parts[3] if len(parts) > 3 else "",
        }
        store.update_host_status(host_rec["id"], status="online", error="", connected=True)
        return {"ok": True, "latency_ms": res["duration_ms"], **info, "host": store.get_host(host_rec["id"])}
    err = (res["stderr"] or res["stdout"] or "无法连接到远程主机").strip()
    store.update_host_status(host_rec["id"], status="error", error=err)
    return {"ok": False, "latency_ms": res["duration_ms"], "error": err, "host": store.get_host(host_rec["id"])}


# ====================================================================================
# Ubuntu / Linux Dev Environment Inspector (single batched SSH probe)
# ====================================================================================

_INSPECT_SCRIPT = r'''
echo "===PIX:OS==="
(. /etc/os-release 2>/dev/null && printf "pretty=%s\nid=%s\nversion=%s\n" "$PRETTY_NAME" "$ID" "$VERSION_ID") || true
printf "hostname=%s\nkernel=%s\narch=%s\nuser=%s\nuptime=%s\n" "$(hostname 2>/dev/null)" "$(uname -r 2>/dev/null)" "$(uname -m 2>/dev/null)" "$(whoami 2>/dev/null)" "$(uptime -p 2>/dev/null || uptime 2>/dev/null)"
printf "cpus=%s\nload=%s\n" "$(nproc 2>/dev/null || echo 1)" "$(cat /proc/loadavg 2>/dev/null | awk '{print $1" "$2" "$3}')"

echo "===PIX:MEM==="
free -m 2>/dev/null | awk 'NR==2{printf "%s %s %s\n",$2,$3,$7}'

echo "===PIX:DISK==="
df -h / "$PIX_TARGET_DIR" 2>/dev/null | awk 'NR>1{print $6"|"$2"|"$3"|"$4"|"$5}' | sort -u

echo "===PIX:GPU==="
if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu --format=csv,noheader,nounits 2>/dev/null
fi

echo "===PIX:TOOLS==="
for t in python3 gcc g++ cmake make ninja git docker node npm ros2 colcon; do
  if command -v "$t" >/dev/null 2>&1; then
    v="$("$t" --version 2>&1 | head -n 1 | tr '\r\n' '  ')"
    printf "%s|%s\n" "$t" "${v:0:80}"
  fi
done

echo "===PIX:WORKSPACE==="
TARGET="${PIX_TARGET_DIR:-$HOME}"
case "$TARGET" in
  "~") TARGET="$HOME" ;;
  "~/"*) TARGET="$HOME/${TARGET#~/}" ;;
esac
if [ -d "$TARGET" ]; then
  echo "exists=1"
  echo "resolved=$(cd "$TARGET" && pwd)"
  if git -C "$TARGET" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "is_git=1"
    echo "branch=$(git -C "$TARGET" rev-parse --abbrev-ref HEAD 2>/dev/null)"
    echo "head=$(git -C "$TARGET" log -1 --format='%h %s' 2>/dev/null)"
    echo "dirty=$(git -C "$TARGET" status --porcelain 2>/dev/null | wc -l | tr -d ' ')"
    echo "===PIX:GITLOG==="
    git -C "$TARGET" log -5 --format='%h|%cr|%an|%s' 2>/dev/null
  else
    echo "is_git=0"
  fi
else
  echo "exists=0"
  echo "resolved=$TARGET"
fi

echo "===PIX:PROCS==="
ps -eo pid,pcpu,pmem,comm,args --sort=-pcpu 2>/dev/null | awk 'NR>1 && NR<=15{pid=$1;cpu=$2;mem=$3;comm=$4;$1=$2=$3=$4=""; sub(/^[ \t]+/,""); printf "%s|%s|%s|%s|%s\n",pid,cpu,mem,comm,substr($0,1,120)}'

echo "===PIX:PORTS==="
(ss -tlnp 2>/dev/null || netstat -tlnp 2>/dev/null) | awk 'NR>1 && NR<=16{print $4"|"$6}'

echo "===PIX:TMUX==="
tmux ls 2>/dev/null || true
'''


def parse_inspect_output(raw: str) -> dict[str, Any]:
    sections: dict[str, list[str]] = {}
    cur = ""
    for line in raw.splitlines():
        if line.startswith("===PIX:") and line.endswith("==="):
            cur = line[7:-3].strip()
            sections[cur] = []
        elif cur:
            sections[cur].append(line)

    def _kv(lines: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for ln in lines:
            if "=" in ln:
                k, v = ln.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    os_kv = _kv(sections.get("OS", []))
    mem_parts = (sections.get("MEM", [""])[0] if sections.get("MEM") else "").split()
    mem = {}
    if len(mem_parts) >= 2 and mem_parts[0].isdigit() and mem_parts[1].isdigit():
        tot, used = int(mem_parts[0]), int(mem_parts[1])
        avail = int(mem_parts[2]) if len(mem_parts) >= 3 and mem_parts[2].isdigit() else max(0, tot - used)
        mem = {"total_mb": tot, "used_mb": used, "avail_mb": avail, "percent": round(used * 100.0 / tot, 1) if tot else 0.0}

    disks = []
    for ln in sections.get("DISK", []):
        p = ln.split("|")
        if len(p) >= 5:
            disks.append({"mount": p[0], "size": p[1], "used": p[2], "avail": p[3], "use_pct": p[4]})

    gpus = []
    for ln in sections.get("GPU", []):
        p = [x.strip() for x in ln.split(",")]
        if len(p) >= 5:
            gpus.append({"name": p[0], "mem_used_mb": p[1], "mem_total_mb": p[2], "util_pct": p[3], "temp_c": p[4]})

    tools: dict[str, str] = {}
    for ln in sections.get("TOOLS", []):
        if "|" in ln:
            k, v = ln.split("|", 1)
            tools[k.strip()] = v.strip()

    ws_kv = _kv(sections.get("WORKSPACE", []))
    git_commits = []
    for ln in sections.get("GITLOG", []):
        p = ln.split("|", 3)
        if len(p) >= 4:
            git_commits.append({"hash": p[0], "when": p[1], "author": p[2], "subject": p[3]})

    procs = []
    for ln in sections.get("PROCS", []):
        p = ln.split("|", 4)
        if len(p) >= 5:
            procs.append({"pid": p[0], "cpu": p[1], "mem": p[2], "comm": p[3], "cmd": p[4]})

    ports = []
    for ln in sections.get("PORTS", []):
        if "|" in ln:
            addr, proc = ln.split("|", 1)
            if addr.strip():
                ports.append({"addr": addr.strip(), "proc": proc.strip()[:80]})

    tmux_sessions = [ln.strip() for ln in sections.get("TMUX", []) if ln.strip()]

    return {
        "inspected_at": time.time(),
        "os": {
            "pretty": os_kv.get("pretty") or os_kv.get("id") or "Linux",
            "id": os_kv.get("id", ""),
            "version": os_kv.get("version", ""),
            "hostname": os_kv.get("hostname", ""),
            "kernel": os_kv.get("kernel", ""),
            "arch": os_kv.get("arch", ""),
            "user": os_kv.get("user", ""),
            "uptime": os_kv.get("uptime", ""),
            "cpus": int(os_kv["cpus"]) if os_kv.get("cpus", "").isdigit() else 0,
            "load": os_kv.get("load", ""),
        },
        "memory": mem,
        "disks": disks,
        "gpus": gpus,
        "tools": tools,
        "workspace": {
            "exists": ws_kv.get("exists") == "1",
            "path": ws_kv.get("resolved", ""),
            "is_git": ws_kv.get("is_git") == "1",
            "branch": ws_kv.get("branch", ""),
            "head": ws_kv.get("head", ""),
            "dirty_count": int(ws_kv["dirty"]) if ws_kv.get("dirty", "").isdigit() else 0,
            "recent_commits": git_commits,
        },
        "processes": procs,
        "ports": ports,
        "tmux": tmux_sessions,
    }


def inspect_host(host_id_or_ref: str, *, cwd: str = "", project_path: str = "") -> dict[str, Any]:
    host_rec = store.get_host(host_id_or_ref, project_path=project_path, include_secrets=True)
    if host_rec is None:
        raise ValueError("未找到目标 SSH 主机")
    target_dir = str(cwd or host_rec.get("default_cwd") or "~").strip() or "~"
    remote_cmd = f"PIX_TARGET_DIR={shlex.quote(target_dir)} bash -s"
    res = run_ssh_raw(host_rec, remote_cmd, timeout=25, stdin_bytes=_INSPECT_SCRIPT.encode("utf-8"))
    if not res["ok"] and not res["stdout"]:
        err = (res["stderr"] or "无法采集远程开发环境信息").strip()
        store.update_host_status(host_rec["id"], status="error", error=err)
        return {"ok": False, "error": err, "host": store.get_host(host_rec["id"])}
    snap = parse_inspect_output(res["stdout"])
    store.update_host_status(host_rec["id"], status="online", error="", connected=True, snapshot=snap)
    return {"ok": True, "latency_ms": res["duration_ms"], "snapshot": snap, "host": store.get_host(host_rec["id"])}


# ====================================================================================
# Remote File Operations, Project Tar-Sync & One-Click SSH Key Deployment
# ====================================================================================

def list_remote_dir(host_id_or_ref: str, path: str = "~", *, project_path: str = "") -> dict[str, Any]:
    host_rec = store.get_host(host_id_or_ref, project_path=project_path, include_secrets=True)
    if host_rec is None:
        raise ValueError("未找到目标 SSH 主机")
    target = str(path or host_rec.get("default_cwd") or "~").strip() or "~"
    py_probe = (
        "python3 -c 'import json,os,stat,sys; "
        "p=os.path.expanduser(sys.argv[1]); p=os.path.abspath(p); "
        "entries=[]; "
        "for e in sorted(os.scandir(p), key=lambda x:(not x.is_dir(follow_symlinks=False), x.name.lower())): "
        " st=e.stat(follow_symlinks=False); "
        " entries.append({\"name\":e.name,\"path\":e.path,\"is_dir\":stat.S_ISDIR(st.st_mode),"
        "\"is_link\":stat.S_ISLNK(st.st_mode),\"size\":st.st_size,\"mtime\":st.st_mtime}); "
        "print(json.dumps({\"path\":p,\"parent\":os.path.dirname(p),\"entries\":entries[:300]}))' "
        f"{_posix_path_expr(target)}"
    )
    res = run_ssh_raw(host_rec, py_probe, timeout=20)
    if res["ok"] and res["stdout"].strip():
        try:
            parsed = json.loads(res["stdout"].strip().splitlines()[-1])
            store.update_host_status(host_rec["id"], status="online", error="", connected=True)
            return {"ok": True, **parsed, "host": store.get_host(host_rec["id"])}
        except ValueError:
            pass
    # POSIX fallback if python3 is unavailable
    ls_cmd = f"cd {_posix_path_expr(target)} && pwd && ls -la --color=never"
    fb = run_ssh_raw(host_rec, ls_cmd, timeout=20)
    if not fb["ok"]:
        return {"ok": False, "error": (fb["stderr"] or res["stderr"] or "无法读取目录").strip()}
    lines = fb["stdout"].splitlines()
    resolved = lines[0].strip() if lines else target
    entries = []
    for ln in lines[2:]:
        parts = ln.split(None, 8)
        if len(parts) < 9 or parts[8] in (".", ".."):
            continue
        name = parts[8].split(" -> ", 1)[0]
        entries.append({
            "name": name,
            "path": f"{resolved.rstrip('/')}/{name}",
            "is_dir": parts[0].startswith("d"),
            "is_link": parts[0].startswith("l"),
            "size": int(parts[4]) if parts[4].isdigit() else 0,
            "mtime": 0,
        })
    return {"ok": True, "path": resolved, "parent": str(Path(resolved).parent).replace("\\", "/"), "entries": entries}


def read_remote_file(
    host_id_or_ref: str,
    remote_path: str,
    *,
    offset: int = 1,
    limit: int = 400,
    project_path: str = "",
) -> dict[str, Any]:
    host_rec = store.get_host(host_id_or_ref, project_path=project_path, include_secrets=True)
    if host_rec is None:
        raise ValueError("未找到目标 SSH 主机")
    rp = str(remote_path or "").strip()
    if not rp:
        raise ValueError("远程文件路径不能为空")
    start = max(1, int(offset or 1))
    count = max(1, min(2000, int(limit or 400)))
    end = start + count - 1
    cmd = (
        f"TARGET={_posix_path_expr(rp)}; "
        "if [ ! -f \"$TARGET\" ]; then echo '__PIX_MISSING__' >&2; exit 2; fi; "
        "wc -l < \"$TARGET\"; echo '===PIX_CONTENT==='; "
        f"sed -n '{start},{end}p' \"$TARGET\""
    )
    res = run_ssh_raw(host_rec, cmd, timeout=25)
    if not res["ok"]:
        return {"ok": False, "error": (res["stderr"] or "无法读取远程文件").strip()}
    head, _, body = res["stdout"].partition("===PIX_CONTENT===\n")
    total_lines = int(head.strip()) if head.strip().isdigit() else body.count("\n")
    return {
        "ok": True,
        "path": rp,
        "offset": start,
        "limit": count,
        "total_lines": total_lines,
        "content": body,
        "truncated": res["truncated"] or end < total_lines,
    }


def write_remote_file(
    host_id_or_ref: str,
    remote_path: str,
    content: str,
    *,
    make_parents: bool = True,
    source: str = "ui",
    project_path: str = "",
) -> dict[str, Any]:
    host_rec = store.get_host(host_id_or_ref, project_path=project_path, include_secrets=True)
    if host_rec is None:
        raise ValueError("未找到目标 SSH 主机")
    rp = str(remote_path or "").strip()
    if not rp:
        raise ValueError("远程文件路径不能为空")
    data = str(content).encode("utf-8")
    mkdir_part = "mkdir -p \"$(dirname \"$TARGET\")\" && " if make_parents else ""
    cmd = f"TARGET={_posix_path_expr(rp)}; {mkdir_part}cat > \"$TARGET.pixtmp\" && mv \"$TARGET.pixtmp\" \"$TARGET\""
    res = run_ssh_raw(host_rec, cmd, timeout=45, stdin_bytes=data)
    store.append_history(
        host_id=host_rec["id"],
        host_label=host_rec["name"],
        command=f"[write_file] {rp} ({len(data)} bytes)",
        cwd=host_rec.get("default_cwd") or "~",
        exit_code=res["exit_code"],
        duration_ms=res["duration_ms"],
        source=source,
        output_preview="OK" if res["ok"] else res["stderr"],
    )
    if not res["ok"]:
        return {"ok": False, "error": (res["stderr"] or "写入远程文件失败").strip()}
    return {"ok": True, "path": rp, "bytes": len(data)}


def _matches_exclude(rel_posix: str, name: str, excludes: tuple[str, ...]) -> bool:
    from fnmatch import fnmatch
    parts = rel_posix.split("/")
    for pat in excludes:
        if fnmatch(name, pat) or fnmatch(rel_posix, pat) or any(fnmatch(p, pat) for p in parts):
            return True
    return False


def build_project_tar_gz(
    local_dir: str | Path,
    *,
    excludes: tuple[str, ...] = DEFAULT_SYNC_EXCLUDES,
    max_file_bytes: int = 20 * 1024 * 1024,
    max_total_bytes: int = 120 * 1024 * 1024,
) -> tuple[bytes, int, int]:
    """Pack a local project folder into an in-memory POSIX `.tar.gz` respecting exclusions."""
    root = Path(local_dir).resolve()
    if not root.is_dir():
        raise ValueError(f"本地目录不存在: {local_dir}")
    buf = io.BytesIO()
    file_count = 0
    total_raw = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = Path(dirpath).relative_to(root)
            dirnames[:] = [
                d for d in dirnames
                if not _matches_exclude((rel_dir / d).as_posix(), d, excludes)
            ]
            for fn in filenames:
                rel_posix = (rel_dir / fn).as_posix()
                if _matches_exclude(rel_posix, fn, excludes):
                    continue
                full = Path(dirpath) / fn
                try:
                    st = full.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > max_file_bytes:
                    continue
                if total_raw + st.st_size > max_total_bytes:
                    raise ValueError(f"待同步代码体积超过上限 ({max_total_bytes // (1024 * 1024)} MB)，请添加排除项或同步子目录。")
                info = tarfile.TarInfo(name=rel_posix)
                info.size = st.st_size
                info.mtime = int(st.st_mtime)
                info.mode = 0o755 if full.suffix.lower() in (".sh", ".py") else 0o644
                with full.open("rb") as fh:
                    tf.addfile(info, fh)
                file_count += 1
                total_raw += st.st_size
    return buf.getvalue(), file_count, total_raw


def sync_project_to_remote(
    host_id_or_ref: str,
    local_dir: str = "",
    remote_dir: str = "",
    *,
    extra_excludes: list[str] | None = None,
    source: str = "ui",
    project_path: str = "",
) -> dict[str, Any]:
    """Stream local project files to the remote Ubuntu directory using pure-Python tar.gz over SSH."""
    host_rec = store.get_host(host_id_or_ref, project_path=project_path, include_secrets=True)
    if host_rec is None:
        raise ValueError("未找到目标 SSH 主机")
    src_dir = str(local_dir or host_rec.get("local_project") or project_path or "").strip()
    if not src_dir:
        raise ValueError("未指定本地工程目录，请先绑定本地工程或传入 local_dir。")
    dst_dir = str(remote_dir or host_rec.get("default_cwd") or "").strip()
    if not dst_dir or dst_dir == "~":
        dst_dir = f"~/{Path(src_dir).name}"
    excludes = tuple(DEFAULT_SYNC_EXCLUDES) + tuple(extra_excludes or ())
    archive, file_count, raw_bytes = build_project_tar_gz(src_dir, excludes=excludes)
    remote_cmd = f"TARGET={_posix_path_expr(dst_dir)}; mkdir -p \"$TARGET\" && tar -xzf - -C \"$TARGET\""
    res = run_ssh_raw(host_rec, remote_cmd, timeout=180, stdin_bytes=archive)
    store.append_history(
        host_id=host_rec["id"],
        host_label=host_rec["name"],
        command=f"[sync_project] {src_dir} -> {dst_dir} ({file_count} files, {len(archive)} B gz)",
        cwd=dst_dir,
        exit_code=res["exit_code"],
        duration_ms=res["duration_ms"],
        source=source,
        output_preview="OK" if res["ok"] else res["stderr"],
    )
    if not res["ok"]:
        return {"ok": False, "error": (res["stderr"] or "同步失败").strip(), "files": file_count}
    return {
        "ok": True,
        "local_dir": str(Path(src_dir).resolve()),
        "remote_dir": dst_dir,
        "files": file_count,
        "raw_bytes": raw_bytes,
        "compressed_bytes": len(archive),
        "duration_ms": res["duration_ms"],
    }


def install_ssh_key(host_id_or_ref: str) -> dict[str, Any]:
    """Ensure local `~/.ssh/id_ed25519` exists and authorize it on the remote host for passwordless login."""
    host_rec = store.get_host(host_id_or_ref, include_secrets=True)
    if host_rec is None:
        raise ValueError("未找到目标 SSH 主机")
    ssh_dir = Path.home() / ".ssh"
    ssh_dir.mkdir(parents=True, exist_ok=True)
    pub_path = ssh_dir / "id_ed25519.pub"
    priv_path = ssh_dir / "id_ed25519"
    if not pub_path.is_file():
        keygen = shutil.which("ssh-keygen") or (
            str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh-keygen.exe")
            if os.name == "nt" else ""
        )
        if not keygen or not Path(keygen).is_file():
            raise RuntimeError("未找到 ssh-keygen，无法自动生成密钥对。")
        gen = subprocess.run(
            [keygen, "-t", "ed25519", "-N", "", "-f", str(priv_path), "-C", "pix-remote-ssh"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_creation_flags(), timeout=30,
        )
        if gen.returncode != 0 or not pub_path.is_file():
            raise RuntimeError(f"生成 SSH 密钥失败: {gen.stderr.decode('utf-8', errors='replace')}")
    pub_key = pub_path.read_text(encoding="utf-8").strip()
    cmd = (
        "mkdir -p ~/.ssh && chmod 700 ~/.ssh && touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && "
        "KEY=$(cat); grep -qxF \"$KEY\" ~/.ssh/authorized_keys || printf '%s\\n' \"$KEY\" >> ~/.ssh/authorized_keys"
    )
    res = run_ssh_raw(host_rec, cmd, timeout=25, stdin_bytes=(pub_key + "\n").encode("utf-8"))
    if not res["ok"]:
        return {"ok": False, "error": (res["stderr"] or "推送公钥失败").strip()}
    store.upsert_host({"id": host_rec["id"], "host": host_rec["host"], "user": host_rec["user"],
                       "port": host_rec["port"], "auth_mode": "key", "identity_file": str(priv_path)})
    return {"ok": True, "identity_file": str(priv_path), "message": "公钥已部署，后续将自动免密登录。"}


def transfer_file(
    host_id_or_ref: str,
    direction: str,
    local_path: str,
    remote_path: str,
    *,
    source: str = "ui",
    project_path: str = "",
) -> dict[str, Any]:
    """Upload or download a single binary/text file over SSH stream."""
    host_rec = store.get_host(host_id_or_ref, project_path=project_path, include_secrets=True)
    if host_rec is None:
        raise ValueError("未找到目标 SSH 主机")
    mode = str(direction or "").strip().lower()
    lp = Path(local_path).expanduser().resolve()
    rp = str(remote_path or "").strip()
    if mode not in ("upload", "download") or not rp:
        raise ValueError("direction 必须为 upload 或 download，且 remote_path 不能为空")
    if mode == "upload":
        if not lp.is_file():
            raise ValueError(f"本地文件不存在: {lp}")
        raw = lp.read_bytes()
        cmd = f"TARGET={_posix_path_expr(rp)}; mkdir -p \"$(dirname \"$TARGET\")\" && cat > \"$TARGET\""
        res = run_ssh_raw(host_rec, cmd, timeout=180, stdin_bytes=raw)
        store.append_history(
            host_id=host_rec["id"], host_label=host_rec["name"],
            command=f"[upload] {lp} -> {rp} ({len(raw)} B)", cwd=host_rec.get("default_cwd") or "~",
            exit_code=res["exit_code"], duration_ms=res["duration_ms"], source=source,
            output_preview="OK" if res["ok"] else res["stderr"],
        )
        return {"ok": res["ok"], "direction": "upload", "local_path": str(lp), "remote_path": rp,
                "bytes": len(raw), "error": "" if res["ok"] else res["stderr"]}
    # download via raw binary subprocess
    t0 = time.monotonic()
    with ssh_auth_env(host_rec) as (env, askpass_mode):
        argv = build_ssh_argv(host_rec, f"cat {_posix_path_expr(rp)}", use_password=askpass_mode)
        proc = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, env=env, creationflags=_creation_flags())
    dur = int((time.monotonic() - t0) * 1000)
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        return {"ok": False, "direction": "download", "error": err or "下载失败"}
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_bytes(proc.stdout)
    store.append_history(
        host_id=host_rec["id"], host_label=host_rec["name"],
        command=f"[download] {rp} -> {lp} ({len(proc.stdout)} B)", cwd=host_rec.get("default_cwd") or "~",
        exit_code=0, duration_ms=dur, source=source, output_preview="OK",
    )
    return {"ok": True, "direction": "download", "local_path": str(lp), "remote_path": rp, "bytes": len(proc.stdout)}



