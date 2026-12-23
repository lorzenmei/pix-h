"""Offline UML & Architecture Diagram Parser (Mermaid, PlantUML, Graphviz DOT).

Parses:
- Sequence diagrams (Mermaid `sequenceDiagram` & PlantUML `@startuml` sequence)
- Class diagrams (Mermaid `classDiagram` & PlantUML `class`/`interface`/`enum`)
- State diagrams (Mermaid `stateDiagram`/`stateDiagram-v2` & PlantUML `[*] -->`)
- ER diagrams (Mermaid `erDiagram`)
- Flowcharts, Component/Deployment UML & Graphviz DOT (`flowchart`, `graph`, `@startuml`, `digraph`)
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

UML_LANG_TAGS = frozenset({
    "mermaid", "mmd",
    "plantuml", "puml", "uml",
    "dot", "graphviz",
})

_MERMAID_KEYWORDS = (
    "sequenceDiagram",
    "classDiagram",
    "stateDiagram-v2",
    "stateDiagram",
    "erDiagram",
    "flowchart ",
    "flowchart\n",
    "graph TD",
    "graph TB",
    "graph BT",
    "graph LR",
    "graph RL",
    "gantt",
    "pie",
    "mindmap",
    "gitGraph",
    "timeline",
    "quadrantChart",
    "sankey-beta",
    "xychart-beta",
    "block-beta",
    "packet-beta",
    "kanban",
    "architecture-beta",
    "journey",
    "requirementDiagram",
    "C4Context",
    "C4Container",
    "C4Component",
    "C4Dynamic",
    "C4Deployment",
)


@dataclass
class SeqParticipant:
    id: str
    label: str
    kind: str = "participant"  # participant | actor | database | boundary | control | entity | queue


@dataclass
class SeqEvent:
    kind: str  # message | note | fragment_start | fragment_else | fragment_end | divider | activate | deactivate
    src: str = ""
    dst: str = ""
    text: str = ""
    line_style: str = "solid"  # solid | dashed
    arrow_head: str = "filled"  # filled | open | cross | async
    activate_dst: bool = False
    deactivate_src: bool = False
    note_pos: str = "over"  # left | right | over


@dataclass
class SequenceModel:
    title: str = ""
    autonumber: bool = False
    participants: list[SeqParticipant] = field(default_factory=list)
    events: list[SeqEvent] = field(default_factory=list)


@dataclass
class GraphNode:
    id: str
    label: str
    shape: str = "rect"  # rect | round | stadium | diamond | cylinder | circle | bullseye_start | bullseye_end | class | component | actor | note | fork_bar
    stereotype: str = ""
    fields: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    cluster: str = ""


@dataclass
class GraphEdge:
    src: str
    dst: str
    label: str = ""
    src_label: str = ""
    dst_label: str = ""
    line_style: str = "solid"  # solid | dashed
    src_head: str = "none"     # none | arrow | open | triangle | diamond_filled | diamond_hollow | er_one | er_many | er_zero_many
    dst_head: str = "arrow"


@dataclass
class GraphCluster:
    id: str
    label: str
    node_ids: list[str] = field(default_factory=list)
    direction: str = ""  # Optional subgraph-local direction (TB | BT | LR | RL)


@dataclass
class GraphModel:
    kind: str = "flowchart"  # flowchart | class | state | er | component | dot
    direction: str = "TB"    # TB | BT | LR | RL
    title: str = ""
    nodes: dict[str, GraphNode] = field(default_factory=dict)
    edges: list[GraphEdge] = field(default_factory=list)
    clusters: dict[str, GraphCluster] = field(default_factory=dict)


def _unquote(s: str) -> str:
    t = s.strip()
    if len(t) >= 2 and ((t[0] == '"' and t[-1] == '"') or (t[0] == "'" and t[-1] == "'")):
        t = t[1:-1]
    return t.replace("<br/>", "\n").replace("<br>", "\n").replace("\\n", "\n").strip()


def is_mermaid_diagram(code: str, lang: str = "") -> bool:
    """Return True if the fence/body is a Mermaid diagram (not PlantUML or Graphviz DOT)."""
    ltag = (lang or "").strip().lower()
    body = (code or "").strip()
    if not body:
        return False
    if ltag in ("mermaid", "mmd"):
        return True
    if ltag in ("plantuml", "puml", "uml", "dot", "graphviz"):
        return False
    first_ln = body.splitlines()[0].strip() if body else ""
    if first_ln.startswith("%%{") or body.startswith(_MERMAID_KEYWORDS):
        return True
    return False


def is_uml_diagram(code: str, lang: str = "") -> bool:
    ltag = (lang or "").strip().lower()
    body = (code or "").strip()
    if not body:
        return False
    if ltag in UML_LANG_TAGS:
        return True
    if not ltag or ltag in ("text", "plaintext", "diagram"):
        if body.startswith(_MERMAID_KEYWORDS) or body.startswith("@startuml"):
            return True
        if re.match(r"^(?:strict\s+)?(?:di)?graph\b", body) and "{" in body and body.endswith("}"):
            return True
    return False


def _strip_comments_and_directives(code: str) -> list[str]:
    out: list[str] = []
    in_block_comment = False
    for raw in code.replace("\r\n", "\n").split("\n"):
        s = raw.strip()
        if not s:
            continue
        if in_block_comment:
            if "'/" in s or "*/" in s:
                in_block_comment = False
            continue
        if s.startswith(("/'", "/*")):
            if not ("'/" in s[2:] or "*/" in s[2:]):
                in_block_comment = True
            continue
        if s.startswith(("%%", "'", "//")) or s.lower().startswith(("skinparam ", "!theme ", "!pragma ", "hide empty", "scale ")):
            continue
        if s.startswith(("@startuml", "@enduml")):
            continue
        out.append(s)
    return out


def _detect_kind(lines: list[str], lang: str) -> str:
    ltag = (lang or "").strip().lower()
    if ltag in ("dot", "graphviz") or (lines and re.match(r"^(?:strict\s+)?(?:di)?graph\b", lines[0])):
        return "dot"
    head = lines[0] if lines else ""
    if head.startswith("sequenceDiagram"):
        return "sequence"
    if head.startswith("classDiagram"):
        return "class"
    if head.startswith(("stateDiagram-v2", "stateDiagram")):
        return "state"
    if head.startswith("erDiagram"):
        return "er"
    if head.startswith(("flowchart", "graph ")):
        return "flowchart"
    joined = "\n".join(lines[:40])
    if re.search(r"^\s*(?:class|interface|abstract\s+class|enum)\s+[\w.\"]+", joined, re.M) or re.search(r"<\|--|--\|>|\*--|o--|\.\.\|>", joined):
        return "class"
    if re.search(r"\[\*\]\s*-->|-->\s*\[\*\]|^\s*state\s+", joined, re.M):
        return "state"
    if re.search(r"^\s*(?:participant|actor|boundary|control|entity|autonumber)\b", joined, re.M):
        return "sequence"
    if re.search(r"^\s*(?:package|component|node|database|cloud|folder|frame)\b|\[[^\]\n]+\]\s*-+>", joined, re.M):
        return "component"
    if re.search(r"^\s*[\w\" ]+\s*[-/\\]{1,2}>{1,2}[+-]?\s*[\w\" ]+\s*:", joined, re.M):
        return "sequence"
    return "flowchart"


_SEQ_ID_PAT = r"(?:\"[^\"]+\"|\w+(?:[._]\w+)*)"
_SEQ_DECL_RE = re.compile(
    r"^(participant|actor|boundary|control|entity|database|collections|queue)\s+"
    r"(?:\"([^\"]+)\"\s+as\s+(\w+(?:[._-]\w+)*)|(\w+(?:[._-]\w+)*)(?:\s+as\s+(.+))?)$",
    re.I,
)
_SEQ_MSG_RE = re.compile(
    rf"^({_SEQ_ID_PAT})\s*"
    r"((?:<<)?--?(?:>>|>|x|\))|\\-|/--)"
    r"([+-])?\s*"
    rf"({_SEQ_ID_PAT})\s*(?::\s*(.*))?$"
)


def parse_sequence(lines: list[str]) -> SequenceModel:
    model = SequenceModel()
    by_id: dict[str, SeqParticipant] = {}

    def _ensure_p(raw_id: str, label: str = "", kind: str = "participant") -> str:
        pid = _unquote(raw_id)
        if not pid:
            return ""
        if pid not in by_id:
            p = SeqParticipant(id=pid, label=_unquote(label) if label else pid, kind=kind.lower())
            by_id[pid] = p
            model.participants.append(p)
        elif label:
            by_id[pid].label = _unquote(label)
        return pid

    start_i = 1 if (lines and lines[0].startswith("sequenceDiagram")) else 0
    for ln in lines[start_i:]:
        low = ln.lower()
        if low == "autonumber":
            model.autonumber = True
            continue
        if low.startswith("title ") or low.startswith("title:"):
            model.title = _unquote(ln[5:].lstrip(":").strip())
            continue
        if ln.startswith("==") and ln.endswith("==") and len(ln) > 4:
            model.events.append(SeqEvent(kind="divider", text=_unquote(ln[2:-2])))
            continue
        m_decl = _SEQ_DECL_RE.match(ln)
        if m_decl:
            p_kind = m_decl.group(1)
            if m_decl.group(2) is not None:
                _ensure_p(m_decl.group(3), m_decl.group(2), p_kind)
            else:
                _ensure_p(m_decl.group(4), m_decl.group(5) or m_decl.group(4), p_kind)
            continue
        m_note = re.match(r"^note\s+(left\s+of|right\s+of|over)\s+([^:]+):\s*(.+)$", ln, re.I)
        if m_note:
            pos_raw = m_note.group(1).lower()
            pos = "left" if "left" in pos_raw else ("right" if "right" in pos_raw else "over")
            targets = [_ensure_p(t) for t in m_note.group(2).split(",") if t.strip()]
            src_id = targets[0] if targets else ""
            dst_id = targets[-1] if len(targets) > 1 else src_id
            model.events.append(SeqEvent(kind="note", src=src_id, dst=dst_id, text=_unquote(m_note.group(3)), note_pos=pos))
            continue
        m_act = re.match(r"^(activate|deactivate)\s+(\"[^\"]+\"|[\w.-]+)$", ln, re.I)
        if m_act:
            pid = _ensure_p(m_act.group(2))
            model.events.append(SeqEvent(kind=m_act.group(1).lower(), src=pid))
            continue
        m_frag = re.match(r"^(alt|opt|loop|par|critical|break|group|rect)\b\s*(.*)$", ln, re.I)
        if m_frag:
            f_kw = m_frag.group(1).lower()
            f_lbl = _unquote(m_frag.group(2))
            if f_kw == "rect" and f_lbl.lower().startswith(("rgb", "rgba", "#")):
                f_lbl = ""
            model.events.append(SeqEvent(kind="fragment_start", src=f_kw.upper(), text=f_lbl))
            continue
        m_else = re.match(r"^(else|and)\b\s*(.*)$", ln, re.I)
        if m_else:
            model.events.append(SeqEvent(kind="fragment_else", src=m_else.group(1).lower(), text=_unquote(m_else.group(2))))
            continue
        if low == "end":
            model.events.append(SeqEvent(kind="fragment_end"))
            continue
        m_msg = _SEQ_MSG_RE.match(ln)
        if m_msg:
            s_id = _ensure_p(m_msg.group(1))
            op = m_msg.group(2)
            mod_ch = m_msg.group(3) or ""
            d_id = _ensure_p(m_msg.group(4))
            txt = _unquote(m_msg.group(5) or "")
            dashed = "--" in op
            head = "cross" if "x" in op else ("async" if ")" in op else ("filled" if ">>" in op or op in ("->", "-->") else "open"))
            model.events.append(SeqEvent(
                kind="message", src=s_id, dst=d_id, text=txt,
                line_style="dashed" if dashed else "solid",
                arrow_head=head,
                activate_dst=(mod_ch == "+"),
                deactivate_src=(mod_ch == "-"),
            ))
    return model


def _clean_generic(name: str) -> str:
    return re.sub(r"~([^~]+)~", r"<\1>", name.strip())


def parse_class_or_er(lines: list[str], kind: str) -> GraphModel:
    gm = GraphModel(kind=kind, direction="TB")
    cur_cls: str | None = None
    cur_cluster = ""

    def _ensure_cls(raw_name: str, label: str = "", stereo: str = "") -> GraphNode:
        cid = _clean_generic(_unquote(raw_name))
        if cid not in gm.nodes:
            gm.nodes[cid] = GraphNode(
                id=cid, label=_clean_generic(_unquote(label)) if label else cid,
                shape="class", stereotype=stereo, cluster=cur_cluster,
            )
            if cur_cluster and cur_cluster in gm.clusters:
                gm.clusters[cur_cluster].node_ids.append(cid)
        else:
            if label:
                gm.nodes[cid].label = _clean_generic(_unquote(label))
            if stereo and not gm.nodes[cid].stereotype:
                gm.nodes[cid].stereotype = stereo
        return gm.nodes[cid]

    start_i = 1 if (lines and lines[0].startswith(("classDiagram", "erDiagram"))) else 0
    for ln in lines[start_i:]:
        m_dir = re.match(r"^direction\s+(TB|TD|BT|LR|RL)$", ln, re.I)
        if m_dir:
            d = m_dir.group(1).upper()
            gm.direction = "TB" if d == "TD" else d
            continue
        if ln == "}":
            if cur_cls is not None:
                cur_cls = None
            elif cur_cluster:
                cur_cluster = ""
            continue
        if cur_cls is not None:
            st_m = re.match(r"^<<([^>]+)>>$", ln)
            if st_m:
                gm.nodes[cur_cls].stereotype = st_m.group(1).strip()
            elif "(" in ln and ")" in ln and kind == "class":
                gm.nodes[cur_cls].methods.append(ln)
            else:
                gm.nodes[cur_cls].fields.append(ln)
            continue

        m_ns = re.match(r"^(?:namespace|package)\s+(\"[^\"]+\"|[\w.-]+)(?:\s+as\s+([\w.-]+))?\s*\{?$", ln, re.I)
        if m_ns and ln.endswith("{"):
            cl_lbl = _unquote(m_ns.group(1))
            cl_id = m_ns.group(2) or cl_lbl
            gm.clusters[cl_id] = GraphCluster(id=cl_id, label=cl_lbl)
            cur_cluster = cl_id
            continue

        m_copen = re.match(
            r"^(?:(abstract\s+class|interface|enum|class|entity)\s+)?"
            r"(?:\"([^\"]+)\"\s+as\s+([\w.~<>-]+)|([\w.~<>-]+))"
            r"(?:\s*<<([^>]+)>>)?\s*(\{)?$",
            ln, re.I,
        )
        if m_copen and (m_copen.group(1) or m_copen.group(6)):
            kw = (m_copen.group(1) or "").lower()
            stereo = m_copen.group(5) or ("interface" if "interface" in kw else ("abstract" if "abstract" in kw else ("enum" if "enum" in kw else "")))
            cname = m_copen.group(3) or m_copen.group(4)
            clbl = m_copen.group(2) or cname
            node = _ensure_cls(cname, clbl, stereo)
            if m_copen.group(6):
                cur_cls = node.id
            continue

        if kind == "er":
            m_er = re.match(r"^([\w-]+)\s+([|o}{]+(?:--|\.\.)[|o}{]+)\s+([\w-]+)\s*(?::\s*(.*))?$", ln)
            if m_er:
                s_n = _ensure_cls(m_er.group(1))
                rel = m_er.group(2)
                d_n = _ensure_cls(m_er.group(3))
                lbl = _unquote(m_er.group(4) or "")
                left_p, right_p = re.split(r"--|\.\.", rel, maxsplit=1)
                sh = "er_many" if ("{" in left_p or "}" in left_p) else "er_one"
                dh = "er_many" if ("{" in right_p or "}" in right_p) else "er_one"
                gm.edges.append(GraphEdge(src=s_n.id, dst=d_n.id, label=lbl, line_style="dashed" if ".." in rel else "solid", src_head=sh, dst_head=dh))
                continue

        m_rel = re.match(
            r"^([\w.~<>-]+)\s*(?:\"([^\"]*)\")?\s*"
            r"(<\|--|--\|>|<\|(?:\.\.)|(?:\.\.)\|>|\*--|--\*|o--|--o|<--|--?>|<\.\.|\.\.>|--|\.\.)\s*"
            r"(?:\"([^\"]*)\")?\s*([\w.~<>-]+)\s*(?::\s*(.*))?$",
            ln,
        )
        if m_rel:
            u = _ensure_cls(m_rel.group(1)).id
            sl = m_rel.group(2) or ""
            op = m_rel.group(3)
            dl = m_rel.group(4) or ""
            v = _ensure_cls(m_rel.group(5)).id
            lbl = _unquote(m_rel.group(6) or "").rstrip(">").lstrip("<").strip()
            dashed = ".." in op
            sh = "triangle" if op.startswith("<|") else ("diamond_filled" if op.startswith("*") else ("diamond_hollow" if op.startswith("o") else ("open" if op.startswith("<") else "none")))
            dh = "triangle" if op.endswith("|>") else ("diamond_filled" if op.endswith("*") else ("diamond_hollow" if op.endswith("o") else ("open" if op.endswith(">") else "none")))
            # Put superclass/whole on top of subclass/part for natural top-down UML hierarchy
            if sh in ("triangle", "diamond_filled", "diamond_hollow") and dh == "none":
                gm.edges.append(GraphEdge(src=u, dst=v, label=lbl, src_label=sl, dst_label=dl, line_style="dashed" if dashed else "solid", src_head=sh, dst_head=dh))
            elif dh in ("triangle", "diamond_filled", "diamond_hollow") and sh == "none":
                gm.edges.append(GraphEdge(src=v, dst=u, label=lbl, src_label=dl, dst_label=sl, line_style="dashed" if dashed else "solid", src_head=dh, dst_head=sh))
            else:
                gm.edges.append(GraphEdge(src=u, dst=v, label=lbl, src_label=sl, dst_label=dl, line_style="dashed" if dashed else "solid", src_head=sh, dst_head=dh))
            continue

        m_mem = re.match(r"^([\w.~<>-]+)\s*:\s*(.+)$", ln)
        if m_mem:
            node = _ensure_cls(m_mem.group(1))
            mem = m_mem.group(2).strip()
            if mem.startswith("<<") and mem.endswith(">>"):
                node.stereotype = mem[2:-2].strip()
            elif "(" in mem and ")" in mem:
                node.methods.append(mem)
            else:
                node.fields.append(mem)
    return gm


def _parse_mermaid_node_token(raw_tok: str) -> tuple[str, str, str]:
    s = raw_tok.strip()
    if s == "[*]":
        return "[*]", "", "bullseye"
    # PlantUML [Component]
    if s.startswith("[") and s.endswith("]") and len(s) > 2 and "[" not in s[1:-1]:
        lbl = _unquote(s[1:-1])
        return lbl, lbl, "component"
    for pat, shp in (
        (r"^([\w.-]+)\s*\(\[(.+)\]\)$", "stadium"),
        (r"^([\w.-]+)\s*\[\((.+)\)\]$", "cylinder"),
        (r"^([\w.-]+)\s*\(\((.+)\)\)$", "circle"),
        (r"^([\w.-]+)\s*\{\{(.+)\}\}$", "diamond"),
        (r"^([\w.-]+)\s*\{(.+)\}$", "diamond"),
        (r"^([\w.-]+)\s*\((.+)\)$", "round"),
        (r"^([\w.-]+)\s*\[(.+)\]$", "rect"),
    ):
        m = re.match(pat, s)
        if m:
            return m.group(1), _unquote(m.group(2)), shp
    clean = _unquote(s)
    return clean, clean, "rect"


_FLOW_EDGE_OP_RE = re.compile(
    r"\s*(?:"
    r"(-\.)\s*([^\r\n]+?)\s*(\.->|\.-)"
    r"|(==)\s*([^\r\n]+?)\s*(==>|===)"
    r"|(--)\s+([^\r\n]+?)\s+(-->|---)"
    r"|(-\.->|-\.-|==>|<-->|-->|--?>|\.\.>|---?)\s*(?:\|\s*((?:\"(?:\\.|[^\"\\])*\"|[^|\"])*?)\s*\|)?"
    r")\s*"
)


def _split_top_level(s: str, sep: str) -> list[str]:
    """Split `s` on single-char `sep` only outside double quotes and (), [], {}."""
    out: list[str] = []
    buf: list[str] = []
    in_dq = False
    paren = brack = brace = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_dq:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                buf.append(s[i])
            elif ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == '"':
            in_dq = True
            buf.append(ch)
        elif ch == "(":
            paren += 1
            buf.append(ch)
        elif ch == ")" and paren > 0:
            paren -= 1
            buf.append(ch)
        elif ch == "[":
            brack += 1
            buf.append(ch)
        elif ch == "]" and brack > 0:
            brack -= 1
            buf.append(ch)
        elif ch == "{":
            brace += 1
            buf.append(ch)
        elif ch == "}" and brace > 0:
            brace -= 1
            buf.append(ch)
        elif ch == sep and paren == 0 and brack == 0 and brace == 0:
            out.append("".join(buf))
            buf.clear()
        else:
            buf.append(ch)
        i += 1
    out.append("".join(buf))
    return out


def _split_edge_chain_top_level(s: str) -> tuple[list[str], int]:
    """Split an edge chain into [node0, op0, pipe_lbl0, node1, ...] strictly at top level.

    Returns (parts, last_op_end_idx). Never splits inside double quotes or (), [], {}.
    """
    parts: list[str] = []
    seg_start = 0
    last_op_end = -1
    in_dq = False
    paren = brack = brace = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_dq:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == '"':
            in_dq = True
            i += 1
            continue
        if ch == "(":
            paren += 1
            i += 1
            continue
        if ch == ")" and paren > 0:
            paren -= 1
            i += 1
            continue
        if ch == "[":
            brack += 1
            i += 1
            continue
        if ch == "]" and brack > 0:
            brack -= 1
            i += 1
            continue
        if ch == "{":
            brace += 1
            i += 1
            continue
        if ch == "}" and brace > 0:
            brace -= 1
            i += 1
            continue
        if paren == 0 and brack == 0 and brace == 0 and ch in "-=.< ":
            m = _FLOW_EDGE_OP_RE.match(s, i)
            if m and m.start() >= seg_start and s[seg_start : m.start()].strip():
                if m.group(1):  # -. label .->  or  -. label .-
                    op_tok = "-.->" if m.group(3).endswith(">") else "-.-"
                    lbl_tok = m.group(2)
                elif m.group(4):  # == label ==>  or  == label ===
                    op_tok = "==>" if m.group(6).endswith(">") else "---"
                    lbl_tok = m.group(5)
                elif m.group(7):  # -- label -->  or  -- label ---
                    op_tok = "-->" if m.group(9).endswith(">") else "---"
                    lbl_tok = m.group(8)
                else:
                    op_tok = m.group(10)
                    lbl_tok = m.group(11) or ""
                parts.append(s[seg_start : m.start()].strip())
                parts.append(op_tok)
                parts.append(lbl_tok)
                seg_start = m.end()
                last_op_end = m.end()
                i = m.end()
                continue
        i += 1
    parts.append(s[seg_start:].strip())
    return parts, last_op_end


def _find_top_level_colon(s: str, start: int = 0) -> int:
    """Return index of first single top-level ':' at or after `start`, ignoring quotes, brackets, and '::'."""
    in_dq = False
    paren = brack = brace = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_dq:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == '"':
            in_dq = True
        elif ch == "(":
            paren += 1
        elif ch == ")" and paren > 0:
            paren -= 1
        elif ch == "[":
            brack += 1
        elif ch == "]" and brack > 0:
            brack -= 1
        elif ch == "{":
            brace += 1
        elif ch == "}" and brace > 0:
            brace -= 1
        elif ch == ":" and i >= start and paren == 0 and brack == 0 and brace == 0:
            if i + 1 < n and s[i + 1] == ":":
                i += 2
                continue
            return i
        i += 1
    return -1


def parse_flowchart_state_or_dot(lines: list[str], kind: str) -> GraphModel:
    gm = GraphModel(kind=kind, direction="TB")
    cluster_stack: list[str] = []
    start_idx = 0
    if lines:
        m_hdr = re.match(r"^(?:flowchart|graph)\s+(TB|TD|BT|LR|RL)?\b", lines[0], re.I)
        if m_hdr:
            d = (m_hdr.group(1) or "TB").upper()
            gm.direction = "TB" if d == "TD" else d
            start_idx = 1
        elif lines[0].startswith(("stateDiagram-v2", "stateDiagram")):
            start_idx = 1
        elif kind == "dot" and re.match(r"^(?:strict\s+)?(?:di)?graph\b", lines[0], re.I):
            start_idx = 1

    star_start_id = "__start__"
    star_end_id = "__end__"
    act_prev: list[str] = []
    act_pending_lbl: str = ""
    act_if_stack: list[tuple[str, list[str]]] = []
    act_seq = 0

    def _ensure_node(raw_tok: str, default_shape: str = "rect", as_target: bool = False) -> str:
        nid, lbl, shp = _parse_mermaid_node_token(raw_tok)
        if nid == "[*]":
            real_id = star_end_id if as_target else star_start_id
            real_shp = "bullseye_end" if as_target else "bullseye_start"
            if real_id not in gm.nodes:
                gm.nodes[real_id] = GraphNode(id=real_id, label="", shape=real_shp)
            return real_id
        if not nid:
            return ""
        eff_shp = ("round" if kind == "state" and shp == "rect" else (default_shape if shp == "rect" and default_shape != "rect" else shp))
        cur_cl = cluster_stack[-1] if cluster_stack else ""
        if nid not in gm.nodes:
            gm.nodes[nid] = GraphNode(id=nid, label=lbl or nid, shape=eff_shp, cluster=cur_cl)
            if cur_cl and cur_cl in gm.clusters:
                gm.clusters[cur_cl].node_ids.append(nid)
        else:
            if lbl and lbl != nid:
                gm.nodes[nid].label = lbl
            if shp != "rect":
                gm.nodes[nid].shape = eff_shp
        return nid

    for raw_ln in lines[start_idx:]:
        raw_segs = [raw_ln.strip()] if raw_ln.strip().startswith(":") else [seg.strip() for seg in _split_top_level(raw_ln, ";") if seg.strip()]
        for ln in raw_segs:
            low = ln.lower()
            if low in ("start", "stop", "end") and not lines[0].startswith(("flowchart", "graph ", "stateDiagram")):
                if low == "start":
                    s_id = _ensure_node("[*]", as_target=False)
                    act_prev = [s_id]
                    continue
                if low == "stop":
                    e_id = _ensure_node("[*]", as_target=True)
                    for pv in act_prev:
                        gm.edges.append(GraphEdge(src=pv, dst=e_id, label=act_pending_lbl))
                        act_pending_lbl = ""
                    act_prev = []
                    continue
            if ln.startswith(":") and raw_ln.rstrip().endswith(";"):
                act_seq += 1
                aid = f"__act_{act_seq}"
                albl = _unquote(ln[1:].rstrip(";").strip())
                gm.nodes[aid] = GraphNode(id=aid, label=albl, shape="round", cluster=cluster_stack[-1] if cluster_stack else "")
                for pv in act_prev:
                    gm.edges.append(GraphEdge(src=pv, dst=aid, label=act_pending_lbl))
                    act_pending_lbl = ""
                act_prev = [aid]
                continue
            m_aif = re.match(r"^if\s*\((.+?)\)\s*then\s*(?:\((.+?)\))?$", ln, re.I)
            if m_aif:
                act_seq += 1
                did = f"__if_{act_seq}"
                gm.nodes[did] = GraphNode(id=did, label=_unquote(m_aif.group(1)), shape="diamond")
                for pv in act_prev:
                    gm.edges.append(GraphEdge(src=pv, dst=did, label=act_pending_lbl))
                act_if_stack.append((did, []))
                act_prev = [did]
                act_pending_lbl = _unquote(m_aif.group(2) or "yes")
                continue
            m_aelse = re.match(r"^else\s*(?:\((.+?)\))?$", ln, re.I)
            if m_aelse and act_if_stack:
                did, exits = act_if_stack[-1]
                exits.extend(act_prev)
                act_prev = [did]
                act_pending_lbl = _unquote(m_aelse.group(1) or "no")
                continue
            if low == "endif" and act_if_stack:
                _did, exits = act_if_stack.pop()
                act_prev = exits + act_prev
                act_pending_lbl = ""
                continue
            if low in ("end", "}"):
                if cluster_stack:
                    cluster_stack.pop()
                continue
            m_rk = re.match(r"^rankdir\s*=\s*\"?(TB|TD|BT|LR|RL)\"?$", ln, re.I)
            if m_rk:
                d = m_rk.group(1).upper()
                gm.direction = "TB" if d == "TD" else d
                continue
            m_dir = re.match(r"^(?:direction\s+(TB|TD|BT|LR|RL)|(left\s+to\s+right|top\s+to\s+bottom)\s+direction)$", ln, re.I)
            if m_dir:
                if m_dir.group(1):
                    d = m_dir.group(1).upper()
                    eff_d = "TB" if d == "TD" else d
                else:
                    eff_d = "LR" if "left" in low else "TB"
                if cluster_stack:
                    cid_cur = cluster_stack[-1]
                    if cid_cur in gm.clusters:
                        gm.clusters[cid_cur].direction = eff_d
                else:
                    gm.direction = eff_d
                continue
            if low.startswith(("classdef ", "class ", "style ", "linkstyle ", "node [", "edge [", "graph [")):
                continue
            m_sub = re.match(r"^(?:subgraph|package|frame|folder|cloud|node)\s+(.+?)(?:\s*\{)?$", ln, re.I)
            if m_sub and (low.startswith("subgraph") or ln.endswith("{")):
                raw_sub = m_sub.group(1).rstrip("{").strip()
                m_br = re.match(r"^([\w.-]+)\s*\[(.+)\]$", raw_sub)
                m_as = re.match(r"^\"([^\"]+)\"\s+as\s+([\w.-]+)$", raw_sub, re.I)
                cid, clbl = (m_br.group(1), _unquote(m_br.group(2))) if m_br else ((m_as.group(2), m_as.group(1)) if m_as else (_unquote(raw_sub), _unquote(raw_sub)))
                gm.clusters[cid] = GraphCluster(id=cid, label=clbl)
                cluster_stack.append(cid)
                continue
            m_puml_elem = re.match(r"^(component|database|actor|node|cloud|queue)\s+(?:\"([^\"]+)\"\s+as\s+([\w.-]+)|\[([^\]]+)\]\s+as\s+([\w.-]+)|([\w.-]+))$", ln, re.I)
            if m_puml_elem:
                ek = m_puml_elem.group(1).lower()
                shp_map = {"component": "component", "database": "cylinder", "actor": "actor", "node": "rect", "cloud": "round", "queue": "stadium"}
                eid = m_puml_elem.group(3) or m_puml_elem.group(5) or m_puml_elem.group(6)
                elbl = m_puml_elem.group(2) or m_puml_elem.group(4) or eid
                n_id = _ensure_node(eid, default_shape=shp_map.get(ek, "rect"))
                gm.nodes[n_id].label = _unquote(elbl)
                continue
            m_st_as = re.match(r"^state\s+\"([^\"]+)\"\s+as\s+([\w.-]+)(?:\s*<<([^>]+)>>)?(?:\s*\{)?$", ln, re.I)
            if m_st_as:
                sid = m_st_as.group(2)
                st_kind = (m_st_as.group(3) or "").lower()
                if ln.endswith("{"):
                    gm.clusters[sid] = GraphCluster(id=sid, label=_unquote(m_st_as.group(1)))
                    cluster_stack.append(sid)
                else:
                    n_id = _ensure_node(sid, default_shape="diamond" if "choice" in st_kind else ("fork_bar" if st_kind in ("fork", "join") else "round"))
                    gm.nodes[n_id].label = _unquote(m_st_as.group(1))
                continue
            if kind == "dot":
                m_dn = re.match(r"^(\"[^\"]+\"|[\w.-]+)\s*\[(.+)\]$", ln)
                if m_dn and "->" not in ln and "--" not in ln:
                    nid = _ensure_node(m_dn.group(1))
                    attrs = m_dn.group(2)
                    ml = re.search(r"label\s*=\s*(\"[^\"]*\"|[\w.-]+)", attrs)
                    ms = re.search(r"shape\s*=\s*\"?([\w]+)\"?", attrs)
                    if ml:
                        gm.nodes[nid].label = _unquote(ml.group(1)).strip("{}")
                    if ms:
                        ds = ms.group(1).lower()
                        gm.nodes[nid].shape = "diamond" if "diamond" in ds else ("cylinder" if "cylinder" in ds else ("circle" if "circle" in ds else ("round" if ds in ("ellipse", "oval", "mrecord") else "rect")))
                    continue
            # Edge chains: A -->|lbl| B --> C  or  A -> B : lbl  or  A -> B [label="lbl"]
            parts_probe, last_op_end = _split_edge_chain_top_level(ln)
            if len(parts_probe) >= 4:
                colon_lbl = ""
                dot_lbl = ""
                work_ln = ln
                if kind == "dot" and "[" in work_ln and work_ln.endswith("]"):
                    head_part, attr_part = work_ln.rsplit("[", 1)
                    ml = re.search(r"label\s*=\s*(\"[^\"]*\"|[\w.-]+)", attr_part)
                    if ml:
                        dot_lbl = _unquote(ml.group(1))
                    ms = re.search(r"style\s*=\s*\"?dashed|dotted", attr_part)
                    work_ln = head_part.strip()
                    if ms:
                        work_ln = work_ln.replace("->", "-.->")
                    parts, _ = _split_edge_chain_top_level(work_ln)
                else:
                    cpos = _find_top_level_colon(work_ln, max(0, last_op_end))
                    if cpos > 0:
                        colon_lbl = _unquote(work_ln[cpos + 1 :])
                        work_ln = work_ln[:cpos].strip()
                        parts, _ = _split_edge_chain_top_level(work_ln)
                    else:
                        parts = parts_probe
                # parts = [node0, op0, pipe_lbl0, node1, op1, pipe_lbl1, node2, ...]
                if len(parts) >= 4:
                    prev_ids = [_ensure_node(t, as_target=False) for t in _split_top_level(parts[0], "&") if t.strip()]
                    idx_p = 1
                    while idx_p + 2 < len(parts):
                        op = parts[idx_p]
                        plbl = _unquote(parts[idx_p + 1] or "")
                        is_last = (idx_p + 3 >= len(parts))
                        elbl = plbl or (colon_lbl or dot_lbl if is_last else "")
                        next_ids = [_ensure_node(t, as_target=True) for t in _split_top_level(parts[idx_p + 2], "&") if t.strip()]
                        dashed = "." in op
                        sh = "arrow" if op.startswith("<") else "none"
                        dh = "arrow" if op.endswith(">") else "none"
                        for u in prev_ids:
                            for v in next_ids:
                                if u and v:
                                    gm.edges.append(GraphEdge(src=u, dst=v, label=elbl, line_style="dashed" if dashed else "solid", src_head=sh, dst_head=dh))
                        prev_ids = next_ids
                        idx_p += 3
                    continue
            if kind == "state":
                m_sd = re.match(r"^([\w.-]+)\s*:\s*(.+)$", ln)
                if m_sd and m_sd.group(1) in gm.nodes:
                    gm.nodes[m_sd.group(1)].fields.append(_unquote(m_sd.group(2)))
                    continue
            if re.match(r"^[\w.-]+\s*[\[\(\{]", ln):
                _ensure_node(ln)
    return gm


def parse_uml(code: str, lang: str = "") -> SequenceModel | GraphModel | None:
    lines = _strip_comments_and_directives(code)
    if not lines:
        return None
    kind = _detect_kind(lines, lang)
    if kind == "sequence":
        sm = parse_sequence(lines)
        return sm if (sm.participants and sm.events) or len(sm.participants) >= 2 else None
    if kind in ("class", "er"):
        gm = parse_class_or_er(lines, kind)
        return gm if gm.nodes else None
    gm = parse_flowchart_state_or_dot(lines, kind)
    return gm if (gm.nodes and (gm.edges or len(gm.nodes) >= 1)) else None



