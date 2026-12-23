"""Composer `+` menu context (model capabilities & skills) and prompt directives ($goal / $plan / /skill:).

Qt-free port of Pix desktop's `ComposerAddPopup`, `discover_local_skills`,
`_split_mode_prefix`, `_expand_skill_shorthands`, and mode-wrapped skill injection.
"""
from __future__ import annotations

import asyncio
import base64
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any

from aiohttp import web

import config_store
from i18n import L
import model_capabilities

_NO_STORE = {"Cache-Control": "no-store"}
_SKILLS_CACHE_TTL_S = 8.0
_DISCOVERED_SKILLS_CACHE: tuple[tuple[str, str], float, list[dict[str, str]]] | None = None

FEATURED_SKILLS: tuple[dict[str, str], ...] = (
    {
        "name": "computer-use",
        "title": "Computer Use",
        "description": "Control Windows desktop apps and UI",
        "icon": "monitor",
    },
    {
        "name": "documents",
        "title": "Documents",
        "description": "Create and edit documents",
        "icon": "file-text",
    },
    {
        "name": "pdf",
        "title": "PDF",
        "description": "Read, create, and verify PDFs",
        "icon": "file-text",
    },
    {
        "name": "spreadsheets",
        "title": "Spreadsheets",
        "description": "Create and edit spreadsheets",
        "icon": "file-spreadsheet",
    },
    {
        "name": "presentations",
        "title": "Presentations",
        "description": "Create and edit presentations",
        "icon": "presentation",
    },
    {
        "name": "visualize",
        "title": "Visualize",
        "description": "Create visualizations and interactive tools",
        "icon": "bar-chart",
    },
    {
        "name": "imagegen",
        "title": "ImageGen",
        "description": "Generate or edit raster images",
        "icon": "palette",
    },
)


def _parse_skill_frontmatter(md_file: Path) -> tuple[str, str] | None:
    """Parse SKILL.md YAML frontmatter (supports multi-line indented descriptions)."""
    try:
        raw = md_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if not raw.startswith("---"):
        return None
    end = raw.find("\n---", 3)
    if end == -1:
        return None
    fm_lines = raw[3:end].splitlines()
    name = ""
    desc_parts: list[str] = []
    in_desc = False
    for line in fm_lines:
        if in_desc:
            if line.startswith((" ", "\t")):
                desc_parts.append(line.strip())
                continue
            in_desc = False
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k_clean = k.strip().lower()
        v_clean = v.strip().strip("'\"")
        if k_clean == "name":
            name = v_clean
        elif k_clean == "description":
            if v_clean and v_clean not in ("|", ">", "|-", ">-"):
                desc_parts = [v_clean]
            else:
                desc_parts = []
                in_desc = True
    if not name:
        name = md_file.parent.name
    desc = " ".join(desc_parts).strip()
    return (name, desc) if desc else None


def _skill_sort_group(name: str, file_path: str) -> tuple[int, str]:
    p_norm = file_path.replace("\\", "/").lower()
    if "/.codex/skills/.system/" in p_norm:
        return (0, name.lower())
    return (1, name.lower())


def discover_local_skills(*, use_cache: bool = True) -> list[dict[str, str]]:
    """Scan local skill directories in Codex order without Qt dependencies."""
    global _DISCOVERED_SKILLS_CACHE
    scope_key = (str(config_store.PI_AGENT_DIR), str(Path.home()))
    now_mono = time.monotonic()
    if (
        use_cache
        and _DISCOVERED_SKILLS_CACHE is not None
        and _DISCOVERED_SKILLS_CACHE[0] == scope_key
        and (now_mono - _DISCOVERED_SKILLS_CACHE[1]) < _SKILLS_CACHE_TTL_S
    ):
        return [dict(item) for item in _DISCOVERED_SKILLS_CACHE[2]]

    settings = config_store.read_settings()
    raw_entries = [str(x) for x in (settings.get("skills") or []) if x]
    disabled_norms = {
        os.path.normcase(os.path.normpath(x[1:]))
        for x in raw_entries
        if x.startswith("-")
    }
    home = Path.home()
    search_roots: list[Path] = [
        home / ".codex" / "skills" / ".system",
        home / ".codex" / "skills",
        home / ".agents" / "skills",
        Path(config_store.PI_AGENT_DIR) / "skills",
    ]
    for entry in raw_entries:
        if not entry.startswith(("-", "+", "!")):
            p = Path(entry)
            if p.exists():
                search_roots.append(p)

    seen_names: set[str] = set()
    skills: list[dict[str, str]] = []
    for root in search_roots:
        if not root.exists():
            continue
        for dirpath, _, filenames in os.walk(str(root)):
            if "SKILL.md" not in filenames:
                continue
            sk_file = Path(dirpath) / "SKILL.md"
            norm_f = os.path.normcase(os.path.normpath(str(sk_file)))
            norm_p = os.path.normcase(os.path.normpath(str(sk_file.parent)))
            if norm_f in disabled_norms or norm_p in disabled_norms:
                continue
            if sk_file.parent.name == "review-agent":
                continue
            parsed = _parse_skill_frontmatter(sk_file)
            if not parsed:
                continue
            name, desc = parsed
            key = name.lower()
            if key in seen_names:
                continue
            seen_names.add(key)
            skills.append({
                "name": name,
                "cmd": f"skill:{name}",
                "description": desc,
                "path": str(sk_file),
                "source": "skill",
            })

    skills.sort(key=lambda x: _skill_sort_group(x["name"], x.get("path", "")))
    _DISCOVERED_SKILLS_CACHE = (scope_key, now_mono, skills)
    return [dict(item) for item in skills]


def build_composer_add_context(
    provider: str = "",
    model_id: str = "",
    model_dict: dict | None = None,
) -> dict[str, Any]:
    """Return active model capability badges and plugin/skill rows for the `+` menu."""
    if model_id:
        caps = model_capabilities.get_model_capabilities(provider, model_id, model_dict)
    else:
        caps = {"text": True, "image": True, "pdf_native": True, "audio_native": True, "video_native": True}

    supports_image = bool(caps.get("image"))
    badges = model_capabilities.format_capability_badges(caps, reasoning=False)
    cap_summary = " · ".join(badges)
    has_vision_analyzer = model_capabilities.has_configured_modality_analyzer("image")

    featured_names = {item["name"].lower() for item in FEATURED_SKILLS}
    local_skills: list[dict[str, str]] = []
    for sk in discover_local_skills():
        sname = sk["name"]
        if sname.lower() in featured_names:
            continue
        desc = (sk.get("description") or "").replace("\n", " ").strip()
        if len(desc) > 54:
            desc = desc[:54] + "…"
        local_skills.append({
            "name": sname,
            "title": sname,
            "description": desc,
            "icon": "puzzle",
        })

    return {
        "caps": caps,
        "supports_image": supports_image,
        "has_vision_analyzer": has_vision_analyzer,
        "badges": badges,
        "cap_summary": cap_summary,
        "featured_skills": [dict(item) for item in FEATURED_SKILLS],
        "local_skills": local_skills,
    }


def split_mode_prefix(text: str) -> tuple[str, str]:
    """Only a leading, standalone `$goal` or `$plan` token selects a mode."""
    match = re.match(r"^\$(goal|plan)(?:\s+|$)", text)
    return (match[1], text[match.end():]) if match else ("", text)


def _skill_alias_map() -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    by_name: dict[str, dict[str, str]] = {}
    alias_map: dict[str, str] = {}

    def register(name: str, entry: dict[str, str] | None = None) -> None:
        key = name.lower()
        if entry is not None and key not in by_name:
            by_name[key] = entry
        for alias in (key, key.replace("-", ""), key.replace("_", "")):
            if alias and alias not in alias_map:
                alias_map[alias] = name
        if key == "computer-use":
            for extra in ("cua", "sky", "computer"):
                alias_map.setdefault(extra, name)

    for sk in discover_local_skills():
        register(sk["name"], sk)
    for feat in FEATURED_SKILLS:
        register(feat["name"], None)
    return alias_map, by_name


def expand_skill_shorthands(text: str) -> str:
    """Rewrite `/<skill-name>` (and aliases like `/cua`) into Pi's `/skill:<skill-name>`."""
    if not text or "/" not in text:
        return text
    alias_map, _ = _skill_alias_map()
    if not alias_map:
        return text

    def _repl(m: re.Match) -> str:
        tok = m.group(1)
        if tok.lower().startswith("skill:"):
            sub = tok[6:].lower()
            hit = alias_map.get(sub)
            return f"/skill:{hit}" if hit else m.group(0)
        hit = alias_map.get(tok.lower())
        return f"/skill:{hit}" if hit else m.group(0)

    return re.sub(r"(?:^|(?<=\s))/([A-Za-z0-9_.:-]+)(?=\s|$)", _repl, text)


def _resolve_skill_file(skill_name: str, by_name: dict[str, dict[str, str]]) -> Path | None:
    sk_info = by_name.get(skill_name.lower())
    if sk_info and sk_info.get("path"):
        p = Path(sk_info["path"])
        if p.is_file():
            return p
    bundled = Path(config_store.asset_path("skills")) / skill_name / "SKILL.md"
    return bundled if bundled.is_file() else None


def prepare_prompt_directives(text: str, *, has_attachments: bool = False) -> str:
    """Expand `/skill` shorthands and `$goal`/`$plan` prefixes for Pi RPC."""
    if not text:
        return ""
    mode, prompt_text = split_mode_prefix(text)
    if not mode:
        return expand_skill_shorthands(prompt_text)

    effective_body = prompt_text or (L("（见附件）") if has_attachments else "")
    send = expand_skill_shorthands(prompt_text) if prompt_text else (L("（见附件）") if has_attachments else "")
    if mode == "goal":
        send = f"[Active Goal: {effective_body}]\n\n" + send if send else f"[Active Goal: {effective_body}]"
    elif mode == "plan":
        prefix = (
            "[Plan Mode Enabled: First analyze the problem and present a clear, "
            "step-by-step implementation plan before making code edits. "
            "If pix_update_plan is available, publish the proposed steps as a checklist and update it as work progresses.]"
        )
        send = f"{prefix}\n\n{send}" if send else prefix

    skill_refs = list(dict.fromkeys(re.findall(r"(?:^|(?<=\s))/skill:([A-Za-z0-9_.-]+)(?=\s|$)", send)))
    if skill_refs and not send.startswith("/skill:"):
        _, by_name = _skill_alias_map()
        injected: list[str] = []
        for sref in skill_refs:
            sk_p = _resolve_skill_file(sref, by_name)
            if not sk_p:
                continue
            try:
                raw_md = sk_p.read_text(encoding="utf-8", errors="replace")
                if raw_md.startswith("---"):
                    end_fm = raw_md.find("\n---", 3)
                    if end_fm != -1:
                        raw_md = raw_md[end_fm + 4:].strip()
                injected.append(
                    f'<skill name="{sref}" location="{sk_p}">\n'
                    f"References are relative to {sk_p.parent}.\n\n"
                    f"{raw_md}\n</skill>"
                )
            except OSError:
                pass
        if injected:
            send = "\n\n".join(injected) + "\n\n" + send
    return send


def prepare_prompt_screenshots(
    images: list[dict[str, str]],
    *,
    model: dict | None,
    user_query: str = "",
) -> tuple[list[dict[str, str]], list[str], list[str]]:
    """Forward screenshots directly to vision models, or analyze via Vision Subagent on text-only models."""
    if not images or not isinstance(model, dict) or not model.get("id"):
        return images, [], []
    provider = str(model.get("provider") or "")
    model_id = str(model.get("id") or "")
    caps = model_capabilities.get_model_capabilities(provider, model_id, model)
    if caps.get("image"):
        return images, [], []

    q = (user_query or "").strip() or (
        "Describe this screenshot in detail, extract all visible text, numbers, labels, "
        "UI controls, error messages, and key visual features."
    )
    sections: list[str] = []
    notices: list[str] = []
    with tempfile.TemporaryDirectory(prefix="pix-shot-subagent-") as tmpdir:
        tmp_root = Path(tmpdir)
        for idx, img in enumerate(images, start=1):
            shot_path = tmp_root / f"screenshot_{idx}.png"
            shot_path.write_bytes(base64.b64decode(img["data"]))
            sub_res = model_capabilities.analyze_media_with_subagent(
                shot_path,
                query=q,
                modality="image",
            )
            if sub_res.get("ok") and sub_res.get("analysis"):
                sections.append(
                    f"[Attached Screenshot #{idx} Analyzed by Vision Subagent "
                    f"(`{sub_res.get('analyzer_model')}`):]\n{sub_res['analysis']}"
                )
            else:
                err = str(sub_res.get("error") or "Vision Subagent unavailable")
                notices.append(f"截图 #{idx} 视觉分析未完成: {err}")
                sections.append(
                    f"[Attached Screenshot #{idx}: Active model `{model_id}` does not support native image input "
                    f"and Vision Subagent failed ({err}).]"
                )
    return [], sections, notices


def register_composer_add_routes(app: web.Application) -> None:
    """Register composer `+` menu metadata & capability route."""

    async def get_add_menu(req: web.Request) -> web.Response:
        provider = req.query.get("provider", "").strip()
        model = req.query.get("model", "").strip()
        payload = await asyncio.to_thread(build_composer_add_context, provider, model)
        return web.json_response(payload, headers=_NO_STORE)

    app.router.add_get("/api/composer/add-menu", get_add_menu)
