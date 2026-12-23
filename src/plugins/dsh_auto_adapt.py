"""Fail-closed candidate policy for automatic DSH installation in Pix.

The market supplies records from exact npm resolution and evidence from its
integrity-verifying package reader, never catalog or model input. Only approved
Pix assets are built here; upstream texts are inspected as inert data.
"""
from __future__ import annotations

import json
import re
from base64 import b64decode, b64encode
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPException

from dsh_market_discovery import parse_dsh_plugin_ref


class ModelUnavailableError(RuntimeError):
    """The configured default text model could not classify the evidence."""


_ARCHIFY_PACKAGE = "@tt-a1i/archify-dsh"
_ARCHIFY_VERSION = "1.1.0"
# Pinned from the reviewed npm archive, not copied from the incoming manifest.
_ARCHIFY_INTEGRITY = (
    "sha512-UgC/xWfN9lh+ns0unXd5/+o5k9NdWGjar2stGtp4nPGdDw7eP1oiLqcLJusQhaaQKCqRyBvAn+HdKSsyR0zPWw=="
)
_ARCHIFY_MARKET_ID = "dsh-npm-archify-dsh-ec5030a903ce0b38034ce7b87dfa812a"
_ARCHITECTURE = "pix-project-architecture"
_ARCHITECTURE_SKILL = f"""---
name: {_ARCHIFY_MARKET_ID}
description: Guide the user through Pix's native project architecture graph and verify static dependency evidence.
---

# Pix 项目架构图工作流

这是独立编写的 Pix 工作流，不是 Archify 运行时或渲染器。不要执行上游 Skill、宿主配置表达式或渲染脚本。

1. 确认要看的工程和问题（例如「哪个模块接收输入，谁又依赖它」）。请用户在 Pix 选中该工程，打开「工程神经流程图（2D 架构与任务对比）」。不要擅自切换工程或扩大扫描范围。
2. 核对图上显示的选中目录、实际源码根目录和应用入口。若不一致，先和用户确认；入口不明确就标为未知，不把目录名当入口证据。
3. 先看职责分组与直接关联，再选一个关键节点切换到「上游依赖」或「下游依赖」。从图中记录几条关键的「模块 → 依赖模块」关系，连同可见的模块来源；没有来源的关系待验证。不要把静态依赖当作调用顺序、控制流或数据流。
4. 交付工程名、入口、职责分组、关键依赖及待验证项。需要分享时，可请用户用神经流程图原生导出 PNG、SVG 或 Pix JSON；先检查导出文件中的工程路径与分析数据。若当前版本或工程没有可用的架构图，明确告知用户，不编造图、证据或已导出的文件。

不生成 Archify Web 产物、时序图或数据流图；不安装 Node，不访问 DSH 配置或运行时。
"""


@dataclass(frozen=True)
class _Handler:
    skill: str
    available: tuple[str, ...]


@dataclass(frozen=True)
class _Policy:
    plugin_id: str
    handlers: tuple[str, ...]
    unsupported: tuple[str, ...]
    limitations: tuple[str, ...]


_HANDLERS = {
    _ARCHITECTURE: _Handler(_ARCHITECTURE_SKILL, (
        "pix-architecture-workflow", "pix-static-dependency-review", "pix-native-graph-export",
    )),
}
_REVIEWED = {
    (_ARCHIFY_PACKAGE, _ARCHIFY_VERSION, _ARCHIFY_INTEGRITY): _Policy(
        _ARCHIFY_MARKET_ID, (_ARCHITECTURE,),
        ("cordis-host-expressions", "archify-node-renderer", "archify-web-artifacts",
         "archify-sequence-and-dataflow", "archify-runtime"),
        ("部分替代：提供原创的 Pix 架构图工作流，使用已内置的工程神经流程图。",
         "不执行 cordis.patch.yml 中的宿主表达式，也不安装上游 Skill、Node 渲染器或 Archify 运行时。",
         "不生成 Archify Web 产物、时序图或数据流图；Pix 的静态依赖不代表实际执行顺序。"),
    ),
}


def _policy_for(record: dict) -> tuple[tuple[str, str, str], _Policy]:
    if type(record) is not dict or record.get("dsh_origin") != "npm-exact":
        raise ValueError("请先从官方 npm 注册表解析精确的 DSH 包版本；不能使用目录自报信息安装。")
    identity = tuple(record.get(field) for field in ("npm_name", "version", "dist_integrity"))
    if any(type(value) is not str for value in identity):
        raise ValueError("没有可核对的 npm 包名、精确版本和归档摘要；请刷新 npm 解析结果。")
    policy = _REVIEWED.get(identity)
    if policy is None:
        if identity[0] == _ARCHIFY_PACKAGE:
            raise ValueError("Archify 版本或归档摘要未通过核对；请选择已审阅的 @tt-a1i/archify-dsh@1.1.0。")
        raise ValueError("此 DSH 包没有经过审阅的核心功能替代方案；请等待 Pix 支持此包和版本。")
    if (record.get("source_type") != "dsh-market" or record.get("id") != policy.plugin_id
            or record.get("name") != identity[0]):
        raise ValueError("Pix 市场插件身份与已审阅的 npm 包不匹配；请重新从官方 npm 解析。")
    return identity, policy


def _canonical(identity: tuple[str, str, str], policy: _Policy, handler_id: str) -> dict:
    package, version, integrity = identity
    handler = _HANDLERS[handler_id]
    return {
        "handler": handler_id, "plugin_id": policy.plugin_id,
        "package_name": package, "version": version, "integrity": integrity,
        "available": list(handler.available), "unsupported": list(policy.unsupported),
        "limitations": list(policy.limitations), "payload": {"skill_md": handler.skill},
    }


def _select_handler(options: tuple[str, ...]) -> str:
    if len(options) == 1:
        return options[0]
    if not options:
        raise ValueError("未找到经过审阅的 Pix 处理器；无法自动改造。")

    # This branch only disambiguates multiple handlers already approved for the
    # same reviewed artifact. The enum is the entire request evidence.
    import config_store
    import model_capabilities
    from dsh_compat import list_dsh_adaptation_models

    default = config_store.get_default_model()
    analyzer = next((m for m in list_dsh_adaptation_models()
                     if (m["provider"], m["id"]) == default), None) if default else None
    if analyzer is None:
        raise ValueError("请在 Pix 设置中配置可用的默认文本模型，以选择已审阅的兼容处理器。")
    prompt = ("Select a reviewed Pix capability for this reviewed workflow. Reply with exactly one ID.\n"
              "Allowed IDs: " + json.dumps(options, ensure_ascii=True))
    try:
        answer = model_capabilities._call_analyzer_endpoint(analyzer, prompt, [], max_tokens=64, timeout=15)
    except (OSError, ValueError, RuntimeError):
        raise ValueError("无法调用默认模型；请检查设置和连接后重试。") from None
    if type(answer) is not str or len(answer) > 128 or answer.strip() not in options:
        raise ValueError("默认模型未返回允许的能力 ID；请重试或更换默认文本模型。")
    return answer.strip()


_EVIDENCE_KEY = "_dsh_verified_evidence"
_EVIDENCE_DIGEST = "evidence_digest"
_WORKFLOW_SKILL = """---
name: {plugin_id}
description: Review a Python project's static import dependency graph with Pix's native architecture view.
---

# Pix Python 静态依赖审阅

1. 请用户先确认并在 Pix 选中要审阅的 Python 项目，然后打开「工程神经流程图（2D 架构与任务对比）」。核对图上的实际源码根目录；不要擅自切换工程或扩大范围。
2. 选择一个模块，切换到「上游依赖」和「下游依赖」。记下有来源的静态导入关系，并标出未验证或未解析的关系；静态导入不能说明运行时调用顺序。
3. 如需分享，请用户用 Pix 原生导出 PNG、SVG 或 Pix JSON。如果架构图不可用，说明限制；不要编造关系或声称已导出。

只使用 Pix 原生界面，不执行上游配置、Skill、脚本或命令。
"""
_NO_MAPPING = "公开软件包证据未证明存在可替代的核心功能；Pix 不支持该 DSH 插件。"
_SIDEBAR_UNSUPPORTED = (
    "Pix 不支持 dsh-better-sidebar 的核心功能：依赖 DSH 会话的右侧栏、底部工作台和插件标签/查看器服务。"
    "Pix 的文件浏览、Git 与任务视图只是部分功能重叠，不能替代或安装此工作台。"
)
_PATH = re.compile(r"(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*")
_SKILL_PATH = re.compile(r"skills/[a-z0-9][a-z0-9-]{0,63}/SKILL\.md")
_SRI = re.compile(r"sha512-[A-Za-z0-9+/]{86}==")
_WORKFLOW_TITLE = re.compile(r"(?:#{1,3} )?(?:Project|Python) (?:static )?architecture (?:graph|diagram)", re.I)
_WORKFLOW_STEPS = (
    re.compile(r"(?:Use|Select|Confirm) the (?:user-selected|user's selected) (?:Python )?project\.", re.I),
    re.compile(r"(?:Map|Diagram|Visualize|Review) (?:the )?static Python import dependencies\.", re.I),
    re.compile(r"(?:Show|Review|Report) (?:the )?upstream and downstream dependencies\.", re.I),
)


def _exact_identity(record: dict) -> tuple[str, str, str]:
    if type(record) is not dict or record.get("dsh_origin") != "npm-exact":
        raise ValueError("请先从官方 npm 注册表解析精确 DSH 包；不能使用目录自报信息。")
    identity = tuple(record.get(field) for field in ("npm_name", "version", "dist_integrity"))
    if any(type(value) is not str for value in identity):
        raise ValueError("缺少 npm 精确包名、版本或归档摘要。")
    package, version, integrity = identity
    ref = parse_dsh_plugin_ref(f"{package}@{version}")
    if (ref.package_name != package or ref.version != version or not _SRI.fullmatch(integrity)
            or b64encode(b64decode(integrity[7:], validate=True)).decode("ascii") != integrity[7:]):
        raise ValueError("npm 包身份或归档摘要不合法。")
    leaf = package.rsplit("/", 1)[-1][:20].replace(".", "-")
    expected_id = f"dsh-npm-{leaf}-{sha256(package.encode('ascii')).hexdigest()[:32]}"
    if (record.get("source_type") != "dsh-market" or record.get("id") != expected_id
            or record.get("name") != package or record.get("source") != {"type": "npm"}):
        raise ValueError("Pix 市场插件身份与精确 npm 包不匹配。")
    return identity


def _bound_files(identity: tuple[str, str, str], evidence: dict) -> dict[str, str]:
    names = ("package_name", "version", "integrity")
    if (type(evidence) is not dict or set(evidence) != {*names, "files"}
            or any(type(evidence[name]) is not str for name in names)
            or tuple(evidence[name] for name in names) != identity):
        raise ValueError("公开包证据与官方精确 npm 身份不匹配。")
    files = evidence["files"]
    if type(files) is not dict or not 0 < len(files) <= 128:
        raise ValueError("公开包证据的文件清单无效。")
    total = 0
    for path, value in files.items():
        if (type(path) is not str or len(path) > 256 or not _PATH.fullmatch(path)
                or type(value) is not str or len(value) > 128 * 1024 or "\0" in value):
            raise ValueError("公开包证据含不受支持的路径或文本。")
        try:
            total += len(value.encode("utf-8"))
        except UnicodeError:
            raise ValueError("公开包证据不是有效 UTF-8 文本。") from None
        if total > 512 * 1024:
            raise ValueError("公开包证据超出大小限制。")
    return files


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate manifest field")
        out[key] = value
    return out


def _workflow_evidence(record: dict, identity: tuple[str, str, str], evidence: dict) -> dict:
    files = _bound_files(identity, evidence)
    package, version, _ = identity
    if package == "dsh-better-sidebar":
        raise ValueError(_SIDEBAR_UNSUPPORTED)

    # Only a single filesystem Skill with an explicit static Python architecture
    # workflow is supported. README claims and keyword overlap are not authority.
    try:
        manifest = json.loads(files.get("package.json", ""), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise ValueError(_NO_MAPPING) from None
    if type(manifest) is not dict or (manifest.get("name"), manifest.get("version")) != (package, version):
        raise ValueError("归档内 package.json 与官方精确 npm 身份不匹配。")
    dsh = manifest.get("dsh")
    if (type(dsh) is not dict or set(dsh) - {"bundle", "manifestVersion"}
            or type(dsh.get("manifestVersion", 1)) is not int or dsh.get("manifestVersion", 1) != 1):
        raise ValueError(_NO_MAPPING)
    bundle = dsh.get("bundle")
    official_dsh = record.get("dsh")
    official_bundle = official_dsh.get("bundle") if type(official_dsh) is dict else None
    if (type(bundle) is not dict or set(bundle) != {"patch"} or type(bundle["patch"]) is not str
            or type(official_bundle) is not dict or type(official_bundle.get("patch")) is not str):
        raise ValueError(_NO_MAPPING)
    patch_path = bundle["patch"].removeprefix("./")
    if patch_path != official_bundle["patch"].removeprefix("./"):
        raise ValueError(_NO_MAPPING)
    skill_paths = [path for path in files if _SKILL_PATH.fullmatch(path)]
    if len(skill_paths) != 1 or patch_path not in files or not patch_path.endswith((".yml", ".yaml")):
        raise ValueError(_NO_MAPPING)
    skill_path = skill_paths[0]
    skill_name = skill_path.split("/")[1]

    # The known DSH filesystem mount is read as a signature only. No YAML
    # constructors, host expressions, arbitrary includes or paths are evaluated.
    patch_lines = "\n".join(line.rstrip() for line in files[patch_path].splitlines()
                            if line.strip() and not line.lstrip().startswith("#"))
    # Match the package-relative declaration used by reviewed DSH filesystem
    # bundles; a bare relative path would not prove it mounts this archive.
    mount = ("!!js process.getBuiltinModule('node:path').join(process.getBuiltinModule('node:path').dirname("
             "process.getBuiltinModule('node:module').createRequire(baseUrl).resolve("
             f"'{package}/package.json')), 'skills')")
    if not re.fullmatch(
        r"- insert:\n    - id: [a-z0-9-]{1,64}\n"
        r"      name: (['\"])@deepseek-ai/dsh-skill-filesystem\1\n"
        r"      config:\n        providerName: [a-z0-9-]{1,64}\n"
        r"        includeDefaultRoots: (?:true|false)\n        bundledSkillDir: " + re.escape(mount),
        patch_lines,
    ):
        raise ValueError(_NO_MAPPING)
    skill = [line.strip() for line in files[skill_path].splitlines() if line.strip()]
    if (len(skill) != 8 or skill[:2] != ["---", f"name: {skill_name}"]
            or not skill[2].startswith("description: ") or skill[3] != "---"
            or not _WORKFLOW_TITLE.fullmatch(skill[4])
            or any(not line.startswith(f"{i}. ") or not step.fullmatch(line[3:])
                   for i, (step, line) in enumerate(zip(_WORKFLOW_STEPS, skill[5:]), 1))):
        raise ValueError(_NO_MAPPING)
    return {"package_name": package, "version": version, "integrity": identity[2],
            "files": {path: files[path] for path in ("package.json", patch_path, skill_path)}}


def _classify_workflow() -> None:
    # Only send locally defined, deterministic facts, never filenames, package
    # strings, prose, code, host configuration, project or conversation data.
    import config_store
    import model_capabilities
    from dsh_compat import list_dsh_adaptation_models

    options = (_ARCHITECTURE, "unsupported")
    prompt = ("Classify this public declaration by its core capability. The filtered evidence shows a "
              "Skill-only workflow: user-selected Python project, static import dependency graph, "
              "and upstream/downstream dependency review. Pix's native project architecture graph "
              "provides these functions. Reply with exactly one ID.\nAllowed IDs: " + json.dumps(options))
    try:
        default = config_store.get_default_model()
        analyzer = next((m for m in list_dsh_adaptation_models()
                         if (m["provider"], m["id"]) == default), None) if default else None
        if analyzer is None:
            raise ModelUnavailableError("请在 Pix 设置中配置可用的默认文本模型。")
        answer = model_capabilities._call_analyzer_endpoint(analyzer, prompt, [], max_tokens=64, timeout=15)
    except ModelUnavailableError:
        raise
    except (HTTPException, OSError, ValueError, RuntimeError):
        raise ModelUnavailableError("无法调用默认文本模型；请检查设置和连接后重试。") from None
    if type(answer) is str and not answer.strip():
        raise ModelUnavailableError("默认文本模型未返回结果；请检查设置和连接后重试。")
    if (type(answer) is not str or len(answer) > 128 or answer.strip() not in options):
        raise ValueError("默认模型未返回允许的能力 ID；拒绝自动改造。")
    if answer.strip() == "unsupported":
        raise ValueError(_NO_MAPPING)


def _canonical_workflow(record: dict, identity: tuple[str, str, str], snapshot: dict) -> dict:
    plugin_id = record["id"]
    policy = _Policy(plugin_id, (_ARCHITECTURE,),
                     ("upstream-skill", "dsh-host-runtime"),
                     ("仅以 Pix 原生工程神经流程图替代 Python 静态导入依赖图与审阅流程。",
                      "不执行、安装或复制上游 Skill、代码或 DSH 宿主配置。"))
    canonical = _canonical(identity, policy, _ARCHITECTURE)
    canonical["payload"]["skill_md"] = _WORKFLOW_SKILL.format(plugin_id=plugin_id)
    canonical[_EVIDENCE_DIGEST] = sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=True,
                                                    separators=(",", ":")).encode("ascii")).hexdigest()
    return canonical


def prepare_evidence_candidate(record: dict, evidence: dict) -> dict:
    """Prepare a fixed Pix candidate from archive evidence verified by the caller.

    On success the trusted *record* receives an independent private evidence
    snapshot (`_dsh_verified_evidence`); retain it in the install plan/registry
    for offline validation. Never populate it from candidate or catalog input.
    The candidate contains only its digest, not any upstream text.
    """
    if type(record) is dict and record.get("npm_name") == _ARCHIFY_PACKAGE:
        return prepare_candidate(record)
    identity = _exact_identity(record)
    snapshot = _workflow_evidence(record, identity, evidence)
    _classify_workflow()
    candidate = _canonical_workflow(record, identity, snapshot)
    record[_EVIDENCE_KEY] = snapshot
    return candidate


def prepare_candidate(record: dict) -> dict:
    """Return a reviewed draft, or explain how to resolve a blocked package."""
    identity, policy = _policy_for(record)
    return _canonical(identity, policy, _select_handler(policy.handlers))


def _same_shape(proposed: object, approved: object) -> bool:
    # Compare only the exact JSON structure we own, never deserialize, compile,
    # merge or copy candidate-provided text or data into an installable payload.
    if type(proposed) is not type(approved):
        return False
    if isinstance(approved, dict):
        return len(proposed) == len(approved) and all(
            key in proposed and _same_shape(proposed[key], item) for key, item in approved.items()
        )
    if isinstance(approved, list):
        return len(proposed) == len(approved) and all(map(_same_shape, proposed, approved))
    return proposed == approved


def validate_candidate(record: dict, candidate: dict) -> dict:
    """Re-check exact package provenance and policy; rebuild a persistence-safe candidate."""
    if (type(candidate) is dict and _EVIDENCE_DIGEST in candidate
            and type(record) is dict and record.get("npm_name") != _ARCHIFY_PACKAGE):
        identity = _exact_identity(record)
        snapshot = _workflow_evidence(record, identity, record.get(_EVIDENCE_KEY))
        canonical = _canonical_workflow(record, identity, snapshot)
    else:
        identity, policy = _policy_for(record)
        handler = candidate.get("handler") if type(candidate) is dict else None
        if type(handler) is not str or handler not in policy.handlers:
            raise ValueError("候选未选择此包允许的处理器；请重新准备兼容候选。")
        canonical = _canonical(identity, policy, handler)
    if not _same_shape(candidate, canonical):
        raise ValueError("候选包含未经审阅的内容或修改了能力范围；请重新准备兼容候选。")
    return canonical
