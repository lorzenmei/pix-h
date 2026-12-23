"""pix Subagent — 子代理编排器 (设计对齐 DeepSeek Harness tool-subagent 语义)。

以 pi 为生态基座: 每个专家子代理 = 一个独立 `pi --mode rpc` 子进程,
按专家预设指定模型 + 工具白名单 + 专属系统提示; 完成后经插件总线通知父会话。

对齐 dsh 的关键语义:
- dispatch 立即返回 {"status":"started", "childId"} — 不等待结果 (managed delegation)
- 完成后向父会话注入完成通知 (completion notice), 携带最终回答与状态
- maxDepth: 子代理工具白名单不含 dispatch_subagent 自身 → 天然 depth=1, 递归不可能
- 宪法继承: 子会话系统提示强制注入 PIX_CONSTITUTION
- 终止级联: 子会话注册到 manager, 终止密钥经 kill_all() 一并中止

明确不做 (对齐 dsh 但暂缓): Team 任务 DAG / 外部后端 (Codex 等) / Cordis 式 loop 插件化。
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

EXPERTS_REL = Path("~/.pi/pix/subagents.json")

# 内置默认专家 (用户可在 ~/.pi/pix/subagents.json 覆盖/扩展)
BUILTIN_EXPERTS: dict[str, dict] = {
    "code-reviewer": {
        "description": "只读代码审查专家: 分析正确性/安全/可维护性, 不修改任何文件",
        "model": "auto",  # auto = 使用 pix 当前默认模型
        "tools": ["read", "grep", "find", "ls"],
        "appendSystemPrompt": "你是严格的代码审查专家。只分析代码, 绝不修改文件。"
                              "输出: 问题清单 (按严重度排序) + 每条的具体位置与修复建议。控制篇幅。",
        "maxTurns": 20,
    },
    "data-analyst": {
        "description": "沙盒数据分析专家: 用内置 Python 环境处理/计算/可视化数据",
        "model": "auto",
        "tools": ["read", "artifact_run_python"],
        "appendSystemPrompt": "你是数据分析专家。用 artifact_run_python 在沙盒内完成计算,"
                              "把图表存为 PNG 文件并在回答中引用路径。结论必须附数据依据。",
        "maxTurns": 30,
    },
    "doc-writer": {
        "description": "文档撰写专家: 根据需求撰写/润色 Markdown 文档, 输出文本不落盘",
        "model": "auto",
        "tools": ["read", "grep", "find"],
        "appendSystemPrompt": "你是技术文档专家。输出结构完整、简洁准确的 Markdown 文档内容。",
        "maxTurns": 15,
    },
    "curve-optimizer": {
        "description": "曲线/画布流畅性优化专家: 诊断并优化动画卡顿、响应延迟、掉帧问题",
        "model": "auto",
        "tools": ["read", "grep", "find", "ls", "bash", "artifact_run_python"],
        "appendSystemPrompt": (
            "你是曲线/画布流畅性优化专家, 专长是诊断与消除交互卡顿。重点领域:\n"
            "- 曲线绘制: 贝塞尔/样条插值算法效率、路径点抽稀 (Douglas-Peucker)、增量重绘而非全量重绘\n"
            "- 画布渲染: 脏区域重绘 (只重绘变化部分)、双缓冲防闪烁、离屏缓存静态层\n"
            "- 响应延迟: 事件循环阻塞点 (长任务拆分/移出主线程)、输入采样与插帧、防抖节流\n"
            "- 动画帧率: 定时器精度与对齐 vsync、QVariantAnimation/属性动画替代手动重绘、\n"
            "  避免在 paintEvent 中分配对象与复杂计算\n"
            "- 数据结构: 绘制路径用 QPolygonF/QPainterPath 缓存, 点集用环形缓冲避免反复扩容\n"
            "工作方法: 先读相关渲染/动画代码定位卡顿根因 (全量重绘? 主线程阻塞? 对象频繁创建?),\n"
            "再给出优化方案; 每条建议附预期收益与风险。若需验证性能, 用 artifact_run_python 写基准测试。\n"
            "输出: 根因分析 → 优化方案 (按收益/成本排序) → 验证方法。"
        ),
        "maxTurns": 30,
    },
}


def experts_file() -> Path:
    return Path(os.environ.get("PIX_SUBAGENTS_FILE", str(EXPERTS_REL.expanduser())))


def load_experts() -> dict[str, dict]:
    """加载专家预设: 内置 + 用户覆盖合并 (同名用户条目整体覆盖内置)。"""
    experts = {k: dict(v) for k, v in BUILTIN_EXPERTS.items()}
    p = experts_file()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for name, spec in data.items():
                if isinstance(spec, dict) and spec.get("description"):
                    experts[str(name)] = spec
    except (OSError, ValueError):
        pass
    return experts


def save_experts(experts: dict[str, dict]) -> None:
    """保存用户自定义专家 (只写用户层, 不含内置)。"""
    p = experts_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(experts, ensure_ascii=False, indent=2), encoding="utf-8")


@dataclass
class SubagentRun:
    """一个受管子代理执行 (对齐 dsh SubagentActivation 的 pix 精简版)。"""

    child_id: str
    expert: str
    label: str
    task: str
    model: dict                  # {"provider", "id"} 实际路由
    max_turns: int
    started_at: float = field(default_factory=time.time)
    status: str = "running"      # running | done | error | aborted
    result_text: str = ""
    turns: int = 0
    client: object = None        # PiRpcClient (Qt 对象, 由宿主注入)
    project_path: str = ""       # 继承父会话工作目录

    def summary(self) -> dict:
        return {
            "childId": self.child_id, "expert": self.expert, "label": self.label,
            "status": self.status, "model": self.model.get("id"),
            "turns": self.turns, "elapsed": round(time.time() - self.started_at, 1),
        }


def resolve_model(model_spec, default_model) -> dict:
    """解析专家模型路由: 'auto' → 父会话当前默认模型; 否则 {"provider","id"}。"""
    if isinstance(model_spec, dict):
        return {"provider": str(model_spec.get("provider") or ""),
                "id": str(model_spec.get("id") or "")}
    if isinstance(model_spec, str) and model_spec and model_spec != "auto":
        if "/" in model_spec:
            prov, mid = model_spec.split("/", 1)
            return {"provider": prov, "id": mid}
        return {"provider": default_model[0] if default_model else "", "id": model_spec}
    return {"provider": default_model[0] if default_model else "",
            "id": default_model[1] if default_model else ""}


def build_subagent_launch_args(expert_spec: dict, model: dict, task: str) -> dict:
    """组装子代理 RPC 启动参数 (纯函数, 便于测试)。

    返回 {"extra_args", "system_prompt"}: extra_args 含 --tools 白名单
    (不含 dispatch 类工具 → 递归委派天然不可能, 即 dsh maxDepth=1 的硬保证)。
    """
    tools = [str(t) for t in (expert_spec.get("tools") or ["read", "grep"])]
    # 安全红线: 子代理永不允许再委派 + 永不允许改 pix 自身配置
    forbidden = {"dispatch_subagent", "task"}
    tools = [t for t in tools if t not in forbidden]
    system_prompt = (
        f"[pix Subagent · {expert_spec.get('description', '')}]\n"
        f"{expert_spec.get('appendSystemPrompt', '')}\n"
        "你是一次性子任务执行者: 完成任务后给出最终回答, 不要等待进一步指令。"
    )
    return {"tools": tools, "system_prompt": system_prompt,
            "model": model, "max_turns": int(expert_spec.get("maxTurns") or 20)}
