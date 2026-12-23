"""Headless Pix plugin command; the market manager owns all installation rules."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from collections.abc import Mapping, Sequence

EXIT_UNAVAILABLE = 3  # unresolved or unsupported by the market
EXIT_INSTALL_FAILED = 4


def _looks_like_skill_ref(ref: str) -> bool:
    """Skill sources: `github:owner/repo`, a GitHub URL, or an existing local folder."""
    low = str(ref or "").strip().lower()
    if low.startswith(("github:", "gh:", "file://", "https://github.com/", "http://github.com/",
                       "https://www.github.com/")):
        return True
    raw = str(ref or "").strip()
    try:
        if Path(raw).expanduser().is_dir():
            return True
    except OSError:
        return False
    return bool(re.match(r"^[A-Za-z]:[\\/]", raw) or raw.startswith(("/", "\\")))


def _options(parser: argparse.ArgumentParser, *, leaf: bool = False) -> None:
    # Permit options before or after `add` without leaf defaults masking the former.
    default = argparse.SUPPRESS if leaf else None
    parser.add_argument("--profile", default=default, help="DSH source label only")
    parser.add_argument("--offline", action="store_true", default=default,
                        help="disable online package lookup (does not imply --plan)")
    parser.add_argument("--plan", action="store_true", default=default,
                        help="preflight only; never install")
    parser.add_argument("--json", action="store_true", default=default,
                        help="emit a JSON result")
    # Skill imports only (accepted on both sides of `add`)
    parser.add_argument("--overwrite", action="store_true", default=default,
                        help="replace an existing skill with the same name")
    parser.add_argument("--with-deps", action="store_true", default=default,
                        help="run npm install inside an imported skill that ships Node scripts")


def _arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pix", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    plugin = commands.add_parser("plugin", help="manage Pix-local plugins", allow_abbrev=False)
    _options(plugin)
    actions = plugin.add_subparsers(dest="action", required=True)
    add = actions.add_parser(
        "add", help="adapt and install a DSH plugin in Pix", allow_abbrev=False,
        epilog="Exit codes: 0 success (or successful --plan), 2 invalid input, "
               "3 unresolved/unsupported, 4 installation failure.",
    )
    _options(add, leaf=True)
    add.add_argument("reference", metavar="PACKAGE[@VERSION] | PATH | github:owner/repo")
    return parser


def _report(args: argparse.Namespace, *, status: str, code: int, **fields: object) -> int:
    result = {"target": "pix-local", "mode": "plan" if args.plan else "install", "status": status,
              "installed": code == 0 and status == "installed", **fields}
    if args.json:
        print(json.dumps(result))
        return code

    label = f"{result['package_name']}"
    if result.get("version"):
        label += f"@{result['version']}"
    if result.get("profile"):
        label += f" (source profile: {result['profile']})"
    message = result.get("message")
    lines = [f"pix-local: {label}: {status}" + (f" - {message}" if message else "")]
    if result.get("bundle_patch"):
        lines.append(f"Declared: patch={result['bundle_patch']}, host={result['host_entry'] or '-'}, "
                     f"client={result['client_entry'] or '-'}")
        lines.append("Dependencies: " + (", ".join(result["dependencies"]) or "-"))
    lines.extend(f"Limitation: {limitation}" for limitation in result.get("limitations") or ())
    # A redirected Windows console may use a legacy encoding that cannot represent
    # all manager messages. Don't turn a completed transaction into an output error.
    for line in lines:
        printable = "".join(c if c.isprintable() else " " for c in line)
        encoding = getattr(sys.stdout, "encoding", None)
        print(printable.encode(encoding, "backslashreplace").decode(encoding) if encoding else printable)
    return code


def _npm_plan(args: argparse.Namespace, parsed, fields: dict, *, use_sidecar: bool) -> int:
    from http.client import HTTPException
    from urllib.error import HTTPError
    import dsh_market_discovery as discovery

    def unavailable(status: str, message: str) -> int:
        return _report(args, status=status, code=EXIT_UNAVAILABLE, message=message, **fields)

    if args.offline:
        return unavailable("unresolved", "--offline：未查询 npm 元数据，无法确认可安装性。")
    try:
        if parsed.package_name == discovery.COMMUNITY_MARKET:
            plan = discovery.market_client_plan(parsed.version)
            ref = discovery.DshPluginRef(parsed.package_name, plan['version'], parsed.profile)
            manifest = discovery.fetch_npm_manifest(ref)
            fields.update(discovery.npm_preflight(ref, manifest))
            fields.update(plan)
        else:
            manifest = discovery.fetch_npm_manifest(parsed)
            fields.update(discovery.npm_preflight(parsed, manifest))
    except HTTPError as exc:
        if exc.code == 404:
            message = "npm HTTP 404：未找到指定的包或版本。"
            if parsed.package_name == discovery.LEGACY_MARKET:
                message += f" 社区市场：{discovery.COMMUNITY_MARKET}；官方市场：{discovery.OFFICIAL_MARKET}。"
            return unavailable("not_found", message)
        return unavailable("unresolved", f"npm HTTP {exc.code}：无法查询元数据。")
    except (OSError, HTTPException) as exc:
        return unavailable("unresolved", f"npm 元数据查询失败：{exc}")
    except ValueError as exc:
        return unavailable("unsupported", str(exc))

    if not use_sidecar:
        return unavailable("unsupported", "此 profile 需要市场适配，无法仅凭 npm 元数据确认可安装性。")
    if parsed.package_name == discovery.OFFICIAL_MARKET:
        return unavailable("unsupported", "官方市场依赖动态配置和未适配的管理服务，请改选社区版。")
    # Mirror dsh_sidecar's npm spec length limits without importing the runtime or config store.
    if len(parsed.package_name.rsplit("/", 1)[-1]) > 121 or len(fields["version"]) > 64:
        return unavailable("unsupported", "包名或版本超出 Pix Sidecar 安装限制。")
    return _report(args, status="ready", code=0, message="仅通过静态安装预检，未安装，不保证可运行。", **fields)


def run_plugin_command(argv: Sequence[str]) -> int:
    """Run `plugin add`; argparse usage errors exit 2, never start the GUI."""
    parser = _arguments()
    args = parser.parse_args(argv)
    from dsh_market_discovery import parse_dsh_plugin_ref

    reference = args.reference
    # Discovery also accepts a whole pasted command. Here argparse has already
    # split the command, so neither field may introduce extra tokens.
    if not reference or any(c.isspace() for c in reference):
        parser.error("Expected a single npm package reference")
    raw_ref = reference
    if args.profile is not None:
        if not args.profile or any(c.isspace() for c in args.profile):
            parser.error("Invalid DSH profile name")
        reference = f"pix plugin --profile {args.profile} add {reference}"

    # Agent Skills (SKILL.md bundles such as `github:alchaincyf/huashu-design` or a local folder)
    # are installed into ~/.agents/skills, which Pix already discovers at runtime.
    if _looks_like_skill_ref(raw_ref):
        try:
            import skill_import

            if args.plan:
                parsed_ref = skill_import.parse_skill_ref(raw_ref)
                kind = "GitHub 仓库" if parsed_ref.kind == "github" else "本地目录"
                return _report(args, status="ready", code=0, message=f"将作为 Pix 技能导入（{kind}）",
                               package_name=raw_ref, version="", profile=args.profile)
            res = skill_import.import_skill(
                raw_ref,
                overwrite=bool(getattr(args, "overwrite", False)),
                with_deps=bool(getattr(args, "with_deps", False)),
            )
            return _report(args, status="installed", code=0,
                           message=(f"已作为 Pix 技能导入 {res['name']}（{res['files']} 个文件，无需重启），"
                                    f"输入 /{res['name']} 或在技能面板启用"),
                           package_name=raw_ref,
                           version=str(res.get("record", {}).get("version") or ""),
                           profile=args.profile)
        except Exception as exc:  # noqa: BLE001 — CLI reports failures as data, not tracebacks
            return _report(args, status="install_failed", code=EXIT_INSTALL_FAILED, message=str(exc),
                           package_name=raw_ref, version="", profile=args.profile)

    try:
        parsed = parse_dsh_plugin_ref(reference)
    except ValueError as exc:
        parser.error(str(exc))

    fields = {"package_name": parsed.package_name, "version": parsed.version, "profile": parsed.profile}
    use_sidecar = parsed.profile in (None, "web") or not parsed.package_name.startswith("@deepseek-ai/dsh-context")
    if args.plan:
        return _npm_plan(args, parsed, fields, use_sidecar=use_sidecar)
    if not args.offline and use_sidecar:
        try:
            import dsh_sidecar
            res = dsh_sidecar.install_npm_package(
                parsed.package_name,
                version=parsed.version or "",
                profile=parsed.profile or "web",
            )
            fields["version"] = res.get("version") or fields["version"]
            return _report(args, status="installed", code=0, message=res.get("message") or "installed", **fields)
        except Exception as exc:
            return _report(args, status="install_failed", code=EXIT_INSTALL_FAILED, message=str(exc), **fields)
    try:
        from plugin_market import get_market_manager

        manager = get_market_manager()
        prepare = getattr(manager, "prepare_dsh_install", None)
        commit = getattr(manager, "commit_dsh_install", None)
        if not callable(prepare) or not callable(commit):
            raise RuntimeError("Shared DSH install transaction is unavailable in this build")
        plan = prepare(reference, allow_online=not args.offline)
        if not isinstance(plan, Mapping) or not isinstance(plan.get("status"), str):
            raise ValueError("Invalid market preflight result")
        status = plan["status"]
        token = plan.get("token")
        fields["limitations"] = plan.get("limitations") or []
        message = plan.get("message")
        if status in {"unresolved", "not_found", "unsupported"}:
            code = EXIT_UNAVAILABLE
        elif status != "ready":
            # Match the UI: only a ready plan can authorize a commit.
            message = message or f"Market preflight did not authorize installation ({status})"
            status, code = "install_failed", EXIT_INSTALL_FAILED
        elif not isinstance(token, str) or not token:
            raise ValueError("Market preflight did not return an install token")
        else:
            result = commit(token)
            if not isinstance(result, Mapping):
                raise ValueError("No installed state was confirmed")
            message = result.get("message")
            if result.get("installed") is True and result.get("ok") is not False:
                fields["version"] = result.get("version") or fields["version"]
                status, code = "installed", 0
            else:
                status, code = "install_failed", EXIT_INSTALL_FAILED
                message = message or "No installed state was confirmed"
    except Exception as exc:
        # Backend failures belong to the CLI install-failure result, not a traceback.
        status, code, message = "install_failed", EXIT_INSTALL_FAILED, str(exc) or type(exc).__name__
    return _report(args, status=status, code=code, message=message, **fields)


if __name__ == "__main__":
    sys.exit(run_plugin_command(sys.argv[1:]))
