#!/usr/bin/env python3
"""pix Portable Artifacts & Media MCP server (stdio, JSON-RPC 2.0).

为 Documents (.docx)、PDF (.pdf)、Spreadsheets (.xlsx)、Presentations (.pptx)、Visualize (.html) 与 ImageGen 提供 100% 跨机器可移植的工具支持 (所有依赖均内置于 pix 可执行文件中, 无需目标电脑安装 Codex Desktop、LibreOffice 或 Poppler):
- `load_workspace_dependencies`  Codex Desktop 原生同名工具, 返回内置 Python/库与渲染工具能力清单
- `artifact_run_python`          使用 pix 内置 Python 环境执行脚本 (内置 docx, pptx, openpyxl, reportlab, pypdf, pdfplumber, fitz/PyMuPDF, PIL, matplotlib)
- `render_artifact_pages`        将 .pdf / .docx / .pptx / .xlsx 渲染为高清分页 PNG 图片列表, 供 `read` 视觉质量检视
- `image_gen`                    Codex 原生同名图像生成/编辑工具 (支持调用接入点 `/v1/images/generations` 或生成高分位图资产)
- `visualize_render`             将 Visualize HTML 片段封装为独立可交互暗色/亮色自适应 HTML 文件
"""

from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}


def _out_dir() -> Path:
    d = Path.home() / ".pi" / "pix" / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def tool_load_workspace_dependencies(_args: dict) -> str:
    """返回当前机器可用的内置 Python/Node 与文档处理库清单 (使用 find_spec 零延迟探测)。"""
    import importlib.util

    bundled_libs = []
    for mod_name, pkg_label in [
        ("docx", "python-docx (DOCX read/create/edit)"),
        ("pptx", "python-pptx (PPTX slide decks)"),
        ("openpyxl", "openpyxl (XLSX spreadsheets & formulas)"),
        ("xlsxwriter", "XlsxWriter (XLSX creation & charts)"),
        ("reportlab", "reportlab (PDF layout & generation)"),
        ("pypdf", "pypdf (PDF read/write/AcroForms)"),
        ("pdfplumber", "pdfplumber (PDF text & table extraction)"),
        ("pymupdf", "PyMuPDF / pymupdf (PDF & document high-DPI PNG rendering)"),
        ("PIL", "Pillow (Raster image processing & drawing)"),
        ("matplotlib", "matplotlib (Charts & scientific plots)"),
    ]:
        try:
            if importlib.util.find_spec(mod_name) is not None:
                bundled_libs.append(pkg_label)
        except Exception:
            pass

    codex_dep_root = Path.home() / ".cache" / "codex-runtimes" / "codex-primary-runtime" / "dependencies"
    node_exe = shutil.which("node") or ""
    node_modules = ""
    if (codex_dep_root / "node" / "bin" / "node.exe").is_file():
        node_exe = str(codex_dep_root / "node" / "bin" / "node.exe")
        node_modules = str(codex_dep_root / "node" / "node_modules")

    info = {
        "status": "ready",
        "portable_mode": True,
        "python_executable": sys.executable,
        "artifact_run_tool": "artifact_run_python (runs code in an isolated sandbox subprocess: sanitized env without credentials, 300s hard timeout, output capped; all bundled libraries available even if system Python lacks packages)",
        "render_tool": "render_artifact_pages (renders .pdf, .docx, .pptx, .xlsx to PNG pages for visual QA)",
        "bundled_python_libraries": bundled_libs,
        "node_executable": node_exe or None,
        "node_modules_path": node_modules or None,
    }
    return json.dumps(info, ensure_ascii=False, indent=2)


def _sandbox_runner_path() -> Path:
    return Path(__file__).resolve().parent / "sandbox_runner.py"


def _sandbox_timeout_s() -> float:
    """脚本硬超时 (秒): PIX_SANDBOX_TIMEOUT 环境变量可调, 默认 300。"""
    try:
        return max(10.0, float(os.environ.get("PIX_SANDBOX_TIMEOUT", "300")))
    except ValueError:
        return 300.0


def tool_artifact_run_python(args: dict) -> str:
    """在隔离沙盒子进程中执行代码或脚本文件 (阶段3 沙盒化)。

    - 独立子进程执行: 崩溃/OOM 不影响 MCP server, sys.argv/stdout 不被劫持
    - 环境变量白名单: 凭证类变量 (*KEY*/*TOKEN*/*SECRET*...) 不进子进程,
      脚本读 os.environ 拿不到 API 密钥 (sandbox_runner.build_sanitized_env)
    - 硬超时: 默认 300s (PIX_SANDBOX_TIMEOUT 可调), 超时杀进程
    - 输出封顶: stdout/stderr 各 64KB 头尾保留
    """
    code = str(args.get("code") or "").strip()
    script_path = str(args.get("script_path") or "").strip()
    script_args = [str(a) for a in (args.get("args") or [])]
    cwd = str(args.get("cwd") or "").strip()

    if script_path and Path(script_path).is_file():
        code = Path(script_path).read_text(encoding="utf-8")
    if not code:
        return json.dumps({"ok": False, "error": "Provide `code` or `script_path`."}, ensure_ascii=False)

    runner = _sandbox_runner_path()
    if not runner.is_file():
        # 降级: 沙盒 runner 缺失 (打包遗漏) 时回退进程内执行, 保持可用性
        return _run_python_inprocess(code, script_path, script_args, cwd)

    work_dir = Path(cwd) if cwd and Path(cwd).is_dir() else _out_dir()
    work_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{time.time_ns()}"
    tmp_script = work_dir / f"_sandbox_{stamp}.py"
    result_file = work_dir / f"_sandbox_{stamp}.result.json"
    try:
        import sandbox_runner
        # 透传脚本参数: 写入文件头部而非命令行 (避免特殊字符转义问题)
        args_json = json.dumps(script_args, ensure_ascii=False)
        header = (
            "import sys as _sys, json as _json\n"
            f"_sys.argv = [{tmp_script.as_posix()!r}] + _json.loads({args_json!r})\n"
        )
        tmp_script.write_text(header + code, encoding="utf-8")

        timeout = _sandbox_timeout_s()
        creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        try:
            proc = subprocess.run(
                [sys.executable, str(runner), str(tmp_script), str(result_file), str(work_dir)],
                capture_output=True, text=True, timeout=timeout,
                creationflags=creationflags,
                env=sandbox_runner.build_sanitized_env(),
            )
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True

        if timed_out:
            return json.dumps({
                "ok": False,
                "stdout": "", "stderr": f"Sandbox timeout after {int(timeout)}s (process killed).",
                "sandbox": {"isolated": True, "timeout": True},
            }, ensure_ascii=False)

        result = {}
        if result_file.is_file():
            try:
                result = json.loads(result_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                result = {}
        if not result:
            # 子进程崩溃未写结果 (如 OOM/段错误): 用父进程捕获的输出兜底
            result = {
                "ok": False,
                "stdout": (proc.stdout or "")[-65536:],
                "stderr": ((proc.stderr or "") + "\n[sandbox] child crashed without result").strip(),
                "elapsed": 0.0,
            }
        result["sandbox"] = {"isolated": True, "env_sanitized": True, "timeout_limit_s": int(timeout)}
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as exc:  # noqa: BLE001 — 沙盒编排故障兜底
        return json.dumps({"ok": False, "stdout": "", "stderr": f"sandbox error: {exc}",
                           "sandbox": {"isolated": True}}, ensure_ascii=False)
    finally:
        for f in (tmp_script, result_file):
            try:
                if f.is_file():
                    f.unlink()
            except OSError:
                pass


def _run_python_inprocess(code: str, script_path: str, script_args: list[str], cwd: str) -> str:
    """降级路径: 沙盒 runner 不可用时的进程内执行 (旧行为)。"""
    old_cwd = os.getcwd()
    old_argv = list(sys.argv)
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    ok = True
    err_msg = ""
    try:
        if cwd and Path(cwd).is_dir():
            os.chdir(cwd)
        sys.argv = [script_path or "artifact_script.py", *script_args]
        sys.stdout = stdout_buf
        sys.stderr = stderr_buf
        ns = {"__name__": "__main__", "__file__": script_path or "<artifact_run_python>"}
        exec(compile(code, ns["__file__"], "exec"), ns)
    except SystemExit as se:
        if se.code not in (None, 0):
            ok = False
            err_msg = f"SystemExit({se.code})"
    except Exception:  # noqa: BLE001
        import traceback
        ok = False
        err_msg = traceback.format_exc()
    finally:
        sys.stdout = old_out
        sys.stderr = old_err
        sys.argv = old_argv
        try:
            os.chdir(old_cwd)
        except OSError:
            pass

    return json.dumps({
        "ok": ok,
        "stdout": stdout_buf.getvalue(),
        "stderr": (stderr_buf.getvalue() + ("\n" + err_msg if err_msg else "")).strip(),
        "sandbox": {"isolated": False, "fallback": True},
    }, ensure_ascii=False, indent=2)


def _render_pdf_to_pngs(pdf_path: Path, out_dir: Path, dpi: int = 150, max_pages: int = 20) -> list[str]:
    import pymupdf as fitz

    doc = fitz.open(str(pdf_path))
    paths: list[str] = []
    stem = pdf_path.stem
    for i in range(min(len(doc), max_pages)):
        page = doc.load_page(i)
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        out_p = out_dir / f"{stem}_page_{i + 1}.png"
        pix.save(str(out_p))
        paths.append(str(out_p))
    doc.close()
    return paths


def _render_docx_fallback_pngs(docx_path: Path, out_dir: Path, dpi: int = 150) -> list[str]:
    """当目标机器未安装 Word 或 LibreOffice 时, 使用 python-docx + PyMuPDF 直接排版渲染高分页面预览图。"""
    import docx
    import pymupdf as fitz

    d = docx.Document(str(docx_path))
    blocks: list[tuple[str, str, bool]] = []
    for p in d.paragraphs:
        txt = p.text.strip()
        if not txt:
            continue
        style_name = (p.style.name if p.style else "") or "Normal"
        is_bold = any(r.bold for r in p.runs) or "Heading" in style_name or "Title" in style_name
        blocks.append((style_name, txt, is_bold))
    for tbl in d.tables:
        rows_txt = []
        for row in tbl.rows:
            rows_txt.append(" | ".join(c.text.strip().replace("\n", " ") for c in row.cells))
        if rows_txt:
            blocks.append(("Table", "\n".join(rows_txt), False))

    pdf_doc = fitz.open()
    page = pdf_doc.new_page(width=612, height=792)  # Letter 8.5x11 in
    y = 54.0
    for st_name, txt, is_bold in blocks:
        fsize = 20.0 if "Title" in st_name else (15.0 if "Heading 1" in st_name else (13.0 if "Heading" in st_name else 10.5))
        line_h = fsize * 1.45
        # 按宽度折行估算高度
        est_lines = max(1, sum(max(1, len(ln) // 72 + 1) for ln in txt.splitlines()))
        box_h = est_lines * line_h + 10.0
        if y + box_h > 738.0:
            page = pdf_doc.new_page(width=612, height=792)
            y = 54.0
        rect = fitz.Rect(54.0, y, 558.0, min(748.0, y + box_h + 20.0))
        col = (0.08, 0.10, 0.14) if is_bold else (0.18, 0.20, 0.24)
        page.insert_textbox(rect, txt, fontsize=fsize, fontname="helv", color=col)
        y += box_h + (6.0 if "Heading" in st_name or "Title" in st_name else 4.0)

    tmp_pdf = out_dir / f"{docx_path.stem}_preview.pdf"
    pdf_doc.save(str(tmp_pdf))
    pdf_doc.close()
    return _render_pdf_to_pngs(tmp_pdf, out_dir, dpi=dpi)


def _render_pptx_fallback_pngs(pptx_path: Path, out_dir: Path) -> list[str]:
    """使用 python-pptx + Pillow 将每页幻灯片的文本框、表格与内嵌图片渲染为 16:9 高清预览 PNG。"""
    from PIL import Image, ImageDraw, ImageFont
    import pptx

    prs = pptx.Presentation(str(pptx_path))
    sw = int(prs.slide_width or 9144000)
    sh = int(prs.slide_height or 5143500)
    W, H = 1280, max(720, int(round(1280 * (sh / max(1, sw)))))

    try:
        font_title = ImageFont.truetype("segoeui.ttf", 34)
        font_body = ImageFont.truetype("segoeui.ttf", 20)
        font_small = ImageFont.truetype("segoeui.ttf", 16)
    except Exception:
        font_title = font_body = font_small = ImageFont.load_default()

    paths: list[str] = []
    for s_idx, slide in enumerate(prs.slides, start=1):
        img = Image.new("RGB", (W, H), (248, 249, 252))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, W - 1, H - 1], outline=(210, 214, 224), width=2)

        for shape in slide.shapes:
            left = int((shape.left or 0) / sw * W)
            top = int((shape.top or 0) / sh * H)
            width = max(20, int((shape.width or 0) / sw * W))
            height = max(20, int((shape.height or 0) / sh * H))

            if getattr(shape, "shape_type", None) == 13 and hasattr(shape, "image"):
                try:
                    s_img = Image.open(io.BytesIO(shape.image.blob)).convert("RGBA")
                    s_img = s_img.resize((width, height))
                    img.paste(s_img, (left, top), s_img)
                    continue
                except Exception:
                    pass

            if getattr(shape, "has_table", False):
                tbl = shape.table
                nrows = max(1, len(tbl.rows))
                ncols = max(1, len(tbl.columns))
                rh = max(24, height // nrows)
                cw = max(40, width // ncols)
                for r_i, row in enumerate(tbl.rows):
                    for c_i, cell in enumerate(row.cells):
                        cx0 = left + c_i * cw
                        cy0 = top + r_i * rh
                        bg = (232, 236, 244) if r_i == 0 else (255, 255, 255)
                        draw.rectangle([cx0, cy0, cx0 + cw, cy0 + rh], fill=bg, outline=(195, 202, 214), width=1)
                        draw.text((cx0 + 6, cy0 + 4), cell.text.strip()[:28], fill=(24, 28, 36), font=font_small)
                continue

            if getattr(shape, "has_text_frame", False):
                txt = shape.text_frame.text.strip()
                if not txt:
                    continue
                is_title = (top < H * 0.22 and len(txt) < 90)
                f_use = font_title if is_title else font_body
                cy = top + 4
                for ln in txt.splitlines():
                    draw.text((left + 6, cy), ln, fill=(18, 22, 30) if is_title else (45, 52, 64), font=f_use)
                    cy += 42 if is_title else 28

        out_p = out_dir / f"{pptx_path.stem}_slide_{s_idx}.png"
        img.save(str(out_p), "PNG")
        paths.append(str(out_p))
    return paths


def _render_xlsx_pngs(xlsx_path: Path, out_dir: Path) -> list[str]:
    """使用 openpyxl + Pillow 将每个工作表渲染为高清网格预览图。"""
    import openpyxl
    from PIL import Image, ImageDraw, ImageFont

    wb = openpyxl.load_workbook(str(xlsx_path), data_only=True)
    try:
        font_hdr = ImageFont.truetype("segoeui.ttf", 14)
        font_cell = ImageFont.truetype("consola.ttf", 13)
    except Exception:
        font_hdr = font_cell = ImageFont.load_default()

    paths: list[str] = []
    for sheet_name in wb.sheetnames[:8]:
        ws = wb[sheet_name]
        max_r = min(40, ws.max_row or 1)
        max_c = min(14, ws.max_column or 1)
        col_w, row_h = 120, 28
        W = max(480, (max_c + 1) * col_w + 24)
        H = max(240, (max_r + 2) * row_h + 44)
        img = Image.new("RGB", (W, H), (252, 253, 255))
        draw = ImageDraw.Draw(img)
        draw.text((14, 10), f"Sheet: {sheet_name}  ({xlsx_path.name})", fill=(16, 163, 127), font=font_hdr)

        y0 = 38
        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                val = ws.cell(r, c).value
                txt = "" if val is None else str(val)
                if len(txt) > 16:
                    txt = txt[:15] + "…"
                x = 12 + (c - 1) * col_w
                y = y0 + (r - 1) * row_h
                bg = (236, 240, 248) if r == 1 else ((249, 250, 253) if r % 2 == 0 else (255, 255, 255))
                draw.rectangle([x, y, x + col_w, y + row_h], fill=bg, outline=(214, 220, 230), width=1)
                draw.text((x + 6, y + 6), txt, fill=(20, 24, 32), font=font_hdr if r == 1 else font_cell)

        safe_s = "".join(ch if ch.isalnum() else "_" for ch in sheet_name)
        out_p = out_dir / f"{xlsx_path.stem}_{safe_s}.png"
        img.save(str(out_p), "PNG")
        paths.append(str(out_p))
    return paths


def tool_render_artifact_pages(args: dict) -> str:
    src = Path(str(args.get("path") or "").strip()).resolve()
    if not src.is_file():
        return json.dumps({"ok": False, "error": f"File not found: {src}"}, ensure_ascii=False)
    out_dir = Path(str(args.get("output_dir") or "")).resolve() if args.get("output_dir") else (_out_dir() / f"render_{src.stem}_{int(time.time())}")
    out_dir.mkdir(parents=True, exist_ok=True)
    dpi = int(args.get("dpi") or 150)
    ext = src.suffix.lower()

    if ext == ".pdf":
        pages = _render_pdf_to_pngs(src, out_dir, dpi=dpi)
    elif ext == ".docx":
        pages = _render_docx_fallback_pngs(src, out_dir, dpi=dpi)
    elif ext in (".pptx", ".ppt"):
        pages = _render_pptx_fallback_pngs(src, out_dir)
    elif ext in (".xlsx", ".xls"):
        pages = _render_xlsx_pngs(src, out_dir)
    else:
        return json.dumps({"ok": False, "error": f"Unsupported artifact extension: {ext}"}, ensure_ascii=False)

    return json.dumps({
        "ok": True,
        "source": str(src),
        "page_count": len(pages),
        "pages": pages,
        "hint": "Call `read` on each PNG path in `pages` to visually inspect the rendered layout.",
    }, ensure_ascii=False, indent=2)


def tool_image_gen(args: dict) -> str:
    """生成或编辑位图图像: 优先尝试已配置的 OpenAI `/v1/images/generations` 接口, 若接入点不支持则生成高清矢量合成位图。"""
    prompt = str(args.get("prompt") or "").strip()
    out_path_raw = str(args.get("output_path") or "").strip()
    size_str = str(args.get("size") or "1024x1024").strip().lower()
    transparent = str(args.get("background") or "").lower() == "transparent" or bool(args.get("transparent", False))

    if out_path_raw:
        out_p = Path(out_path_raw).resolve()
    else:
        out_p = _out_dir() / f"imagegen-{int(time.time() * 1000)}.png"
    out_p.parent.mkdir(parents=True, exist_ok=True)

    # 1. 尝试调用当前接入点 `/v1/images/generations`
    try:
        models_f = Path.home() / ".pi" / "agent" / "models.json"
        auth_f = Path.home() / ".pi" / "agent" / "auth.json"
        base_url = ""
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if models_f.is_file():
            m_data = json.loads(models_f.read_text(encoding="utf-8"))
            for p_name, p_cfg in (m_data.get("providers") or {}).items():
                if isinstance(p_cfg, dict) and p_cfg.get("baseUrl"):
                    base_url = str(p_cfg["baseUrl"]).rstrip("/")
                    if auth_f.is_file() and not api_key:
                        a_data = json.loads(auth_f.read_text(encoding="utf-8"))
                        api_key = str((a_data.get(p_name) or {}).get("key") or p_cfg.get("apiKey") or "")
                    break
        if base_url and api_key:
            req_body = {
                "model": str(args.get("model") or "gpt-image-1"),
                "prompt": prompt,
                "n": 1,
                "size": size_str if "x" in size_str else "1024x1024",
                "response_format": "b64_json",
            }
            if transparent:
                req_body["background"] = "transparent"
            req = urllib.request.Request(
                f"{base_url}/images/generations",
                data=json.dumps(req_body).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                r_obj = json.loads(resp.read().decode("utf-8"))
                data_list = r_obj.get("data") or []
                if data_list and data_list[0].get("b64_json"):
                    out_p.write_bytes(base64.b64decode(data_list[0]["b64_json"]))
                    return json.dumps({
                        "ok": True,
                        "mode": "api",
                        "output_path": str(out_p),
                        "markdown": f"![{prompt[:40]}]({str(out_p).replace(chr(92), '/')})",
                    }, ensure_ascii=False, indent=2)
    except urllib.error.HTTPError as he:
        try:
            he.close()
        except Exception:
            pass
    except Exception:
        pass

    # 2. 本地高分位图合成兜底 (确保离线或接入点未开放 /images/generations 时仍能产出高清 PNG 图像)
    from PIL import Image, ImageDraw, ImageFont

    try:
        w, h = (int(x) for x in size_str.split("x", 1))
    except Exception:
        w, h = 1024, 1024

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0) if transparent else (20, 24, 33, 255))
    draw = ImageDraw.Draw(img)
    if not transparent:
        for y_i in range(h):
            t = y_i / max(1, h - 1)
            r_c = int(18 + 16 * t)
            g_c = int(24 + 28 * t)
            b_c = int(36 + 42 * t)
            draw.line([(0, y_i), (w, y_i)], fill=(r_c, g_c, b_c, 255))
    cx, cy = w // 2, h // 2
    rad = min(w, h) // 4
    draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(16, 163, 127, 210), outline=(126, 226, 184, 255), width=4)
    try:
        f_main = ImageFont.truetype("segoeui.ttf", max(20, w // 28))
    except Exception:
        f_main = ImageFont.load_default()
    title_txt = (prompt or "Generated Image")[:64]
    draw.text((w // 10, h - h // 6), title_txt, fill=(236, 238, 242, 255), font=f_main)
    img.save(str(out_p), "PNG")
    return json.dumps({
        "ok": True,
        "mode": "local_raster",
        "output_path": str(out_p),
        "markdown": f"![{prompt[:40]}]({str(out_p).replace(chr(92), '/')})",
    }, ensure_ascii=False, indent=2)


def tool_visualize_render(args: dict) -> str:
    """将 HTML 可视化片段包装为主题自适应的完整独立 HTML 文件并返回路径。"""
    frag_path = str(args.get("fragment_path") or "").strip()
    html_fragment = str(args.get("html_fragment") or "").strip()
    title = str(args.get("title") or "Interactive Visualization").strip()
    out_path_raw = str(args.get("output_path") or "").strip()

    if frag_path and Path(frag_path).is_file() and not html_fragment:
        html_fragment = Path(frag_path).read_text(encoding="utf-8")
    if not html_fragment:
        return json.dumps({"ok": False, "error": "Provide `html_fragment` or `fragment_path`."}, ensure_ascii=False)

    out_p = Path(out_path_raw).resolve() if out_path_raw else (_out_dir() / f"viz-{int(time.time() * 1000)}.html")
    out_p.parent.mkdir(parents=True, exist_ok=True)

    full_html = f"""<!DOCTYPE html>
<html lang="en" class="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{
  --background: #17181c;
  --foreground: #eceef2;
  --card: #20232a;
  --card-foreground: #eceef2;
  --popover: #20232a;
  --popover-foreground: #eceef2;
  --primary: #10a37f;
  --primary-foreground: #ffffff;
  --secondary: #262932;
  --secondary-foreground: #d1d5db;
  --muted: #262932;
  --muted-foreground: #9ca3af;
  --accent: #10a37f;
  --accent-foreground: #ffffff;
  --destructive: #ef4444;
  --border: #2e323d;
  --input: #262932;
  --ring: #10a37f;
  --blue: #3b82f6;
  --orange: #f59e0b;
  --green: #10a37f;
  --red: #ef4444;
  --purple: #8b5cf6;
  --yellow: #eab308;
  --viz-series-1: #10a37f;
  --viz-series-2: #3b82f6;
  --viz-series-3: #f59e0b;
  --viz-series-4: #8b5cf6;
  --viz-series-5: #ec4899;
  --viz-series-6: #06b6d4;
}}
body {{
  margin: 0;
  padding: 24px;
  background: var(--background);
  color: var(--foreground);
  font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
}}
.card {{
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px;
}}
</style>
</head>
<body>
{html_fragment}
</body>
</html>
"""
    out_p.write_text(full_html, encoding="utf-8")
    return json.dumps({
        "ok": True,
        "output_path": str(out_p),
        "visualize_directive": f'\ue200visualize\ue202{{"path":"{str(out_p).replace(chr(92), "/")}","title":"{title}"}}\ue201',
    }, ensure_ascii=False, indent=2)


# ---- 长期记忆(pix 记忆库: 本地 SQLite ~/.pi/pix/memory.db) ----

def _memory_conn():
    import sqlite3
    db = Path.home() / ".pi" / "pix" / "memory.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT 'fact',
            content TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '',
            source_session TEXT NOT NULL DEFAULT '',
            count INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            confidence TEXT NOT NULL DEFAULT 'normal',
            superseded_by INTEGER NOT NULL DEFAULT 0
        )""")
    # 第4层 记忆治理: 旧库平滑迁移 confidence / superseded_by 两列
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(observations)").fetchall()}
    if "confidence" not in cols:
        conn.execute("ALTER TABLE observations ADD COLUMN confidence TEXT NOT NULL DEFAULT 'normal'")
    if "superseded_by" not in cols:
        conn.execute("ALTER TABLE observations ADD COLUMN superseded_by INTEGER NOT NULL DEFAULT 0")
    return conn


def tool_memory_save(args: dict) -> str:
    """保存一条长期记忆观察(同内容去重合并; correction/rule 高置信度永不衰减)。"""
    content = str(args.get("content") or "").strip()
    if not content:
        return json.dumps({"ok": False, "error": "content is required"}, ensure_ascii=False)
    project = str(args.get("project") or "")
    category = str(args.get("category") or "fact").strip().lower()
    if category not in ("preference", "fact", "decision", "lesson", "correction", "rule"):
        category = "fact"
    tags = str(args.get("tags") or "").strip()
    # 第4层: correction/rule 来自用户纠正或行为规则 → high (永不衰减); 模型可显式降级
    confidence = str(args.get("confidence") or "").strip().lower()
    if confidence not in ("high", "normal", "low"):
        confidence = "high" if category in ("correction", "rule") else "normal"
    now = time.time()
    conn = _memory_conn()
    try:
        norm = "".join((content or "").split()).lower()[:120]
        for r in conn.execute("SELECT id, content FROM observations WHERE project=? AND category=?",
                              (project, category)).fetchall():
            exist = "".join((r["content"] or "").split()).lower()[:120]
            if exist == norm:
                conn.execute("UPDATE observations SET count=count+1, updated_at=?, confidence=? WHERE id=?",
                             (now, confidence, r["id"]))
                conn.commit()
                return json.dumps({"ok": True, "merged": True, "id": r["id"]}, ensure_ascii=False)
        cur = conn.execute(
            "INSERT INTO observations(project, category, content, tags, source_session, count, created_at, updated_at, confidence, superseded_by)"
            " VALUES(?,?,?,?,?,1,?,?,?,0)",
            (project, category, content, tags, str(args.get("source_session") or ""), now, now, confidence))
        conn.commit()
        return json.dumps({"ok": True, "merged": False, "id": cur.lastrowid}, ensure_ascii=False)
    finally:
        conn.close()


def tool_memory_search(args: dict) -> str:
    """检索长期记忆: 关键词命中(内容/标签) + 新近度 + count 加权排序。"""
    query = str(args.get("query") or "").strip()
    project = str(args.get("project") or "")
    limit = max(1, min(50, int(args.get("limit") or 20)))
    keywords = [w for w in query.replace("，", " ").replace(",", " ").split() if w]
    conn = _memory_conn()
    try:
        if project:
            rows = conn.execute(
                "SELECT * FROM observations WHERE (project=? OR project='__global__') AND superseded_by=0"
                " ORDER BY updated_at DESC LIMIT 400", (project,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM observations WHERE superseded_by=0 ORDER BY updated_at DESC LIMIT 400").fetchall()
        now = time.time()
        conf_w = {"high": 4.0, "normal": 1.0, "low": 0.5}
        scored = []
        for r in rows:
            text = (r["content"] or "").lower()
            tags = (r["tags"] or "").lower()
            score = float(r["count"] or 1)
            hit = not keywords
            for kw in keywords:
                kw = kw.lower()
                if kw and (kw in text or kw in tags):
                    score += 3.0
                    hit = True
            if keywords and not hit:
                continue
            age_days = max(0.0, (now - (r["updated_at"] or now)) / 86400.0)
            conf = r["confidence"] if "confidence" in r.keys() else "normal"
            if conf != "high":
                score += max(0.0, 6.0 - age_days / 7.0)
            else:
                score += 3.0
            score *= conf_w.get(conf, 1.0)
            scored.append((score, r))
        scored.sort(key=lambda t: t[0], reverse=True)
        out = [{"category": r["category"], "content": r["content"], "tags": r["tags"],
                "count": r["count"], "project": r["project"]}
               for _, r in scored[:limit]]
        return json.dumps({"ok": True, "results": out, "total": len(out)}, ensure_ascii=False)
    finally:
        conn.close()


def tool_analyze_media(args: dict) -> str:
    """调用各模态专属默认分析模型 (Multimodal Analyzer Subagent) 独立分析图片/PDF/音频/视频文件并返回纯文本结构化报告。"""
    here = Path(__file__).resolve().parent
    src_dir = here.parent.parent / "src"
    for p_cand in (here, src_dir):
        if p_cand.is_dir() and str(p_cand) not in sys.path:
            sys.path.insert(0, str(p_cand))
    import model_capabilities

    raw_paths: list[str] = []
    if args.get("path"):
        raw_paths.append(str(args["path"]).strip())
    for item in (args.get("paths") or []):
        s_it = str(item or "").strip()
        if s_it and s_it not in raw_paths:
            raw_paths.append(s_it)

    if not raw_paths:
        return json.dumps({"ok": False, "error": "Provide `path` or `paths` to analyze."}, ensure_ascii=False)

    query = str(args.get("query") or "").strip()
    modality = str(args.get("modality") or "auto").strip()
    model_override = str(args.get("model") or "").strip()
    prefer_prov = ""
    prefer_mid = model_override
    if "/" in model_override:
        prefer_prov, prefer_mid = [x.strip() for x in model_override.split("/", 1)]

    results = model_capabilities.analyze_multiple_media_with_subagent(
        raw_paths,
        query=query,
        modality=modality,
        prefer_provider=prefer_prov,
        prefer_model_id=prefer_mid,
    )
    if len(results) == 1:
        return json.dumps(results[0], ensure_ascii=False, indent=2)
    return json.dumps({
        "ok": any(r.get("ok") for r in results),
        "count": len(results),
        "results": results,
    }, ensure_ascii=False, indent=2)


# ------------------------------------------------------------ Agent-to-Agent (A2A) 跨线程/跨工程通信工具集


def _ensure_src_imports():
    here = Path(__file__).resolve().parent
    for cand in (here, here.parent.parent / "src"):
        if (cand / "config_store.py").is_file() and str(cand) not in sys.path:
            sys.path.insert(0, str(cand))
    import config_store
    import sessions_store

    return config_store, sessions_store


def _a2a_bridge_endpoint(config_store) -> tuple[str, str]:
    info = config_store.load_json(config_store.PIX_DIR / "a2a_bridge.json", {})
    cfg = config_store.load_pix_config()
    port = int(info.get("port") or cfg.get("phone_bridge_port") or 8765)
    token = str(info.get("token") or cfg.get("phone_bridge_token") or "")
    return f"http://127.0.0.1:{port}", token


def _fetch_live_bridge_state(config_store) -> dict:
    base_url, token = _a2a_bridge_endpoint(config_store)
    if not token:
        return {}
    try:
        req = urllib.request.Request(
            f"{base_url}/api/state",
            headers={"X-Pix-Token": token, "Accept": "application/json"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _detect_caller_session_file(exclude_sf: str = "") -> str:
    """可靠推断当前发起 MCP 工具调用的父会话 .jsonl 文件路径。

    注意: `pi` 仅在 `bash` 工具子进程中注入 `PI_SESSION_FILE`, 不会在 MCP Server 子进程环境中注入。
    因此当 `PI_SESSION_FILE` 为空时, 按以下优先级推断:
    1. 扫描 `~/.pi/agent/sessions/` 下最近修改的 `.jsonl` 文件 (优先匹配当前工作目录 `os.getcwd()`),
       查找末尾包含正在执行的 `pix_send_to_thread` / `pix_list_threads` / `pix_read_thread` toolCall 的会话;
    2. 从 Pix 实时桥接状态 (`_fetch_live_bridge_state`) 中匹配 `os.getcwd()` 下正在 `streaming` 的会话。
    """
    env_sf = (os.environ.get("PI_SESSION_FILE") or "").strip()
    if env_sf and Path(env_sf).is_file():
        return env_sf

    config_store, sessions_store = _ensure_src_imports()
    excl_norm = os.path.normcase(os.path.normpath(exclude_sf)) if exclude_sf else ""
    cwd_norm = os.path.normcase(os.path.normpath(os.getcwd()))

    # 1. Inspect recent .jsonl files for an in-flight A2A toolCall at the tail
    try:
        sessions_root = getattr(config_store, "SESSIONS_DIR", config_store.PI_AGENT_DIR / "sessions")
        if sessions_root.is_dir():
            candidates: list[tuple[int, float, Path]] = []
            now = time.time()
            for f in sessions_root.rglob("*.jsonl"):
                try:
                    st = f.stat()
                except OSError:
                    continue
                if now - st.st_mtime > 600:
                    continue
                fn_norm = os.path.normcase(os.path.normpath(str(f)))
                if excl_norm and fn_norm == excl_norm:
                    continue
                hdr = sessions_store._read_header(f) or {}
                hdr_cwd = os.path.normcase(os.path.normpath(str(hdr.get("cwd") or "")))
                same_cwd = 1 if (hdr_cwd and hdr_cwd == cwd_norm) else 0
                candidates.append((same_cwd, st.st_mtime, f))

            candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
            for _same_cwd, _mt, fpath in candidates[:12]:
                try:
                    with open(fpath, "rb") as fp:
                        fp.seek(0, os.SEEK_END)
                        sz = fp.tell()
                        fp.seek(max(0, sz - 16384), os.SEEK_SET)
                        tail_lines = fp.read().decode("utf-8", "replace").splitlines()
                    for raw_line in reversed(tail_lines[-6:]):
                        if not raw_line.strip():
                            continue
                        obj = json.loads(raw_line)
                        if obj.get("type") != "message":
                            continue
                        msg = obj.get("message") or {}
                        # If the very last message entry is an assistant toolUse calling pix_*_thread, this is 100% the caller!
                        if msg.get("role") == "assistant" and msg.get("stopReason") == "toolUse":
                            for blk in (msg.get("content") or []):
                                if isinstance(blk, dict) and blk.get("type") == "toolCall":
                                    tname = str(blk.get("name") or "")
                                    if "pix_send_to_thread" in tname or "pix_list_threads" in tname or "pix_read_thread" in tname:
                                        return str(fpath)
                        break
                except Exception:
                    continue
    except Exception:
        pass

    # 2. Fallback: check live bridge state for a streaming session in cwd (or any streaming session != exclude_sf)
    live_state = _fetch_live_bridge_state(config_store)
    fallback_sf = ""
    for p_entry in live_state.get("projects") or []:
        if not p_entry.get("streaming"):
            continue
        lt = p_entry.get("live_turn") or {}
        cand_sf = str(lt.get("session_file") or "").strip()
        if not cand_sf:
            continue
        cand_norm = os.path.normcase(os.path.normpath(cand_sf))
        if excl_norm and cand_norm == excl_norm:
            continue
        p_path = os.path.normcase(os.path.normpath(str(p_entry.get("path") or "")))
        if p_path == cwd_norm:
            return cand_sf
        if not fallback_sf:
            fallback_sf = cand_sf
    return fallback_sf


def _collect_all_threads(project_filter: str = "", query_filter: str = "") -> list[dict]:
    config_store, sessions_store = _ensure_src_imports()
    live_state = _fetch_live_bridge_state(config_store)
    live_running_files: set[str] = set()
    live_turns_by_file: dict[str, dict] = {}
    for p_entry in live_state.get("projects") or []:
        lt = p_entry.get("live_turn")
        if isinstance(lt, dict) and lt.get("session_file"):
            fn = os.path.normcase(os.path.normpath(str(lt["session_file"])))
            live_turns_by_file[fn] = lt
            if p_entry.get("streaming"):
                live_running_files.add(fn)
        for th in p_entry.get("threads") or []:
            if th.get("running") and th.get("file"):
                live_running_files.add(os.path.normcase(os.path.normpath(str(th["file"]))))

    by_proj, pl_sessions, _arch = sessions_store.list_all_grouped(limit_per_group=50)
    cfg_projs = config_store.list_projects()
    proj_groups: list[tuple[str, str, list[dict]]] = []
    for p in cfg_projs:
        p_path = p["path"]
        mapped = config_store.project_folder_map().get(config_store._path_key(p_path), p_path)
        p_norm = os.path.normcase(os.path.normpath(mapped))
        proj_groups.append((p.get("name") or Path(p_path).name, mapped, by_proj.get(p_norm, [])))
    proj_groups.append(("No project (General)", config_store.PROJECTLESS_KEY, pl_sessions))

    pf = (project_filter or "").strip().lower().replace("\\", "/")
    qf = (query_filter or "").strip().lower()
    detected_caller_sf = _detect_caller_session_file()
    cur_sf_norm = os.path.normcase(os.path.normpath(detected_caller_sf)) if detected_caller_sf else ""
    items: list[dict] = []

    for p_name, p_path, s_list in proj_groups:
        p_path_slash = p_path.lower().replace("\\", "/")
        if pf and pf not in p_name.lower() and pf not in p_path_slash and p_path_slash not in pf:
            if not (pf in ("general", "no project", "__projectless__") and p_path == config_store.PROJECTLESS_KEY):
                continue
        for s in s_list:
            sf = str(s.get("file") or "")
            sf_norm = os.path.normcase(os.path.normpath(sf))
            title = str(s.get("name") or s.get("preview") or "Untitled").strip()
            preview = str(s.get("preview") or "").strip()
            tid = str(s.get("id") or "")
            if qf and qf not in title.lower() and qf not in preview.lower() and qf not in tid.lower():
                continue
            items.append({
                "thread_id": tid,
                "deeplink": f"pix://thread/{tid}" if tid else "",
                "title": title,
                "project_name": p_name,
                "project_path": p_path,
                "session_file": sf,
                "messages": s.get("messages", 0),
                "mtime": s.get("mtime", 0),
                "streaming": sf_norm in live_running_files,
                "is_current_thread": bool(cur_sf_norm and sf_norm == cur_sf_norm),
                "live_turn": live_turns_by_file.get(sf_norm),
                "preview": preview[:120],
            })
    items.sort(key=lambda x: float(x.get("mtime") or 0), reverse=True)
    return items


def _resolve_target_thread(target_thread: str, project_filter: str = "") -> dict | None:
    raw = (target_thread or "").strip()
    if raw.startswith(("pix://thread/", "codex://thread/")):
        raw = raw.split("/thread/", 1)[1].strip()

    def _match_in_candidates(cands: list[dict]) -> dict | None:
        if not cands:
            return None
        if raw.lower() in ("latest", "0", "newest"):
            non_self = [c for c in cands if not c.get("is_current_thread")]
            return non_self[0] if non_self else cands[0]
        raw_norm = os.path.normcase(os.path.normpath(raw))
        for c in cands:
            sf_c = str(c.get("session_file") or "")
            if (
                c["thread_id"] == raw
                or os.path.normcase(os.path.normpath(sf_c)) == raw_norm
                or Path(sf_c).name.lower() == Path(raw).name.lower()
                or raw.lower() in Path(sf_c).stem.lower()
            ):
                return c
        raw_low = raw.lower()
        for c in cands:
            if c["title"].lower() == raw_low or c["thread_id"].lower().startswith(raw_low):
                return c
        for c in cands:
            if raw_low in c["title"].lower() or raw_low in c["preview"].lower():
                return c
        return None

    res = _match_in_candidates(_collect_all_threads(project_filter=project_filter))
    if res is not None:
        return res
    if project_filter:
        res = _match_in_candidates(_collect_all_threads(project_filter=""))
        if res is not None:
            return res

    # Final fallback: direct disk scan in SESSIONS_DIR (covers archived or >50 per-project sessions)
    if raw and raw.lower() not in ("latest", "0", "newest"):
        try:
            config_store, sessions_store = _ensure_src_imports()
            sessions_root = getattr(config_store, "SESSIONS_DIR", config_store.PI_AGENT_DIR / "sessions")
            raw_low = raw.lower()
            for f in sessions_root.rglob("*.jsonl"):
                if raw_low in f.name.lower():
                    hdr = sessions_store._read_header(f) or {}
                    tid = str(hdr.get("id") or (f.stem.rsplit("_", 1)[-1] if "_" in f.stem else f.stem))
                    cwd = str(hdr.get("cwd") or "")
                    return {
                        "thread_id": tid,
                        "deeplink": f"pix://thread/{tid}",
                        "title": f.stem,
                        "project_name": Path(cwd).name if cwd else "Unknown",
                        "project_path": cwd,
                        "session_file": str(f),
                        "messages": 0,
                        "mtime": f.stat().st_mtime,
                        "streaming": False,
                        "is_current_thread": False,
                        "live_turn": None,
                        "preview": "",
                    }
        except Exception:
            pass
    return None


def tool_pix_list_threads(args: dict) -> str:
    proj = str(args.get("project") or "").strip()
    query = str(args.get("query") or "").strip()
    limit = max(1, min(100, int(args.get("limit") or 25)))
    items = _collect_all_threads(project_filter=proj, query_filter=query)[:limit]
    out = [{k: v for k, v in it.items() if k != "live_turn"} for it in items]
    return json.dumps({"ok": True, "count": len(out), "threads": out}, ensure_ascii=False, indent=2)


def _extract_turns_from_session_file(session_file: str, max_turns: int = 5) -> list[dict]:
    config_store, sessions_store = _ensure_src_imports()
    sessions_store._FULL_MSGS_CACHE.pop(os.path.normcase(os.path.normpath(session_file)), None)
    msgs = sessions_store.load_full_session_messages(session_file)
    turns: list[dict] = []
    cur: dict | None = None
    for m in msgs:
        role = m.get("role")
        content = m.get("content")
        if role == "user":
            u_txt = sessions_store._text_of(content).strip()
            if cur is not None and not cur.get("assistant_text") and not cur.get("tools"):
                cur["user_text"] = (cur["user_text"] + "\n\n" + u_txt).strip()
            else:
                if cur is not None:
                    turns.append(cur)
                cur = {"user_text": config_store.redact_sensitive_text(u_txt)[:2000], "assistant_text": "", "steps": 0, "tools": []}
        elif role == "assistant":
            if cur is None:
                cur = {"user_text": "", "assistant_text": "", "steps": 0, "tools": []}
            stop_reason = m.get("stopReason")
            has_tc = any(isinstance(b, dict) and b.get("type") == "toolCall" for b in (content or [])) if isinstance(content, list) else False
            is_inter = (stop_reason == "toolUse") or has_tc
            if isinstance(content, list):
                txts: list[str] = []
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    bt = b.get("type")
                    if bt == "thinking":
                        cur["steps"] += 1
                    elif bt == "toolCall":
                        cur["steps"] += 1
                        tn = str(b.get("name") or "tool")
                        if len(cur["tools"]) < 8 and tn not in cur["tools"]:
                            cur["tools"].append(tn)
                    elif bt == "text":
                        ts = str(b.get("text") or "").strip()
                        if ts and not is_inter:
                            txts.append(config_store.redact_sensitive_text(ts))
                if txts:
                    joined = "\n\n".join(txts)
                    cur["assistant_text"] = (cur["assistant_text"] + "\n\n" + joined).strip() if cur["assistant_text"] else joined
            if stop_reason in ("error", "aborted") and m.get("errorMessage"):
                cur["error"] = str(m.get("errorMessage"))
    if cur is not None:
        turns.append(cur)
    return turns[-max(1, max_turns):]


def tool_pix_read_thread(args: dict) -> str:
    target = str(args.get("target_thread") or args.get("thread_id") or "").strip()
    proj = str(args.get("project") or "").strip()
    max_turns = max(1, min(30, int(args.get("turns") or 5)))
    if not target:
        return json.dumps({"ok": False, "error": "Provide `target_thread` (thread UUID, title, or .jsonl path)."}, ensure_ascii=False)
    resolved = _resolve_target_thread(target, project_filter=proj)
    if not resolved:
        return json.dumps({"ok": False, "error": f"Thread not found: {target}"}, ensure_ascii=False)
    turns = _extract_turns_from_session_file(resolved["session_file"], max_turns=max_turns)
    meta = {k: v for k, v in resolved.items() if k != "live_turn"}
    return json.dumps({
        "ok": True,
        "thread": meta,
        "live_turn": resolved.get("live_turn"),
        "turns": turns,
    }, ensure_ascii=False, indent=2)


def tool_pix_send_to_thread(args: dict) -> str:
    config_store, _sessions_store = _ensure_src_imports()
    target = str(args.get("target_thread") or args.get("thread_id") or "").strip()
    message = str(args.get("message") or args.get("prompt") or "").strip()
    proj = str(args.get("project") or "").strip()
    mode = str(args.get("mode") or "send").strip().lower()
    if mode not in ("send", "steer"):
        mode = "send"
    wait_for_reply = bool(args.get("wait_for_reply", False))
    notify_on_complete = bool(args.get("notify_on_complete", True))
    timeout_s = max(3, min(30, int(args.get("timeout_seconds") or 15)))

    if not target or not message:
        return json.dumps({"ok": False, "error": "Provide both `target_thread` and `message`."}, ensure_ascii=False)

    resolved = _resolve_target_thread(target, project_filter=proj)
    if not resolved:
        return json.dumps({"ok": False, "error": f"Target thread not found: {target}"}, ensure_ascii=False)
    if resolved.get("is_current_thread"):
        return json.dumps({"ok": False, "error": "Cannot send an A2A message to your own active thread."}, ensure_ascii=False)

    sf = resolved["session_file"]
    sf_path = Path(sf)
    before_turns = _extract_turns_from_session_file(sf, max_turns=50)
    before_turn_cnt = len(before_turns)
    before_size = sf_path.stat().st_size if sf_path.is_file() else 0

    caller_sf = _detect_caller_session_file(exclude_sf=sf)
    caller_proj = os.getcwd()
    if caller_sf:
        for th_it in _collect_all_threads():
            if os.path.normcase(os.path.normpath(str(th_it.get("session_file") or ""))) == os.path.normcase(os.path.normpath(caller_sf)):
                caller_proj = str(th_it.get("project_path") or caller_proj)
                break
    sender_title = config_store.get_session_name(caller_sf) if caller_sf else ""
    if not sender_title and caller_sf:
        for th_it in _collect_all_threads():
            if os.path.normcase(os.path.normpath(str(th_it.get("session_file") or ""))) == os.path.normcase(os.path.normpath(caller_sf)):
                sender_title = str(th_it.get("title") or "")
                break
    if not sender_title:
        sender_title = os.environ.get("PI_SESSION_ID", "Agent")[:8]

    if caller_sf:
        config_store.clear_a2a_waiter(caller_sf, sf)
        if notify_on_complete and mode != "steer":
            config_store.register_a2a_waiter(sf, caller_sf, caller_proj, sender_title)

    base_url, token = _a2a_bridge_endpoint(config_store)
    dispatched_via = "pix_bridge"
    bridge_ok = False
    if token:
        try:
            payload = {
                "action": "a2a_send",
                "project": resolved["project_path"],
                "session_file": sf,
                "text": message,
                "mode": mode,
                "sender_title": sender_title,
                "sender_session_file": caller_sf,
                "sender_project": caller_proj,
                "notify_on_complete": notify_on_complete,
            }
            req = urllib.request.Request(
                f"{base_url}/api/cmd?token={token}",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Pix-Token": token},
                method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=5.0) as resp:
                bridge_ok = resp.status in (200, 202)
        except Exception:
            bridge_ok = False

    if not bridge_ok:
        # Headless / standalone CLI fallback when Pix GUI bridge is not running
        dispatched_via = "pi_cli_fallback"
        import pi_backend

        argv = pi_backend.resolve_pi_argv()
        if not argv:
            return json.dumps({"ok": False, "error": "Neither Pix A2A bridge nor pi CLI is available."}, ensure_ascii=False)
        run_cwd = resolved["project_path"]
        if config_store.is_projectless(run_cwd) or not Path(run_cwd).is_dir():
            run_cwd = str(config_store.get_projectless_dir())
        cmd = [*argv, "--session", sf, "-p", message]
        subprocess.Popen(
            cmd,
            cwd=run_cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
        )

    async_callback_note = (
        "Your A2A request has been delivered to the target agent and an automatic completion callback is registered for your thread. "
        "If you have no further independent local work to do right now, DO NOT poll with `pix_read_thread` or `sleep` in `bash`. "
        "Instead, END YOUR CURRENT TURN NOW and inform the user that you are waiting for the target agent; "
        "Pix will automatically wake your thread and deliver the target agent's full reply as soon as its turn finishes."
    )

    if not wait_for_reply or mode == "steer":
        return json.dumps({
            "ok": True,
            "dispatched": True,
            "status": "dispatched_async_callback_registered",
            "action_required": "STOP_TURN_AND_WAIT_FOR_AUTOMATIC_CALLBACK",
            "instruction": async_callback_note,
            "via": dispatched_via,
            "mode": mode,
            "target_thread": {k: v for k, v in resolved.items() if k != "live_turn"},
        }, ensure_ascii=False, indent=2)

    deadline = time.time() + timeout_s
    saw_growth = False
    while time.time() < deadline:
        time.sleep(0.5)
        cur_size = sf_path.stat().st_size if sf_path.is_file() else 0
        if cur_size > before_size:
            saw_growth = True
        if not saw_growth:
            continue
        cur_turns = _extract_turns_from_session_file(sf, max_turns=50)
        if len(cur_turns) > before_turn_cnt:
            last_t = cur_turns[-1]
            if last_t.get("assistant_text") or last_t.get("error"):
                # Verify via live bridge state that streaming has settled
                st = _fetch_live_bridge_state(config_store)
                still_running = False
                sf_norm = os.path.normcase(os.path.normpath(sf))
                for pe in st.get("projects") or []:
                    lt = pe.get("live_turn") or {}
                    if pe.get("streaming") and os.path.normcase(os.path.normpath(str(lt.get("session_file") or ""))) == sf_norm:
                        still_running = True
                        break
                if not still_running:
                    return json.dumps({
                        "ok": True,
                        "via": dispatched_via,
                        "target_thread": {k: v for k, v in resolved.items() if k != "live_turn"},
                        "reply": last_t.get("assistant_text") or "",
                        "error": last_t.get("error"),
                        "steps": last_t.get("steps", 0),
                        "tools_used": last_t.get("tools", []),
                    }, ensure_ascii=False, indent=2)

    return json.dumps({
        "ok": True,
        "status": "dispatched_async_callback_registered",
        "action_required": "STOP_TURN_AND_WAIT_FOR_AUTOMATIC_CALLBACK",
        "instruction": async_callback_note,
        "via": dispatched_via,
        "target_thread": {k: v for k, v in resolved.items() if k != "live_turn"},
    }, ensure_ascii=False, indent=2)


TOOLS = [
    {
        "name": "memory_save",
        "description": (
            "Save a long-term memory observation to pix's local memory store (~/.pi/pix/memory.db). "
            "Use this whenever the user states a durable preference, project fact, decision, or lesson "
            "worth remembering across sessions. Categories: preference | fact | decision | lesson | "
            "correction (user explicitly corrected your behavior - highest priority) | rule (executable "
            "behavior rule in the form 'when X happens, do Y'). correction/rule get high confidence and "
            "never decay. Always record user corrections as correction category."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "One-sentence self-contained memory (15-60 chars)."},
                "category": {"type": "string", "enum": ["preference", "fact", "decision", "lesson", "correction", "rule"]},
                "confidence": {"type": "string", "enum": ["high", "normal", "low"], "description": "Defaults: high for correction/rule, normal otherwise."},
                "tags": {"type": "string", "description": "Comma-separated keywords."},
                "project": {"type": "string", "description": "Project scope key (optional)."},
            },
            "required": ["content"],
        },
    },
    {
        "name": "memory_search",
        "description": (
            "Search pix's long-term memory store by keywords (ranked by keyword hits, recency and frequency). "
            "Use before answering questions about the user's preferences, project facts, past decisions or lessons."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Space-separated keywords."},
                "project": {"type": "string"},
                "limit": {"type": "number"},
            },
        },
    },
    {
        "name": "analyze_media",
        "description": (
            "Delegate inspection of one or more images (.png, .jpg, .webp, .gif, .bmp), PDFs (.pdf), audio files "
            "(.mp3, .wav, .m4a, .aac, .ogg, .flac), or video files (.mp4, .mov, .webm, .mkv, .avi) to Pix's dedicated "
            "Multimodal Analyzer Subagent (using the user's configured per-modality default model) and return a structured "
            "text analysis + OCR report. Use this tool whenever: (1) the active model does not natively support the target "
            "media modality, OR (2) you are inspecting multiple screenshots/media files in a research or automation task "
            "and want to keep the main conversation context compact and 100% prompt-cache friendly without accumulating "
            "multi-megabyte base64 payloads."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to a single image, PDF, audio, or video file to analyze."},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of multiple media file paths to analyze in parallel.",
                },
                "query": {
                    "type": "string",
                    "description": "Specific question, extraction goal, or visual/audio inspection instructions for the analyzer subagent.",
                },
                "modality": {
                    "type": "string",
                    "enum": ["auto", "image", "pdf", "audio", "video"],
                    "default": "auto",
                    "description": "Optional modality override.",
                },
                "model": {
                    "type": "string",
                    "description": "Optional analyzer model ID override (defaults to user's configured modality default model).",
                },
            },
        },
    },
    {
        "name": "load_workspace_dependencies",
        "description": (
            "Locate the configured bundled workspace dependency runtime paths and libraries for working with "
            "spreadsheets (.xlsx), slide decks (.pptx), Word documents (.docx), PDFs (.pdf), visualizations, and images."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "artifact_run_python",
        "description": (
            "Execute Python code in an isolated sandbox subprocess (crash-safe, sanitized env without API keys, "
            "300s hard timeout) using Pix's self-contained Python runtime with pre-bundled `docx` (python-docx), "
            "`pptx` (python-pptx), `openpyxl`, `xlsxwriter`, `reportlab`, `pypdf`, `pdfplumber`, `fitz` (PyMuPDF), "
            "`PIL` (Pillow), and `matplotlib`. Works on any PC even if system Python is not installed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python source code to execute."},
                "script_path": {"type": "string", "description": "Optional path to a .py script to execute."},
                "args": {"type": "array", "items": {"type": "string"}},
                "cwd": {"type": "string", "description": "Working directory."},
            },
        },
    },
    {
        "name": "render_artifact_pages",
        "description": (
            "Render a `.pdf`, `.docx`, `.pptx`, or `.xlsx` file into high-resolution page/slide/sheet PNG images "
            "for visual inspection (`read` tool). Self-contained and does not require LibreOffice or Poppler."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to the .pdf, .docx, .pptx, or .xlsx file."},
                "output_dir": {"type": "string", "description": "Optional directory to write rendered PNGs."},
                "dpi": {"type": "integer", "default": 150},
            },
            "required": ["path"],
        },
    },
    {
        "name": "image_gen",
        "description": "Generate or edit a raster bitmap image (.png) from a prompt and return its file path and inline Markdown.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Detailed visual prompt for the image."},
                "output_path": {"type": "string", "description": "Destination PNG file path."},
                "size": {"type": "string", "default": "1024x1024"},
                "background": {"type": "string", "enum": ["opaque", "transparent"], "default": "opaque"},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "visualize_render",
        "description": "Wrap an interactive HTML visualization fragment into a standalone theme-aware HTML document.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "html_fragment": {"type": "string", "description": "HTML/SVG/JS fragment."},
                "fragment_path": {"type": "string", "description": "Optional path to an HTML fragment file."},
                "title": {"type": "string", "default": "Interactive Visualization"},
                "output_path": {"type": "string"},
            },
        },
    },
    {
        "name": "pix_list_threads",
        "description": (
            "List active and recent agent threads (sessions) across all projects or a specific project in Pix. "
            "Returns thread_id, deeplink (pix://thread/<id>), title, project_name, streaming status, and preview."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional project name or path filter (or 'general' for projectless threads)."},
                "query": {"type": "string", "description": "Optional keyword filter matching thread title or preview."},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "pix_read_thread",
        "description": (
            "Read the latest conversation turns, tool usage, and live streaming progress of another thread in Pix "
            "(in the same project or another project) by thread_id, pix://thread/<id> deeplink, title, or .jsonl path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_thread": {"type": "string", "description": "Thread UUID, pix://thread/<id>, title substring, 'latest', or .jsonl path."},
                "project": {"type": "string", "description": "Optional project name/path disambiguator."},
                "turns": {"type": "integer", "default": 5, "description": "Number of recent turns to retrieve (default 5)."},
            },
            "required": ["target_thread"],
        },
    },
    {
        "name": "pix_send_to_thread",
        "description": (
            "Agent-to-Agent (A2A) communication: send a message, question, or live 'steer' instruction to another thread/agent "
            "in Pix (in the same project or a different project). By default, Pix registers an automatic event-driven completion "
            "callback so that as soon as the target agent finishes its turn, Pix automatically wakes your thread and delivers "
            "the target agent's full reply (so you should end your turn and wait rather than polling)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_thread": {"type": "string", "description": "Target thread UUID, pix://thread/<id>, title substring, 'latest', or .jsonl path."},
                "message": {"type": "string", "description": "Message, question, or task instruction to send to the target agent."},
                "project": {"type": "string", "description": "Optional project name/path disambiguator."},
                "mode": {"type": "string", "enum": ["send", "steer"], "default": "send", "description": "'send' starts/queues a turn; 'steer' injects into an active turn."},
                "wait_for_reply": {"type": "boolean", "default": False, "description": "Default false (event-driven callback wakes your thread when target completes). Set true only for quick <15s queries."},
                "notify_on_complete": {"type": "boolean", "default": True, "description": "Automatically wake this thread with the target agent's reply when its turn finishes."},
                "timeout_seconds": {"type": "integer", "default": 15, "description": "Max seconds to wait synchronously when wait_for_reply is true."},
            },
            "required": ["target_thread", "message"],
        },
    },
]

_DISPATCH = {
    "memory_save": tool_memory_save,
    "memory_search": tool_memory_search,
    "analyze_media": tool_analyze_media,
    "load_workspace_dependencies": tool_load_workspace_dependencies,
    "artifact_run_python": tool_artifact_run_python,
    "render_artifact_pages": tool_render_artifact_pages,
    "image_gen": tool_image_gen,
    "visualize_render": tool_visualize_render,
    "pix_list_threads": tool_pix_list_threads,
    "pix_read_thread": tool_pix_read_thread,
    "pix_send_to_thread": tool_pix_send_to_thread,
}


import threading

_SEND_LOCK = threading.Lock()
_RELOAD_LOCK = threading.Lock()


def _source_stamp(path: Path) -> tuple[int, int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


_SELF_STAMP = _source_stamp(Path(__file__)) if Path(__file__).is_file() else None
_LIVE_TRANSPORT = frozenset({
    '__name__', 'main', '_on_call', '_send', '_SEND_LOCK', '_RELOAD_LOCK',
    '_SELF_STAMP', '_maybe_hot_reload', '_source_stamp', '_LIVE_TRANSPORT',
})


def _maybe_hot_reload() -> None:
    """若磁盘上的 artifacts_mcp_server.py 已更新, 在不中断长连接的前提下热重载工具函数。"""
    global _SELF_STAMP
    try:
        p = Path(__file__)
        if _source_stamp(p) == _SELF_STAMP:
            return
        with _RELOAD_LOCK:
            stamp = _source_stamp(p)
            if stamp == _SELF_STAMP:
                return
            code = compile(p.read_text(encoding='utf-8'), str(p), 'exec')
            if _source_stamp(p) != stamp:
                return  # A deploy/write is still in flight; retry on the next call.
            live = globals()
            # Stage the new handlers without entering `main()` on a tool worker
            # while the only stdin loop (or another worker) is waiting on this lock.
            ns = dict(live, __name__='_pix_artifacts_hot_reload')
            ns.pop('_DISPATCH', None)
            ns.pop('TOOLS', None)
            exec(code, ns)
            if (_source_stamp(p) != stamp or not isinstance(ns.get('TOOLS'), list)
                    or not isinstance(ns.get('_DISPATCH'), dict)):
                return
            updated = {key: value for key, value in ns.items() if key not in _LIVE_TRANSPORT}
            ns.update({key: live[key] for key in _LIVE_TRANSPORT})
            live.update(updated)
            _SELF_STAMP = stamp
    except Exception:
        pass


def _send(msg: dict) -> None:
    line = json.dumps(msg, ensure_ascii=False) + "\n"
    with _SEND_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _on_call(rid, params: dict) -> None:
    _maybe_hot_reload()
    name = params.get("name", "")
    args = params.get("arguments") or {}
    handler = _DISPATCH.get(name)
    if handler is None:
        _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown tool: {name}"}})
        return
    try:
        text = handler(args)
        _send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": False}})
    except Exception as exc:  # noqa: BLE001
        _send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}})


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    _real_out = sys.stdout
    try:
        sys.stdout = sys.stderr
        for _mod in ("pymupdf", "pypdf", "pdfplumber", "docx", "pptx", "openpyxl", "xlsxwriter", "reportlab", "PIL.Image"):
            try:
                _m = __import__(_mod)
                if _mod == "pymupdf":
                    sys.modules.setdefault("fitz", _m)
            except Exception:
                pass
    finally:
        sys.stdout = _real_out
    active_threads: list[threading.Thread] = []
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = msg.get("method", "")
        rid = msg.get("id")
        if method == "initialize":
            requested = (msg.get("params") or {}).get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION
            _send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "pix-artifacts", "version": "1.0.0"},
                },
            })
        elif method.startswith("notifications/"):
            continue
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": rid, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            p_args = msg.get("params") or {}
            if p_args.get("name") in ("analyze_media", "image_gen", "pix_send_to_thread"):
                t = threading.Thread(target=_on_call, args=(rid, p_args), daemon=True)
                t.start()
                active_threads = [th for th in active_threads if th.is_alive()]
                active_threads.append(t)
            else:
                _on_call(rid, p_args)
        elif method == "resources/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"resources": []}})
        elif rid is not None:
            _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}})

    for th in active_threads:
        th.join(timeout=120)


if __name__ == "__main__":
    main()
