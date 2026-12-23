---
name: remote-ssh
description: Connect to remote Ubuntu/Linux machines via SSH (e.g. `ssh root@192.168.0.101`), inspect remote development status (OS/CPU/RAM/Disk/GPU/Git/processes/toolchain), sync local projects, edit remote files, and run remote Ubuntu builds/tests/debugging via Pix's native `pix-ssh` MCP tools.
---

# Remote SSH Ubuntu Development (`pix-ssh`)

Use Pix's native `pix-ssh` MCP tools whenever the user wants to connect to a remote Linux/Ubuntu PC, check remote development progress, sync code from a local Windows project (such as `sensor_plus`), run remote builds/tests/ROS/CUDA/Docker commands, or inspect/edit remote files.

## Recommended Workflow

1. **Discover or Register Target Host**:
   - Call `ssh_list_hosts` first to see already configured hosts, default host, and local-project bindings.
   - If the user provides a new target like `ssh root@192.168.0.101`, call `ssh_add_or_connect_host` with `spec="ssh root@192.168.0.101"` (and optionally `local_project`, `default_cwd`, `inspect=true`).
2. **Understand Ubuntu Dev State in One Shot**:
   - Call `ssh_inspect_dev_env` to retrieve OS/kernel, CPU/load, memory, disk, NVIDIA GPU (`nvidia-smi`), installed dev toolchains (`python3`, `gcc`, `cmake`, `git`, `docker`, `ros2`, `node`), workspace Git branch/dirty count/recent commits, active dev processes, `tmux` sessions, and listening ports.
   - Also check `ssh_command_history` if the user ran manual commands in Pix's SSH terminal and wants you to follow up.
3. **Sync, Edit, Build & Debug**:
   - Use `ssh_sync_project` to push local project code to the remote Ubuntu directory cleanly via streaming `tar.gz` over SSH (no `rsync` needed; automatically excludes `.git`, `.venv`, `__pycache__`, `node_modules`, `Build`, `*.exe`).
   - Use `ssh_list_dir`, `ssh_read_file`, and `ssh_write_file` for clean remote file browsing and atomic edits.
   - Use `ssh_exec` for remote compilation (`cmake`, `make`, `colcon build`, `pytest`, `python3`, `docker compose`, `systemctl status`, `journalctl`). Keep long builds bounded with an explicit `timeout`.
   - Use `ssh_transfer_file` to upload or download binary artifacts (e.g. Linux `.so`, `.bin`, logs, packages).

## Safety Rules

- Never ask the user to paste plaintext passwords into chat if SSH keys or Pix's Remote SSH UI (DPAPI-protected storage) can be used instead.
- High-risk destructive commands (`rm -rf /`, disk formatting, reboot/shutdown) are blocked by default unless explicitly confirmed by the user (`confirm_dangerous=true`).
- Report remote host, remote `cwd`, exit code, and concise actionable summaries after every remote build/test run.
