"""Offline pure-Python SVG renderer for Mermaid, PlantUML, and Graphviz DOT diagrams."""

from __future__ import annotations

import base64
from collections import OrderedDict
from dataclasses import dataclass
from html import escape
import math
import unicodedata

import uml_parser

_PAL = {
    "bg": "#f8fafc",
    "card_border": "#cbd5e1",
    "node_bg": "#ffffff",
    "node_hdr": "#e8f0fe",
    "node_border": "#475569",
    "cluster_bg": "rgba(226, 232, 240, 0.55)",
    "cluster_border": "#64748b",
    "frag_border": "#64748b",
    "note_bg": "#fef9c3",
    "note_border": "#ca8a04",
    "text": "#0f172a",
    "subtext": "#1e293b",
    "muted": "#475569",
    "edge": "#334155",
    "lifeline": "#64748b",
    "act_bg": "#dbeafe",
    "act_border": "#2563eb",
    "pill_bg": "#ffffff",
    "pill_border": "#94a3b8",
    "accent": "#1d4ed8",
    "pub": "#15803d",
    "priv": "#b91c1c",
    "prot": "#b45309",
}

_SVG_CACHE: OrderedDict[tuple[str, str], dict] = OrderedDict()
_MAX_CACHE = 128


@dataclass
class _Pt:
    x: float
    y: float


@dataclass
class _Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def left(self) -> float:
        return self.x

    @property
    def top(self) -> float:
        return self.y

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w * 0.5

    @property
    def cy(self) -> float:
        return self.y + self.h * 0.5

    def adjusted(self, dx0: float, dy0: float, dx1: float, dy1: float) -> "_Rect":
        return _Rect(self.x + dx0, self.y + dy0, self.w - dx0 + dx1, self.h - dy0 + dy1)

    def translated(self, dx: float, dy: float) -> "_Rect":
        return _Rect(self.x + dx, self.y + dy, self.w, self.h)

    def intersects(self, other: "_Rect") -> bool:
        return not (
            self.right <= other.left
            or other.right <= self.left
            or self.bottom <= other.top
            or other.bottom <= self.top
        )


def _char_units(ch: str) -> float:
    eaw = unicodedata.east_asian_width(ch)
    if eaw in ("W", "F"):
        return 1.04
    if ch in "ilI1.,:;!|'\"`":
        return 0.34
    if ch in "MW@#%&":
        return 0.82
    if ch.isupper():
        return 0.68
    return 0.56


def _text_w(text: str, px: float = 12.0, bold: bool = False, mono: bool = False, italic: bool = False) -> float:
    if not text:
        return 0.0
    scale = (0.64 * len(text)) if mono else sum(_char_units(ch) for ch in text)
    return scale * px * (1.06 if bold else (1.02 if italic else 1.0))


def _lines_dims(text: str, px: float = 12.0, bold: bool = False, mono: bool = False) -> tuple[float, float]:
    lines = (text or "").split("\n")
    w = max((_text_w(ln, px, bold, mono) for ln in lines), default=0.0)
    h = len(lines) * (px * 1.38)
    return w, h


def _svg_text(
    x: float,
    y: float,
    text: str,
    *,
    px: float = 12.0,
    fill: str = _PAL["text"],
    bold: bool = False,
    italic: bool = False,
    mono: bool = False,
    anchor: str = "middle",
) -> str:
    lines = (text or "").split("\n")
    lh = px * 1.36
    y0 = y - (len(lines) - 1) * lh * 0.5
    font = '"Cascadia Code","Consolas",monospace' if mono else '"Segoe UI","Microsoft YaHei UI",sans-serif'
    weight = ' font-weight="700"' if bold else ""
    style = ' font-style="italic"' if italic else ""
    parts = [
        f'<text x="{x:.1f}" y="{y0:.1f}" font-family={font} font-size="{px:.1f}"{weight}{style}'
        f' fill="{fill}" text-anchor="{anchor}" dominant-baseline="central">'
    ]
    for idx, ln in enumerate(lines):
        dy = "" if idx == 0 else f' dy="{lh:.1f}"'
        parts.append(f'<tspan x="{x:.1f}"{dy}>{escape(ln)}</tspan>')
    parts.append("</text>")
    return "".join(parts)


def _arrowhead_svg(tip: _Pt, angle: float, kind: str, size: float = 9.5) -> str:
    if not kind or kind == "none":
        return ""
    ux, uy = math.cos(angle), math.sin(angle)
    px, py = -uy, ux
    b1 = _Pt(tip.x - ux * size + px * size * 0.52, tip.y - uy * size + py * size * 0.52)
    b2 = _Pt(tip.x - ux * size - px * size * 0.52, tip.y - uy * size - py * size * 0.52)
    c = _PAL["edge"]
    if kind in ("arrow", "filled"):
        return f'<polygon points="{tip.x:.1f},{tip.y:.1f} {b1.x:.1f},{b1.y:.1f} {b2.x:.1f},{b2.y:.1f}" fill="{c}"/>'
    if kind in ("open", "async"):
        s = f'<polyline points="{b1.x:.1f},{b1.y:.1f} {tip.x:.1f},{tip.y:.1f}'
        if kind == "open":
            s += f' {b2.x:.1f},{b2.y:.1f}'
        return s + f'" fill="none" stroke="{c}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>'
    if kind == "triangle":
        t1 = _Pt(tip.x - ux * size * 1.25 + px * size * 0.65, tip.y - uy * size * 1.25 + py * size * 0.65)
        t2 = _Pt(tip.x - ux * size * 1.25 - px * size * 0.65, tip.y - uy * size * 1.25 - py * size * 0.65)
        return (
            f'<polygon points="{tip.x:.1f},{tip.y:.1f} {t1.x:.1f},{t1.y:.1f} {t2.x:.1f},{t2.y:.1f}"'
            f' fill="{_PAL["bg"]}" stroke="{c}" stroke-width="1.6" stroke-linejoin="round"/>'
        )
    if kind in ("diamond_filled", "diamond_hollow"):
        mid = _Pt(tip.x - ux * size * 0.72, tip.y - uy * size * 0.72)
        back = _Pt(tip.x - ux * size * 1.44, tip.y - uy * size * 1.44)
        s1 = _Pt(mid.x + px * size * 0.52, mid.y + py * size * 0.52)
        s2 = _Pt(mid.x - px * size * 0.52, mid.y - py * size * 0.52)
        fill = c if kind == "diamond_filled" else _PAL["bg"]
        return (
            f'<polygon points="{tip.x:.1f},{tip.y:.1f} {s1.x:.1f},{s1.y:.1f}'
            f' {back.x:.1f},{back.y:.1f} {s2.x:.1f},{s2.y:.1f}"'
            f' fill="{fill}" stroke="{c}" stroke-width="1.5" stroke-linejoin="round"/>'
        )
    if kind == "cross":
        cx, cy = tip.x - ux * 5.0, tip.y - uy * 5.0
        return (
            f'<path d="M{cx-4.5:.1f},{cy-4.5:.1f} L{cx+4.5:.1f},{cy+4.5:.1f}'
            f' M{cx-4.5:.1f},{cy+4.5:.1f} L{cx+4.5:.1f},{cy-4.5:.1f}"'
            f' stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
        )
    if kind == "er_one":
        bx, by = tip.x - ux * 7.0, tip.y - uy * 7.0
        return (
            f'<line x1="{bx+px*5:.1f}" y1="{by+py*5:.1f}" x2="{bx-px*5:.1f}" y2="{by-py*5:.1f}"'
            f' stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
        )
    if kind == "er_many":
        fx, fy = tip.x - ux * 10.0, tip.y - uy * 10.0
        return (
            f'<path d="M{fx:.1f},{fy:.1f} L{tip.x+px*5.5:.1f},{tip.y+py*5.5:.1f}'
            f' M{fx:.1f},{fy:.1f} L{tip.x-px*5.5:.1f},{tip.y-py*5.5:.1f}"'
            f' stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
        )
    return ""


def _seq_participant_svg(cx: float, top_y: float, w: float, h: float, pt: uml_parser.SeqParticipant) -> str:
    out: list[str] = []
    if pt.kind == "actor":
        head_r, head_cy = 7.0, top_y + 10.0
        out.append(f'<circle cx="{cx:.1f}" cy="{head_cy:.1f}" r="{head_r}" fill="{_PAL["node_hdr"]}" stroke="{_PAL["node_border"]}" stroke-width="1.6"/>')
        out.append(f'<line x1="{cx:.1f}" y1="{head_cy+head_r:.1f}" x2="{cx:.1f}" y2="{head_cy+22:.1f}" stroke="{_PAL["node_border"]}" stroke-width="1.6" stroke-linecap="round"/>')
        out.append(f'<line x1="{cx-10:.1f}" y1="{head_cy+12:.1f}" x2="{cx+10:.1f}" y2="{head_cy+12:.1f}" stroke="{_PAL["node_border"]}" stroke-width="1.6" stroke-linecap="round"/>')
        out.append(f'<line x1="{cx:.1f}" y1="{head_cy+22:.1f}" x2="{cx-9:.1f}" y2="{head_cy+33:.1f}" stroke="{_PAL["node_border"]}" stroke-width="1.6" stroke-linecap="round"/>')
        out.append(f'<line x1="{cx:.1f}" y1="{head_cy+22:.1f}" x2="{cx+9:.1f}" y2="{head_cy+33:.1f}" stroke="{_PAL["node_border"]}" stroke-width="1.6" stroke-linecap="round"/>')
        out.append(_svg_text(cx, top_y + 42.0 + (h - 42.0) * 0.5, pt.label, px=13.0, bold=True))
    elif pt.kind in ("database", "queue"):
        x0, x1 = cx - w * 0.5, cx + w * 0.5
        cap_h = 9.0
        out.append(
            f'<path d="M{x0:.1f},{top_y+cap_h*0.5:.1f} L{x0:.1f},{top_y+h-cap_h*0.5:.1f}'
            f' A{w*0.5:.1f},{cap_h*0.5:.1f} 0 0 0 {x1:.1f},{top_y+h-cap_h*0.5:.1f}'
            f' L{x1:.1f},{top_y+cap_h*0.5:.1f} Z" fill="{_PAL["node_bg"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5"/>'
        )
        out.append(f'<ellipse cx="{cx:.1f}" cy="{top_y+cap_h*0.5:.1f}" rx="{w*0.5:.1f}" ry="{cap_h*0.5:.1f}" fill="{_PAL["node_hdr"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5"/>')
        out.append(_svg_text(cx, top_y + 9.0 + (h - 11.0) * 0.5, pt.label, px=13.0, bold=True))
    else:
        out.append(f'<rect x="{cx-w*0.5:.1f}" y="{top_y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="7" fill="{_PAL["node_bg"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5"/>')
        out.append(_svg_text(cx, top_y + h * 0.5, pt.label, px=13.0, bold=True))
    return "".join(out)


def render_sequence_svg(sm: uml_parser.SequenceModel) -> str:
    parts = sm.participants
    n = len(parts)
    idx_map = {pt.id: i for i, pt in enumerate(parts)}
    box_ws: list[float] = []
    max_box_h = 58.0 if any(pt.kind == "actor" for pt in parts) else 40.0
    for pt in parts:
        lw, lh = _lines_dims(pt.label, 13.0, bold=True)
        box_ws.append(max(96.0, lw + 28.0))
        max_box_h = max(max_box_h, lh + (42.0 if pt.kind == "actor" else 18.0))

    gaps = [max(132.0, (box_ws[i] + box_ws[i + 1]) * 0.5 + 36.0) for i in range(max(0, n - 1))]
    right_extra = 28.0
    msg_seq = 0
    for ev in sm.events:
        if ev.kind == "message" and ev.src in idx_map and ev.dst in idx_map:
            if sm.autonumber:
                msg_seq += 1
            lbl = f"{msg_seq}. {ev.text}" if (sm.autonumber and ev.text) else ev.text
            tw = _lines_dims(lbl, 12.0)[0] + 34.0
            i0, i1 = idx_map[ev.src], idx_map[ev.dst]
            if i0 == i1:
                right_extra = max(right_extra, tw + 52.0 if i0 == n - 1 else 28.0)
                if i0 + 1 < n:
                    gaps[i0] = max(gaps[i0], tw + 56.0)
            else:
                lo, hi = min(i0, i1), max(i0, i1)
                cur_span = sum(gaps[lo:hi])
                if tw > cur_span:
                    add = (tw - cur_span) / float(hi - lo)
                    for k in range(lo, hi):
                        gaps[k] += add

    pad_x, pad_y = 26.0, 22.0
    xs = [pad_x + (box_ws[0] * 0.5 if box_ws else 60.0)]
    for g in gaps:
        xs.append(xs[-1] + g)
    total_w = (xs[-1] + (box_ws[-1] * 0.5 if box_ws else 60.0) + right_extra + pad_x) if xs else 320.0
    title_h = 30.0 if sm.title else 0.0
    top_box_y = pad_y + title_h
    cur_y = top_box_y + max_box_h + 22.0

    act_stacks: dict[str, list[float]] = {pt.id: [] for pt in parts}
    act_rects: list[tuple[str, float, float, int]] = []
    frag_stack: list[dict] = []
    frags: list[dict] = []
    drawn: list[tuple[float, float, uml_parser.SeqEvent, int]] = []
    m_num = 0

    for ev in sm.events:
        if ev.kind == "activate" and ev.src in act_stacks:
            act_stacks[ev.src].append(cur_y)
        elif ev.kind == "deactivate" and ev.src in act_stacks and act_stacks[ev.src]:
            y0 = act_stacks[ev.src].pop()
            act_rects.append((ev.src, y0, max(y0 + 14.0, cur_y), len(act_stacks[ev.src])))
        elif ev.kind == "fragment_start":
            frag_stack.append({"kw": ev.src, "label": ev.text, "y0": cur_y - 4.0, "dividers": [], "depth": len(frag_stack)})
            cur_y += 28.0
        elif ev.kind == "fragment_else" and frag_stack:
            frag_stack[-1]["dividers"].append((cur_y + 4.0, ev.text))
            cur_y += 26.0
        elif ev.kind == "fragment_end" and frag_stack:
            fg = frag_stack.pop()
            fg["y1"] = cur_y + 6.0
            frags.append(fg)
            cur_y += 14.0
        elif ev.kind == "divider":
            drawn.append((cur_y, cur_y + 28.0, ev, 0))
            cur_y += 34.0
        elif ev.kind == "note":
            nh = _lines_dims(ev.text, 12.0)[1] + 14.0
            drawn.append((cur_y, cur_y + nh, ev, 0))
            cur_y += nh + 12.0
        elif ev.kind == "message":
            if sm.autonumber:
                m_num += 1
            lh = _lines_dims(ev.text, 12.0)[1] if ev.text else 0.0
            row_h = max(36.0, lh + 22.0) if ev.src == ev.dst else max(30.0, lh + 16.0)
            y_line = cur_y + lh + 8.0
            if ev.activate_dst and ev.dst in act_stacks:
                act_stacks[ev.dst].append(y_line)
            drawn.append((cur_y, y_line, ev, m_num))
            cur_y += row_h
            if ev.deactivate_src and ev.src in act_stacks and act_stacks[ev.src]:
                y0 = act_stacks[ev.src].pop()
                act_rects.append((ev.src, y0, max(y0 + 14.0, y_line), len(act_stacks[ev.src])))

    while frag_stack:
        fg = frag_stack.pop()
        fg["y1"] = cur_y + 6.0
        frags.append(fg)
    for pid, stk in act_stacks.items():
        while stk:
            y0 = stk.pop()
            act_rects.append((pid, y0, max(y0 + 16.0, cur_y - 6.0), len(stk)))

    bot_box_y = cur_y + 10.0
    total_h = bot_box_y + max_box_h + pad_y
    out: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w:.1f} {total_h:.1f}" width="{total_w:.0f}" height="{total_h:.0f}">',
        f'<rect x="0.6" y="0.6" width="{total_w-1.2:.1f}" height="{total_h-1.2:.1f}" rx="12" fill="{_PAL["bg"]}" stroke="{_PAL["card_border"]}" stroke-width="1.2"/>',
    ]
    if sm.title:
        out.append(_svg_text(total_w * 0.5, pad_y + 9.0, sm.title, px=15.0, bold=True))

    for i, pt in enumerate(parts):
        out.append(f'<line x1="{xs[i]:.1f}" y1="{top_box_y+max_box_h:.1f}" x2="{xs[i]:.1f}" y2="{bot_box_y:.1f}" stroke="{_PAL["lifeline"]}" stroke-width="1.25" stroke-dasharray="5 4"/>')
        out.append(_seq_participant_svg(xs[i], top_box_y, box_ws[i], max_box_h, pt))
        out.append(_seq_participant_svg(xs[i], bot_box_y, box_ws[i], max_box_h, pt))

    for fg in sorted(frags, key=lambda d: d["depth"]):
        inset = fg["depth"] * 8.0
        fx0 = (xs[0] - box_ws[0] * 0.5 - 10.0 + inset) if xs else pad_x
        fx1 = (xs[-1] + box_ws[-1] * 0.5 + 10.0 - inset) if xs else total_w - pad_x
        fw, fh = max(80.0, fx1 - fx0), max(28.0, fg["y1"] - fg["y0"])
        out.append(f'<rect x="{fx0:.1f}" y="{fg["y0"]:.1f}" width="{fw:.1f}" height="{fh:.1f}" rx="5" fill="none" stroke="{_PAL["frag_border"]}" stroke-width="1.2"/>')
        tag_w = max(38.0, _text_w(fg["kw"], 11.0, bold=True, mono=True) + 16.0)
        fy0 = fg["y0"]
        out.append(
            f'<polygon points="{fx0:.1f},{fy0:.1f} {fx0+tag_w:.1f},{fy0:.1f} {fx0+tag_w:.1f},{fy0+13:.1f}'
            f' {fx0+tag_w-6:.1f},{fy0+19:.1f} {fx0:.1f},{fy0+19:.1f}" fill="{_PAL["node_hdr"]}" stroke="{_PAL["frag_border"]}" stroke-width="1.1"/>'
        )
        out.append(_svg_text(fx0 + tag_w * 0.5, fy0 + 9.5, fg["kw"], px=11.0, fill=_PAL["accent"], bold=True, mono=True))
        if fg["label"]:
            g_str = f"[{fg['label']}]"
            gw = _text_w(g_str, 12.0) + 10.0
            out.append(f'<rect x="{fx0+tag_w+6:.1f}" y="{fy0+2:.1f}" width="{gw:.1f}" height="18" rx="4" fill="{_PAL["bg"]}"/>')
            out.append(_svg_text(fx0 + tag_w + 6 + gw * 0.5, fy0 + 11.0, g_str, px=12.0, fill=_PAL["subtext"]))
        for div_y, div_txt in fg["dividers"]:
            out.append(f'<line x1="{fx0:.1f}" y1="{div_y:.1f}" x2="{fx1:.1f}" y2="{div_y:.1f}" stroke="{_PAL["frag_border"]}" stroke-width="1.1" stroke-dasharray="4 4"/>')
            if div_txt:
                d_str = f"[{div_txt}]"
                dw_g = _text_w(d_str, 12.0) + 10.0
                out.append(f'<rect x="{fx0+8:.1f}" y="{div_y+3:.1f}" width="{dw_g:.1f}" height="18" rx="4" fill="{_PAL["bg"]}"/>')
                out.append(_svg_text(fx0 + 8 + dw_g * 0.5, div_y + 12.0, d_str, px=12.0, fill=_PAL["subtext"]))

    for pid, ay0, ay1, depth in act_rects:
        if pid in idx_map:
            ax = xs[idx_map[pid]] - 5.0 + depth * 4.0
            out.append(f'<rect x="{ax:.1f}" y="{ay0:.1f}" width="10" height="{ay1-ay0:.1f}" rx="2" fill="{_PAL["act_bg"]}" stroke="{_PAL["act_border"]}" stroke-width="1.2"/>')

    for y_top, y_line, ev, seq_no in drawn:
        if ev.kind == "divider":
            out.append(f'<line x1="{pad_x:.1f}" y1="{y_top+14:.1f}" x2="{total_w-pad_x:.1f}" y2="{y_top+14:.1f}" stroke="{_PAL["frag_border"]}" stroke-width="1.2"/>')
            dw = _text_w(ev.text, 12.0) + 24.0
            out.append(f'<rect x="{(total_w-dw)*0.5:.1f}" y="{y_top+3:.1f}" width="{dw:.1f}" height="22" rx="11" fill="{_PAL["node_hdr"]}" stroke="{_PAL["frag_border"]}" stroke-width="1.1"/>')
            out.append(_svg_text(total_w * 0.5, y_top + 14.0, ev.text, px=12.0))
        elif ev.kind == "note":
            i0, i1 = idx_map.get(ev.src, 0), idx_map.get(ev.dst, idx_map.get(ev.src, 0))
            nw = _lines_dims(ev.text, 12.0)[0] + 24.0
            nh = y_line - y_top
            if ev.note_pos == "left":
                nx = max(8.0, xs[i0] - nw - 14.0)
            elif ev.note_pos == "right":
                nx = xs[i0] + 14.0
            else:
                lo_x, hi_x = xs[min(i0, i1)], xs[max(i0, i1)]
                nw = max(nw, (hi_x - lo_x) + 64.0)
                nx = (lo_x + hi_x) * 0.5 - nw * 0.5
            fold = 9.0
            out.append(
                f'<polygon points="{nx:.1f},{y_top:.1f} {nx+nw-fold:.1f},{y_top:.1f} {nx+nw:.1f},{y_top+fold:.1f}'
                f' {nx+nw:.1f},{y_top+nh:.1f} {nx:.1f},{y_top+nh:.1f}" fill="{_PAL["note_bg"]}" stroke="{_PAL["note_border"]}" stroke-width="1.2"/>'
            )
            out.append(f'<polyline points="{nx+nw-fold:.1f},{y_top:.1f} {nx+nw-fold:.1f},{y_top+fold:.1f} {nx+nw:.1f},{y_top+fold:.1f}" fill="none" stroke="{_PAL["note_border"]}" stroke-width="1.2"/>')
            out.append(_svg_text(nx + nw * 0.5, y_top + nh * 0.5, ev.text, px=12.0))
        elif ev.kind == "message" and ev.src in idx_map and ev.dst in idx_map:
            x0, x1 = xs[idx_map[ev.src]], xs[idx_map[ev.dst]]
            lbl = f"{seq_no}. {ev.text}" if (sm.autonumber and ev.text) else ev.text
            dash = ' stroke-dasharray="5 4"' if ev.line_style == "dashed" else ""
            if idx_map[ev.src] == idx_map[ev.dst]:
                loop_w, loop_h = 34.0, 18.0
                sx = x0 + 5.0
                out.append(f'<path d="M{sx:.1f},{y_line-6:.1f} L{sx+loop_w:.1f},{y_line-6:.1f} L{sx+loop_w:.1f},{y_line-6+loop_h:.1f} L{sx+2:.1f},{y_line-6+loop_h:.1f}" fill="none" stroke="{_PAL["edge"]}" stroke-width="1.6"{dash}/>')
                out.append(_arrowhead_svg(_Pt(sx + 2.0, y_line - 6.0 + loop_h), math.pi, ev.arrow_head, 9.0))
                if lbl:
                    tw_s, lh_s = _lines_dims(lbl, 12.0)
                    out.append(f'<rect x="{sx+loop_w+6:.1f}" y="{y_line-6+(loop_h-max(18.0,lh_s+4))*0.5:.1f}" width="{tw_s+10:.1f}" height="{max(18.0,lh_s+4):.1f}" rx="4" fill="{_PAL["bg"]}"/>')
                    out.append(_svg_text(sx + loop_w + 11.0, y_line - 6.0 + loop_h * 0.5, lbl, px=12.0, anchor="start"))
            else:
                ds = 1.0 if x1 > x0 else -1.0
                sx, ex = x0 + ds * 5.0, x1 - ds * 5.0
                out.append(f'<line x1="{sx:.1f}" y1="{y_line:.1f}" x2="{ex:.1f}" y2="{y_line:.1f}" stroke="{_PAL["edge"]}" stroke-width="1.6"{dash}/>')
                out.append(_arrowhead_svg(_Pt(ex, y_line), 0.0 if ds > 0 else math.pi, ev.arrow_head, 9.5))
                if lbl:
                    tw = _lines_dims(lbl, 12.0)[0] + 12.0
                    lh = max(16.0, y_line - y_top - 4.0)
                    mx = (sx + ex) * 0.5
                    out.append(f'<rect x="{mx-tw*0.5:.1f}" y="{y_top+1:.1f}" width="{tw:.1f}" height="{lh:.1f}" rx="4" fill="{_PAL["bg"]}"/>')
                    out.append(_svg_text(mx, y_top + 1.0 + lh * 0.5, lbl, px=12.0))
    out.append("</svg>")
    return "".join(out)


def _measure_node(node: uml_parser.GraphNode) -> tuple[float, float]:
    if node.shape in ("bullseye_start", "bullseye_end"):
        return 24.0, 24.0
    if node.shape == "fork_bar":
        return 96.0, 10.0
    tw, th = _lines_dims(node.label or node.id, 13.0, bold=True)
    if node.shape == "class":
        sw = (_text_w(f"«{node.stereotype}»", 11.0, italic=True) + 24.0) if node.stereotype else 0.0
        fw = max((_text_w(s, 11.5, mono=True) + 32.0 for s in node.fields), default=0.0)
        mw = max((_text_w(s, 11.5, mono=True) + 32.0 for s in node.methods), default=0.0)
        w = max(128.0, tw + 34.0, sw, fw, mw)
        hdr_h = th + (17.0 if node.stereotype else 0.0) + 16.0
        fh = (len(node.fields) * 19.0 + 10.0) if node.fields else (8.0 if node.methods else 0.0)
        mh = (len(node.methods) * 19.0 + 10.0) if node.methods else 0.0
        return w, hdr_h + fh + mh
    if node.fields:
        fw = max((_text_w(s, 11.5, mono=True) + 24.0 for s in node.fields), default=0.0)
        return max(110.0, tw + 30.0, fw), th + 14.0 + len(node.fields) * 18.0 + 10.0
    if node.shape == "diamond":
        return max(96.0, tw * 1.55 + 38.0), max(54.0, th * 1.55 + 26.0)
    if node.shape == "circle":
        d = max(48.0, tw + 22.0, th + 20.0)
        return d, d
    if node.shape == "actor":
        return max(76.0, tw + 20.0), th + 48.0
    if node.shape == "component":
        return max(118.0, tw + 44.0), max(44.0, th + 22.0)
    if node.shape == "cylinder":
        return max(100.0, tw + 30.0), max(52.0, th + 28.0)
    if node.shape == "stadium":
        return max(96.0, tw + 36.0), max(38.0, th + 18.0)
    return max(94.0, tw + 28.0), max(38.0, th + 18.0)


def _clip_pt(rect: _Rect, shape: str, out: _Pt) -> _Pt:
    dx, dy = out.x - rect.cx, out.y - rect.cy
    if abs(dx) < 1e-4 and abs(dy) < 1e-4:
        return _Pt(rect.cx, rect.bottom)
    hw, hh = rect.w * 0.5, rect.h * 0.5
    if shape in ("circle", "bullseye_start", "bullseye_end"):
        r = min(hw, hh)
        dist = math.hypot(dx, dy)
        return _Pt(rect.cx + dx / dist * r, rect.cy + dy / dist * r)
    if shape == "diamond":
        denom = abs(dx) / max(1.0, hw) + abs(dy) / max(1.0, hh)
        t = 1.0 / max(1e-4, denom)
        return _Pt(rect.cx + dx * t, rect.cy + dy * t)
    t = min(hw / abs(dx) if abs(dx) > 1e-4 else 1e9, hh / abs(dy) if abs(dy) > 1e-4 else 1e9)
    return _Pt(rect.cx + dx * t, rect.cy + dy * t)


def _layout_sugiyama(gm: uml_parser.GraphModel, sizes: dict[str, tuple[float, float]]) -> tuple[dict[str, _Rect], dict[int, list[_Pt]], float, float]:
    horiz = gm.direction in ("LR", "RL")
    rev_dir = gm.direction in ("BT", "RL")
    nids = list(gm.nodes.keys())
    if not nids:
        return {}, {}, 200.0, 120.0

    adj: dict[str, list[tuple[str, int]]] = {nid: [] for nid in nids}
    for ei, e in enumerate(gm.edges):
        if e.src != e.dst and e.src in adj and e.dst in adj:
            adj[e.src].append((e.dst, ei))
    vis: dict[str, int] = {}
    back: set[int] = set()

    def _dfs(u: str) -> None:
        vis[u] = 1
        for v, ei in adj[u]:
            if vis.get(v, 0) == 1:
                back.add(ei)
            elif vis.get(v, 0) == 0:
                _dfs(v)
        vis[u] = 2

    for nid in nids:
        if vis.get(nid, 0) == 0:
            _dfs(nid)

    dag: list[tuple[str, str, int]] = []
    indeg = {nid: 0 for nid in nids}
    out_m: dict[str, list[str]] = {nid: [] for nid in nids}
    in_m: dict[str, list[str]] = {nid: [] for nid in nids}
    for ei, e in enumerate(gm.edges):
        if e.src == e.dst or e.src not in indeg or e.dst not in indeg:
            continue
        u, v = (e.dst, e.src) if ei in back else (e.src, e.dst)
        dag.append((u, v, ei))
        out_m[u].append(v)
        in_m[v].append(u)
        indeg[v] += 1

    rank = {nid: 0 for nid in nids}
    q = [nid for nid in nids if indeg[nid] == 0]
    rem = dict(indeg)
    order: list[str] = []
    while q:
        u = q.pop(0)
        order.append(u)
        for v in out_m[u]:
            rank[v] = max(rank[v], rank[u] + 1)
            rem[v] -= 1
            if rem[v] == 0:
                q.append(v)
    for nid in nids:
        if nid not in order:
            order.append(nid)
    for u in reversed(order):
        if out_m[u] and not in_m[u]:
            mc = min(rank[v] for v in out_m[u])
            if mc > 1:
                rank[u] = mc - 1

    all_sizes = dict(sizes)
    layers: dict[int, list[str]] = {}
    for nid, r in rank.items():
        layers.setdefault(r, []).append(nid)
    l_nbrs: dict[str, list[str]] = {nid: [] for nid in nids}
    u_nbrs: dict[str, list[str]] = {nid: [] for nid in nids}
    chains: dict[int, list[str]] = {}
    for u, v, ei in dag:
        ru, rv = rank[u], rank[v]
        if rv <= ru + 1:
            chains[ei] = [u, v]
            l_nbrs[u].append(v)
            u_nbrs[v].append(u)
        else:
            ch = [u]
            prev = u
            e_obj = gm.edges[ei]
            ew, eh = _lines_dims(e_obj.label, 11.5)
            mid_r = (ru + rv) // 2
            for rm in range(ru + 1, rv):
                did = f"__dum_{ei}_{rm}"
                rank[did] = rm
                all_sizes[did] = (max(44.0, ew + 34.0), max(26.0, eh + 16.0)) if (rm == mid_r and e_obj.label) else (36.0, 22.0)
                layers.setdefault(rm, []).append(did)
                l_nbrs[did] = []
                u_nbrs[did] = [prev]
                l_nbrs[prev].append(did)
                ch.append(did)
                prev = did
            l_nbrs[prev].append(v)
            u_nbrs[v].append(prev)
            ch.append(v)
            chains[ei] = ch

    ranks = list(range(max(layers.keys(), default=0) + 1))
    for _ in range(12):
        for r in ranks[1:]:
            pp = {nid: i for i, nid in enumerate(layers.get(r - 1, []))}
            cp = {nid: i for i, nid in enumerate(layers.get(r, []))}
            layers[r].sort(key=lambda nid, c=cp, p=pp: (
                sum(p[x] for x in u_nbrs[nid] if x in p) / max(1, sum(1 for x in u_nbrs[nid] if x in p))
                if any(x in p for x in u_nbrs[nid]) else float(c.get(nid, 0)),
                gm.nodes[nid].cluster if nid in gm.nodes else "",
            ))
        for r in reversed(ranks[:-1]):
            np = {nid: i for i, nid in enumerate(layers.get(r + 1, []))}
            cp = {nid: i for i, nid in enumerate(layers.get(r, []))}
            layers[r].sort(key=lambda nid, c=cp, p=np: (
                sum(p[x] for x in l_nbrs[nid] if x in p) / max(1, sum(1 for x in l_nbrs[nid] if x in p))
                if any(x in p for x in l_nbrs[nid]) else float(c.get(nid, 0)),
                gm.nodes[nid].cluster if nid in gm.nodes else "",
            ))

    if rev_dir:
        ranks = list(reversed(ranks))
    max_lbl_sec = max(((_lines_dims(e.label, 11.5)[1] + 14.0 if horiz else _lines_dims(e.label, 11.5)[0] + 22.0)
                       for e in gm.edges if e.label and e.src != e.dst), default=0.0)
    node_gap = max(48.0, max_lbl_sec * 0.85)
    base_rg = 76.0
    l_spans: dict[int, float] = {}
    l_secs: dict[int, float] = {}
    for r in ranks:
        items = layers.get(r, [])
        l_spans[r] = max(((all_sizes[x][0] if horiz else all_sizes[x][1]) for x in items), default=40.0)
        l_secs[r] = sum((all_sizes[x][1] if horiz else all_sizes[x][0]) for x in items) + max(0, len(items) - 1) * node_gap

    rgaps = {r: base_rg for r in ranks}
    for e in gm.edges:
        if e.label and e.src in rank and e.dst in rank and e.src != e.dst:
            ew, eh = _lines_dims(e.label, 11.5)
            need = (ew + 60.0) if horiz else max(base_rg, eh + 54.0)
            r_lo = min(rank[e.src], rank[e.dst])
            if r_lo in rgaps:
                rgaps[r_lo] = max(rgaps[r_lo], need)

    pad_outer = 34.0
    max_sec = max(l_secs.values(), default=160.0)
    p_centers: dict[int, float] = {}
    cur_p = pad_outer
    for r in ranks:
        p_centers[r] = cur_p + l_spans[r] * 0.5
        cur_p += l_spans[r] + rgaps.get(r, base_rg)
    tot_p = cur_p - base_rg + pad_outer
    tot_s = max_sec + 2 * pad_outer + (68.0 if any(e.src == e.dst for e in gm.edges) else 0.0)

    centers: dict[str, _Pt] = {}
    for r in ranks:
        items = layers.get(r, [])
        cur_s = pad_outer + (max_sec - l_secs[r]) * 0.5
        for nid in items:
            w, h = all_sizes[nid]
            sd = h if horiz else w
            centers[nid] = _Pt(p_centers[r], cur_s + sd * 0.5) if horiz else _Pt(cur_s + sd * 0.5, p_centers[r])
            cur_s += sd + node_gap

    rects = {nid: _Rect(centers[nid].x - sizes[nid][0] * 0.5, centers[nid].y - sizes[nid][1] * 0.5, sizes[nid][0], sizes[nid][1]) for nid in nids}
    wps: dict[int, list[_Pt]] = {}
    for ei, _e in enumerate(gm.edges):
        if ei in chains:
            pts = [centers[cid] for cid in chains[ei] if cid in centers]
            wps[ei] = list(reversed(pts)) if ei in back else pts
    return rects, wps, (tot_p if horiz else tot_s), (tot_s if horiz else tot_p)


def _layout_compound(gm: uml_parser.GraphModel, sizes: dict[str, tuple[float, float]]) -> tuple[dict[str, _Rect], dict[int, list[_Pt]], dict[str, _Rect], float, float]:
    active = {cid: cl for cid, cl in gm.clusters.items() if any(nid in gm.nodes for nid in cl.node_ids)}
    if not active:
        rects, wps, tw, th = _layout_sugiyama(gm, sizes)
        return rects, wps, {}, tw, th

    node_cl: dict[str, str] = {}
    for cid, cl in active.items():
        for nid in cl.node_ids:
            if nid in gm.nodes and nid not in node_cl:
                node_cl[nid] = cid

    sub_layouts: dict[str, tuple[dict[str, _Rect], dict[int, list[_Pt]], float, float, float, float]] = {}
    outer = uml_parser.GraphModel(kind=gm.kind, direction=gm.direction, title=gm.title)
    outer_sizes: dict[str, tuple[float, float]] = {}
    pad_x, pad_top, pad_bot = 18.0, 34.0, 16.0
    for cid, cl in active.items():
        s_nodes = [nid for nid in cl.node_ids if node_cl.get(nid) == cid]
        s_set = set(s_nodes)
        sgm = uml_parser.GraphModel(kind=gm.kind, direction=cl.direction or gm.direction)
        for nid in s_nodes:
            sgm.nodes[nid] = gm.nodes[nid]
        s_emap: list[int] = []
        for ei, e in enumerate(gm.edges):
            if e.src in s_set and e.dst in s_set:
                sgm.edges.append(e)
                s_emap.append(ei)
        sr, swp, _, _ = _layout_sugiyama(sgm, {nid: sizes[nid] for nid in s_nodes})
        if not sr:
            continue
        min_x = min(r.left for r in sr.values())
        min_y = min(r.top for r in sr.values())
        cw = max(r.right for r in sr.values()) - min_x
        ch = max(r.bottom for r in sr.values()) - min_y
        bw = max(cw + 2 * pad_x, _text_w(cl.label or cid, 12.0, bold=True) + 28.0)
        bh = ch + pad_top + pad_bot
        nr = {nid: _Rect(r.x - min_x, r.y - min_y, r.w, r.h) for nid, r in sr.items()}
        nwp = {s_emap[li]: [_Pt(pt.x - min_x, pt.y - min_y) for pt in swp[li]] for li in range(len(s_emap)) if li in swp}
        sub_layouts[cid] = (nr, nwp, cw, ch, bw, bh)
        sid = f"__cl__{cid}"
        outer.nodes[sid] = uml_parser.GraphNode(id=sid, label=cl.label, shape="rect")
        outer_sizes[sid] = (bw, bh)

    for nid, nd in gm.nodes.items():
        if nid not in node_cl:
            outer.nodes[nid] = nd
            outer_sizes[nid] = sizes[nid]
    seen_e: set[tuple[str, str, str]] = set()
    for e in gm.edges:
        if e.src not in gm.nodes or e.dst not in gm.nodes:
            continue
        osrc = f"__cl__{node_cl[e.src]}" if e.src in node_cl else e.src
        odst = f"__cl__{node_cl[e.dst]}" if e.dst in node_cl else e.dst
        if osrc == odst or (osrc, odst, e.label) in seen_e:
            continue
        seen_e.add((osrc, odst, e.label))
        outer.edges.append(uml_parser.GraphEdge(src=osrc, dst=odst, label=e.label, line_style=e.line_style, src_head=e.src_head, dst_head=e.dst_head))

    or_rects, _, tw, th = _layout_sugiyama(outer, outer_sizes)
    f_rects: dict[str, _Rect] = {}
    f_wps: dict[int, list[_Pt]] = {}
    cl_rects: dict[str, _Rect] = {}
    for cid, (nr, nwp, cw, _, bw, _) in sub_layouts.items():
        cr = or_rects.get(f"__cl__{cid}")
        if cr is None:
            continue
        cl_rects[cid] = cr
        ox, oy = cr.left + (bw - cw) * 0.5, cr.top + pad_top
        for nid, r in nr.items():
            f_rects[nid] = _Rect(r.x + ox, r.y + oy, r.w, r.h)
        for ei, pts in nwp.items():
            f_wps[ei] = [_Pt(pt.x + ox, pt.y + oy) for pt in pts]
    for nid in gm.nodes:
        if nid not in node_cl and nid in or_rects:
            f_rects[nid] = or_rects[nid]
    return f_rects, f_wps, cl_rects, tw, th


def _graph_node_svg(nd: uml_parser.GraphNode, r: _Rect) -> str:
    shp = nd.shape
    if shp == "bullseye_start":
        return f'<circle cx="{r.cx:.1f}" cy="{r.cy:.1f}" r="9" fill="{_PAL["accent"]}"/>'
    if shp == "bullseye_end":
        return (
            f'<circle cx="{r.cx:.1f}" cy="{r.cy:.1f}" r="10.5" fill="{_PAL["bg"]}" stroke="{_PAL["accent"]}" stroke-width="2"/>'
            f'<circle cx="{r.cx:.1f}" cy="{r.cy:.1f}" r="5.5" fill="{_PAL["accent"]}"/>'
        )
    if shp == "fork_bar":
        return f'<rect x="{r.x:.1f}" y="{r.y:.1f}" width="{r.w:.1f}" height="{r.h:.1f}" rx="3" fill="{_PAL["accent"]}"/>'
    if shp == "actor":
        return _seq_participant_svg(r.cx, r.top, r.w, r.h, uml_parser.SeqParticipant(id=nd.id, label=nd.label or nd.id, kind="actor"))
    if shp == "class":
        out = [f'<rect x="{r.x:.1f}" y="{r.y:.1f}" width="{r.w:.1f}" height="{r.h:.1f}" rx="7" fill="{_PAL["node_bg"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5"/>']
        _, th = _lines_dims(nd.label or nd.id, 13.0, bold=True)
        hdr_h = min(r.h, th + (17.0 if nd.stereotype else 0.0) + 14.0)
        out.append(f'<path d="M{r.x:.1f},{r.y+7:.1f} Q{r.x:.1f},{r.y:.1f} {r.x+7:.1f},{r.y:.1f} L{r.right-7:.1f},{r.y:.1f} Q{r.right:.1f},{r.y:.1f} {r.right:.1f},{r.y+7:.1f} L{r.right:.1f},{r.y+hdr_h:.1f} L{r.x:.1f},{r.y+hdr_h:.1f} Z" fill="{_PAL["node_hdr"]}"/>')
        y_cur = r.top + (15.0 if nd.stereotype else 0.0)
        if nd.stereotype:
            out.append(_svg_text(r.cx, r.top + 12.0, f"«{nd.stereotype}»", px=11.0, fill=_PAL["accent"], italic=True))
        out.append(_svg_text(r.cx, y_cur + (hdr_h - (15.0 if nd.stereotype else 0.0)) * 0.5, nd.label or nd.id, px=13.0, bold=True))
        if nd.fields or nd.methods:
            yc = r.top + hdr_h
            out.append(f'<line x1="{r.x:.1f}" y1="{yc:.1f}" x2="{r.right:.1f}" y2="{yc:.1f}" stroke="{_PAL["node_border"]}" stroke-width="1.1"/>')
            yc += 12.0
            for fld in nd.fields:
                vis = fld[:1] if fld[:1] in "+-#~" else ""
                vc = _PAL["pub"] if vis == "+" else (_PAL["priv"] if vis == "-" else (_PAL["prot"] if vis == "#" else _PAL["subtext"]))
                if vis:
                    out.append(_svg_text(r.x + 12.0, yc, vis, px=11.5, fill=vc, bold=True, mono=True, anchor="start"))
                out.append(_svg_text(r.x + (24.0 if vis else 10.0), yc, fld[1:].strip() if vis else fld, px=11.5, mono=True, anchor="start"))
                yc += 19.0
            if nd.methods:
                yc -= 4.0
                out.append(f'<line x1="{r.x:.1f}" y1="{yc:.1f}" x2="{r.right:.1f}" y2="{yc:.1f}" stroke="{_PAL["node_border"]}" stroke-width="1.1"/>')
                yc += 12.0
                for mth in nd.methods:
                    vis = mth[:1] if mth[:1] in "+-#~" else ""
                    vc = _PAL["pub"] if vis == "+" else (_PAL["priv"] if vis == "-" else (_PAL["prot"] if vis == "#" else _PAL["accent"]))
                    if vis:
                        out.append(_svg_text(r.x + 12.0, yc, vis, px=11.5, fill=vc, bold=True, mono=True, anchor="start"))
                    out.append(_svg_text(r.x + (24.0 if vis else 10.0), yc, mth[1:].strip() if vis else mth, px=11.5, mono=True, anchor="start"))
                    yc += 19.0
        return "".join(out)

    out = []
    if shp == "diamond":
        out.append(f'<polygon points="{r.cx:.1f},{r.top:.1f} {r.right:.1f},{r.cy:.1f} {r.cx:.1f},{r.bottom:.1f} {r.left:.1f},{r.cy:.1f}" fill="{_PAL["node_hdr"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5" stroke-linejoin="round"/>')
    elif shp == "stadium":
        out.append(f'<rect x="{r.x:.1f}" y="{r.y:.1f}" width="{r.w:.1f}" height="{r.h:.1f}" rx="{r.h*0.5:.1f}" fill="{_PAL["node_bg"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5"/>')
    elif shp == "circle":
        out.append(f'<circle cx="{r.cx:.1f}" cy="{r.cy:.1f}" r="{min(r.w,r.h)*0.5:.1f}" fill="{_PAL["node_bg"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5"/>')
    elif shp == "cylinder":
        cap = 10.0
        out.append(f'<path d="M{r.x:.1f},{r.y+cap*0.5:.1f} L{r.x:.1f},{r.bottom-cap*0.5:.1f} A{r.w*0.5:.1f},{cap*0.5:.1f} 0 0 0 {r.right:.1f},{r.bottom-cap*0.5:.1f} L{r.right:.1f},{r.y+cap*0.5:.1f} Z" fill="{_PAL["node_bg"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5"/>')
        out.append(f'<ellipse cx="{r.cx:.1f}" cy="{r.y+cap*0.5:.1f}" rx="{r.w*0.5:.1f}" ry="{cap*0.5:.1f}" fill="{_PAL["node_hdr"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5"/>')
    else:
        rad = 11.0 if shp == "round" else 6.0
        out.append(f'<rect x="{r.x:.1f}" y="{r.y:.1f}" width="{r.w:.1f}" height="{r.h:.1f}" rx="{rad:.1f}" fill="{_PAL["node_bg"]}" stroke="{_PAL["node_border"]}" stroke-width="1.5"/>')
        if shp == "component":
            ix, iy = r.right - 19.0, r.top + 7.0
            out.append(f'<rect x="{ix:.1f}" y="{iy:.1f}" width="11" height="13" fill="{_PAL["node_hdr"]}" stroke="{_PAL["accent"]}" stroke-width="1.2"/>')
            out.append(f'<rect x="{ix-3.5:.1f}" y="{iy+2.5:.1f}" width="6" height="3" fill="{_PAL["node_hdr"]}" stroke="{_PAL["accent"]}" stroke-width="1.1"/>')
            out.append(f'<rect x="{ix-3.5:.1f}" y="{iy+7.5:.1f}" width="6" height="3" fill="{_PAL["node_hdr"]}" stroke="{_PAL["accent"]}" stroke-width="1.1"/>')
    if nd.fields:
        th = _lines_dims(nd.label or nd.id, 13.0, bold=True)[1] + 10.0
        out.append(_svg_text(r.cx, r.top + th * 0.5 + 2.0, nd.label or nd.id, px=13.0, bold=True))
        out.append(f'<line x1="{r.x:.1f}" y1="{r.top+th+2:.1f}" x2="{r.right:.1f}" y2="{r.top+th+2:.1f}" stroke="{_PAL["node_border"]}" stroke-width="1"/>')
        yf = r.top + th + 13.0
        for fld in nd.fields:
            out.append(_svg_text(r.x + 10.0, yf, fld, px=11.5, fill=_PAL["subtext"], mono=True, anchor="start"))
            yf += 18.0
    else:
        tx = r.cx - (7.0 if shp == "component" else 0.0)
        ty = r.cy + (3.0 if shp == "cylinder" else 0.0)
        out.append(_svg_text(tx, ty, nd.label or nd.id, px=13.0, bold=True))
    return "".join(out)


def _bezier_pt(p0: _Pt, p1: _Pt, p2: _Pt, p3: _Pt, t: float) -> _Pt:
    u = 1.0 - t
    return _Pt(
        u * u * u * p0.x + 3 * u * u * t * p1.x + 3 * u * t * t * p2.x + t * t * t * p3.x,
        u * u * u * p0.y + 3 * u * u * t * p1.y + 3 * u * t * t * p2.y + t * t * t * p3.y,
    )


def render_graph_svg(gm: uml_parser.GraphModel) -> str:
    sizes = {nid: _measure_node(nd) for nid, nd in gm.nodes.items()}
    rects, wps, cluster_rects, total_w, total_h = _layout_compound(gm, sizes)

    if gm.clusters and not cluster_rects:
        min_cy = min((rects[nid].top - 28.0 for cl in gm.clusters.values() for nid in cl.node_ids if nid in rects), default=20.0)
        if min_cy < 12.0:
            dy = 16.0 - min_cy
            rects = {nid: r.translated(0.0, dy) for nid, r in rects.items()}
            wps = {ei: [_Pt(pt.x, pt.y + dy) for pt in pts] for ei, pts in wps.items()}
            total_h += dy + 12.0

    pair_counts: dict[tuple[str, str], int] = {}
    pair_max: dict[tuple[str, str], tuple[float, float]] = {}
    pair_seen: dict[tuple[str, str], int] = {}
    for e in gm.edges:
        if e.src != e.dst:
            k = (min(e.src, e.dst), max(e.src, e.dst))
            pair_counts[k] = pair_counts.get(k, 0) + 1
            if e.label:
                ew, eh = _lines_dims(e.label, 11.5)
                pw, ph = pair_max.get(k, (0.0, 0.0))
                pair_max[k] = (max(pw, ew + 16.0), max(ph, eh + 10.0))

    prep_edges: list[dict] = []
    labels: list[tuple[_Pt, str]] = []
    bounds_pts: list[_Pt] = []

    for ei, e in enumerate(gm.edges):
        if e.src not in rects or e.dst not in rects:
            continue
        if e.src == e.dst:
            r = rects[e.src]
            sx, sy, ex, ey = r.right, r.cy - 7.0, r.right, r.cy + 7.0
            d = f"M{sx:.1f},{sy:.1f} C{sx+38:.1f},{sy-16:.1f} {ex+38:.1f},{ey+16:.1f} {ex:.1f},{ey:.1f}"
            bounds_pts.extend([_Pt(sx + 40.0, sy - 16.0), _Pt(ex + 40.0, ey + 16.0)])
            prep_edges.append({"e": e, "d": d, "self": True, "p_end": _Pt(ex, ey), "ang_end": math.pi - 0.25})
            if e.label:
                labels.append((_Pt(sx + 40.0, r.cy), e.label))
            continue

        pts = list(wps.get(ei) or [_Pt(rects[e.src].cx, rects[e.src].cy), _Pt(rects[e.dst].cx, rects[e.dst].cy)])
        scl, dcl = gm.nodes[e.src].cluster, gm.nodes[e.dst].cluster
        eff_dir = gm.clusters[scl].direction if (scl and scl == dcl and scl in gm.clusters and gm.clusters[scl].direction) else gm.direction
        ehoriz = eff_dir in ("LR", "RL")
        pk = (min(e.src, e.dst), max(e.src, e.dst))
        tot_k = pair_counts.get(pk, 1)
        idx_k = pair_seen.get(pk, 0)
        pair_seen[pk] = idx_k + 1
        off = 0.0
        if tot_k > 1:
            plw, plh = pair_max.get(pk, (0.0, 0.0))
            step = max(32.0, min(95.0, plh + 18.0)) if ehoriz else max(38.0, min(155.0, plw * 0.62)) if (plw or plh) else 20.0
            off = (idx_k - (tot_k - 1) * 0.5) * step
        if abs(off) > 0.1 and len(pts) >= 2:
            dx0, dy0 = pts[-1].x - pts[0].x, pts[-1].y - pts[0].y
            dl = max(1.0, math.hypot(dx0, dy0))
            nx, ny = -dy0 / dl * off, dx0 / dl * off
            if len(pts) == 2:
                pts = [_Pt(pts[0].x + nx * 0.35, pts[0].y + ny * 0.35),
                       _Pt((pts[0].x + pts[1].x) * 0.5 + nx * 1.45, (pts[0].y + pts[1].y) * 0.5 + ny * 1.45),
                       _Pt(pts[1].x + nx * 0.35, pts[1].y + ny * 0.35)]
            else:
                pts = [_Pt(p.x + nx, p.y + ny) for p in pts]

        if len(pts) == 2 and off == 0.0:
            rs, rd = rects[e.src], rects[e.dst]
            if ehoriz:
                fwd = rd.cx >= rs.cx
                p0, p1 = _Pt(rs.right if fwd else rs.left, rs.cy), _Pt(rd.left if fwd else rd.right, rd.cy)
            else:
                fwd = rd.cy >= rs.cy
                p0, p1 = _Pt(rs.cx, rs.bottom if fwd else rs.top), _Pt(rd.cx, rd.top if fwd else rd.bottom)
            if gm.nodes[e.src].shape in ("circle", "bullseye_start", "bullseye_end"):
                p0 = _clip_pt(rs, gm.nodes[e.src].shape, p1)
            if gm.nodes[e.dst].shape in ("circle", "bullseye_start", "bullseye_end"):
                p1 = _clip_pt(rd, gm.nodes[e.dst].shape, p0)
        else:
            p0 = _clip_pt(rects[e.src], gm.nodes[e.src].shape, pts[1])
            p1 = _clip_pt(rects[e.dst], gm.nodes[e.dst].shape, pts[-2])
        pts[0], pts[-1] = p0, p1

        if len(pts) == 2:
            c1 = _Pt((p0.x + p1.x) * 0.5, p0.y) if ehoriz else _Pt(p0.x, (p0.y + p1.y) * 0.5)
            c2 = _Pt((p0.x + p1.x) * 0.5, p1.y) if ehoriz else _Pt(p1.x, (p0.y + p1.y) * 0.5)
            lbl_pt = _bezier_pt(p0, c1, c2, p1, 0.5)
            sn, en = _bezier_pt(p0, c1, c2, p1, 0.06), _bezier_pt(p0, c1, c2, p1, 0.94)
        else:
            lbl_pt = pts[len(pts) // 2]
            sn, en = pts[1], pts[-2]
        ang_s = math.atan2(p0.y - sn.y, p0.x - sn.x)
        ang_e = math.atan2(p1.y - en.y, p1.x - en.x)
        dp0 = _Pt(p0.x - math.cos(ang_s) * (12.0 if e.src_head == "triangle" else 13.5),
                  p0.y - math.sin(ang_s) * (12.0 if e.src_head == "triangle" else 13.5)) if e.src_head in ("triangle", "diamond_hollow", "diamond_filled") else p0
        dp1 = _Pt(p1.x - math.cos(ang_e) * (12.0 if e.dst_head == "triangle" else 13.5),
                  p1.y - math.sin(ang_e) * (12.0 if e.dst_head == "triangle" else 13.5)) if e.dst_head in ("triangle", "diamond_hollow", "diamond_filled") else p1

        if len(pts) == 2:
            c1 = _Pt((dp0.x + dp1.x) * 0.5, dp0.y) if ehoriz else _Pt(dp0.x, (dp0.y + dp1.y) * 0.5)
            c2 = _Pt((dp0.x + dp1.x) * 0.5, dp1.y) if ehoriz else _Pt(dp1.x, (dp0.y + dp1.y) * 0.5)
            d = f"M{dp0.x:.1f},{dp0.y:.1f} C{c1.x:.1f},{c1.y:.1f} {c2.x:.1f},{c2.y:.1f} {dp1.x:.1f},{dp1.y:.1f}"
        else:
            all_p = [dp0, *pts[1:-1], dp1]
            cmds = [f"M{all_p[0].x:.1f},{all_p[0].y:.1f}"]
            for i in range(1, len(all_p)):
                pr, cu = all_p[i - 1], all_p[i]
                mid = _Pt((pr.x + cu.x) * 0.5, (pr.y + cu.y) * 0.5)
                cmds.append(f"L{mid.x:.1f},{mid.y:.1f}" if i == 1 else f"Q{pr.x:.1f},{pr.y:.1f} {mid.x:.1f},{mid.y:.1f}")
            cmds.append(f"L{all_p[-1].x:.1f},{all_p[-1].y:.1f}")
            d = " ".join(cmds)
        bounds_pts.extend(pts)
        prep_edges.append({"e": e, "d": d, "self": False, "p_start": p0, "ang_start": ang_s, "p_end": p1, "ang_end": ang_e})
        if e.label:
            labels.append((lbl_pt, e.label))

    occupied = [r.adjusted(-5.0, -5.0, 5.0, 5.0) for r in rects.values()]
    placed_lbls: list[tuple[_Rect, str]] = []
    for lpt, ltxt in labels:
        ew, eh = _lines_dims(ltxt, 11.5)
        lw, lh = ew + 16.0, eh + 10.0
        lr = _Rect(lpt.x - lw * 0.5, lpt.y - lh * 0.5, lw, lh)
        if any(lr.intersects(occ) for occ in occupied):
            sx, sy = max(24.0, lw * 0.25), max(14.0, lh * 0.45)
            found = False
            for ring in range(1, 7):
                dx, dy = sx * ring, sy * ring
                for ox, oy in ((0, -dy), (0, dy), (-dx, 0), (dx, 0), (-dx, -dy * 0.5), (dx, -dy * 0.5), (-dx, dy * 0.5), (dx, dy * 0.5), (-dx, -dy), (dx, -dy), (-dx, dy), (dx, dy)):
                    cand = lr.translated(ox, oy)
                    if not any(cand.intersects(occ) for occ in occupied):
                        lr = cand
                        found = True
                        break
                if found:
                    break
            if not found:
                for occ in occupied:
                    if lr.intersects(occ):
                        lr = _Rect(lr.x, occ.bottom + 4.0, lr.w, lr.h)
        occupied.append(lr.adjusted(-4.0, -3.0, 4.0, 3.0))
        placed_lbls.append((lr, ltxt))

    min_x, min_y, max_x, max_y = 14.0, 14.0, total_w - 14.0, total_h - 14.0
    for pt in bounds_pts:
        min_x, min_y = min(min_x, pt.x), min(min_y, pt.y)
        max_x, max_y = max(max_x, pt.x), max(max_y, pt.y)
    for lr, _ in placed_lbls:
        min_x, min_y = min(min_x, lr.left), min(min_y, lr.top)
        max_x, max_y = max(max_x, lr.right), max(max_y, lr.bottom)
    sx, sy = max(0.0, 18.0 - min_x), max(0.0, 18.0 - min_y)
    total_w = max(120.0, total_w + sx, max_x + sx + 18.0)
    total_h = max(80.0, total_h + sy, max_y + sy + 18.0)

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w:.1f} {total_h:.1f}" width="{total_w:.0f}" height="{total_h:.0f}">',
        f'<rect x="0.6" y="0.6" width="{total_w-1.2:.1f}" height="{total_h-1.2:.1f}" rx="12" fill="{_PAL["bg"]}" stroke="{_PAL["card_border"]}" stroke-width="1.2"/>',
        f'<g transform="translate({sx:.1f},{sy:.1f})">' if (sx or sy) else "<g>",
    ]
    for cl in gm.clusters.values():
        cr = cluster_rects.get(cl.id)
        if cr is None:
            crs = [rects[nid] for nid in cl.node_ids if nid in rects]
            if not crs:
                continue
            cr = _Rect(min(r.left for r in crs) - 14.0, min(r.top for r in crs) - 26.0,
                       max(r.right for r in crs) - min(r.left for r in crs) + 28.0,
                       max(r.bottom for r in crs) - min(r.top for r in crs) + 38.0)
        out.append(f'<rect x="{cr.x:.1f}" y="{cr.y:.1f}" width="{cr.w:.1f}" height="{cr.h:.1f}" rx="8" fill="{_PAL["cluster_bg"]}" stroke="{_PAL["cluster_border"]}" stroke-width="1.2" stroke-dasharray="5 4"/>')
        out.append(_svg_text(cr.left + 12.0, cr.top + 17.0, cl.label, px=12.0, fill=_PAL["subtext"], bold=True, anchor="start"))

    for pe in prep_edges:
        e = pe["e"]
        dash = ' stroke-dasharray="5 4"' if e.line_style == "dashed" else ""
        out.append(f'<path d="{pe["d"]}" fill="none" stroke="{_PAL["edge"]}" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"{dash}/>')
        if pe["self"]:
            out.append(_arrowhead_svg(pe["p_end"], pe["ang_end"], e.dst_head, 9.5))
        else:
            out.append(_arrowhead_svg(pe["p_start"], pe["ang_start"], e.src_head, 10.0))
            out.append(_arrowhead_svg(pe["p_end"], pe["ang_end"], e.dst_head, 10.0))

    for nid, nd in gm.nodes.items():
        if nid in rects:
            out.append(_graph_node_svg(nd, rects[nid]))

    for lr, ltxt in placed_lbls:
        out.append(f'<rect x="{lr.x:.1f}" y="{lr.y:.1f}" width="{lr.w:.1f}" height="{lr.h:.1f}" rx="5" fill="{_PAL["pill_bg"]}" stroke="{_PAL["pill_border"]}" stroke-width="1"/>')
        out.append(_svg_text(lr.cx, lr.cy, ltxt, px=11.5))

    out.append("</g></svg>")
    return "".join(out)


def render_uml_payload(code: str, lang: str = "") -> dict | None:
    """Parse & render Mermaid / PlantUML / Graphviz DOT to SVG + base64 data URI (cached)."""
    clean = (code or "").strip()
    norm_lang = (lang or "").strip().lower()
    if not clean or not uml_parser.is_uml_diagram(clean, norm_lang):
        return None
    key = (norm_lang, clean)
    if key in _SVG_CACHE:
        _SVG_CACHE.move_to_end(key)
        return _SVG_CACHE[key]
    model = uml_parser.parse_uml(clean, norm_lang)
    if model is None:
        _SVG_CACHE[key] = None  # type: ignore[assignment]
        return None
    if isinstance(model, uml_parser.SequenceModel):
        svg = render_sequence_svg(model)
        kind = "sequence"
    else:
        svg = render_graph_svg(model)
        kind = model.kind or "graph"
    data_uri = "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")
    payload = {"ok": True, "kind": kind, "svg": svg, "data_uri": data_uri}
    _SVG_CACHE[key] = payload
    while len(_SVG_CACHE) > _MAX_CACHE:
        _SVG_CACHE.popitem(last=False)
    return payload

