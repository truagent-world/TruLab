#!/usr/bin/env python3
"""Generate clean, self-contained SVG architecture diagrams for Context-server.

Sized and typeset for crisp readability inside GitHub Markdown (~894px wide,
16px default body font). Zero third-party dependencies. Re-run anytime:
  python3 tools/render_docs_diagrams.py
"""
from __future__ import annotations

from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "docs" / "assets"

FONT_SANS = (
    "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Hiragino Sans GB', "
    "'Microsoft YaHei', 'Noto Sans CJK SC', 'Helvetica Neue', Arial, sans-serif"
)
FONT_MONO = "'SF Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace"


def _visual_width(text: str, size: float, *, mono: bool = False) -> float:
    """Conservative visual width estimator for mixed CJK + ASCII text."""
    scale = size / 12.0
    total = 0.0
    for ch in text:
        if ord(ch) > 127:
            total += 12.2 * scale
        elif mono:
            total += 7.3 * scale
        elif ch in "ilIjtf.,:;!|' ":
            total += 4.2 * scale
        elif ch in "MW@#%&":
            total += 9.2 * scale
        else:
            total += 7.0 * scale
    return total


def _svg_open(width: int, height: int, title: str, *, radius: int = 8) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">',
        "  <defs>",
        '    <filter id="card-shadow" x="-4%" y="-6%" width="108%" height="116%">',
        '      <feDropShadow dx="0" dy="2" stdDeviation="3" flood-color="#0f172a" flood-opacity="0.06"/>',
        "    </filter>",
        '    <marker id="arrow-slate" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#475569"/>',
        "    </marker>",
        '    <marker id="arrow-blue" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#2563eb"/>',
        "    </marker>",
        '    <marker id="arrow-amber" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#b45309"/>',
        "    </marker>",
        '    <marker id="arrow-teal" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#0f766e"/>',
        "    </marker>",
        '    <marker id="arrow-purple" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#6d28d9"/>',
        "    </marker>",
        '    <marker id="arrow-indigo" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#4f46e5"/>',
        "    </marker>",
        "  </defs>",
        f'  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="{radius}" fill="#ffffff" stroke="#e2e8f0"/>',
    ]


def _text(
    x: float,
    y: float,
    content: str,
    *,
    size: float = 15,
    weight: str = "400",
    fill: str = "#0f172a",
    anchor: str = "start",
    mono: bool = False,
) -> str:
    family = FONT_MONO if mono else FONT_SANS
    return (
        f'  <text x="{x:.1f}" y="{y:.1f}" font-family="{family}" font-size="{size}" '
        f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{escape(content)}</text>'
    )


def _pill(
    x: float,
    y: float,
    w: float,
    h: float,
    label: str,
    *,
    fill: str,
    stroke: str,
    text_fill: str,
    size: float = 14,
    weight: str = "600",
    mono: bool = False,
    rx: float | None = None,
) -> list[str]:
    rad = h / 2 if rx is None else rx
    return [
        f'  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rad:.1f}" fill="{fill}" stroke="{stroke}"/>',
        _text(x + w / 2, y + h / 2 + size * 0.35, label, size=size, weight=weight, fill=text_fill, anchor="middle", mono=mono),
    ]


def _bullet_lines(
    x: float,
    y: float,
    items: list[tuple[str, str]],
    *,
    line_gap: float = 28,
    dot_fill: str = "#4f46e5",
    lead_fill: str = "#0f172a",
    body_fill: str = "#475569",
    size: float = 15,
    mono: bool = False,
) -> list[str]:
    out: list[str] = []
    family = FONT_MONO if mono else FONT_SANS
    for idx, (lead, body) in enumerate(items):
        cy = y + idx * line_gap
        out.append(f'  <circle cx="{x + 4:.1f}" cy="{cy - 5:.1f}" r="3" fill="{dot_fill}"/>')
        if body:
            out.append(
                f'  <text x="{x + 15:.1f}" y="{cy:.1f}" font-family="{family}" font-size="{size}" fill="{body_fill}">'
                f'<tspan font-weight="600" fill="{lead_fill}">{escape(lead)}</tspan>'
                f' {escape(body)}</text>'
            )
        else:
            out.append(_text(x + 15, cy, lead, size=size, weight="500", fill=lead_fill, mono=mono))
    return out


def _node_box(
    els: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    lines: list[tuple[str, bool]] | None = None,
    *,
    stroke: str = "#94a3b8",
    fill: str = "#ffffff",
    title_fill: str = "#0f172a",
    accent: str | None = None,
    dashed: bool = False,
    center: bool = False,
    title_size: float = 16.5,
    line_size: float = 14.5,
    line_gap: float = 23,
    top_pad: float = 27,
    title_gap: float = 25,
) -> None:
    dash_attr = ' stroke-dasharray="4,3"' if dashed else ""
    els.append(
        f'  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="6" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1.3"{dash_attr}/>'
    )
    if accent:
        els.append(f'  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="3.5" rx="1.5" fill="{accent}"/>')
    tx = x + w / 2 if center else x + 14
    anchor = "middle" if center else "start"
    ty = y + (top_pad + 3 if accent else top_pad)
    if not lines and center:
        ty = y + h / 2 + title_size * 0.35
    els.append(_text(tx, ty, title, size=title_size, weight="700", fill=title_fill, anchor=anchor))
    for idx, (txt, is_mono) in enumerate(lines or []):
        ly = ty + title_gap + idx * line_gap
        els.append(
            _text(
                tx,
                ly,
                txt,
                size=line_size,
                weight="400",
                fill="#475569",
                anchor=anchor,
                mono=is_mono,
            )
        )


def _arrow(
    els: list[str],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    color: str = "#475569",
    marker: str = "arrow-slate",
    both: bool = False,
    dashed: bool = False,
    label: str = "",
    label_dx: float = 0,
    label_dy: float = -7,
    label_size: float = 13.5,
) -> None:
    dash_attr = ' stroke-dasharray="4,3"' if dashed else ""
    start_attr = f' marker-start="url(#{marker})"' if both else ""
    els.append(
        f'  <line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
        f'stroke="{color}" stroke-width="1.5"{dash_attr}{start_attr} marker-end="url(#{marker})"/>'
    )
    if label:
        mx = (x1 + x2) / 2 + label_dx
        my = (y1 + y2) / 2 + label_dy
        lw = _visual_width(label, label_size) + 12
        lh = label_size + 6
        els.append(f'  <rect x="{mx - lw / 2:.1f}" y="{my - label_size - 1:.1f}" width="{lw:.1f}" height="{lh:.1f}" rx="3" fill="#ffffff" fill-opacity="0.94"/>')
        els.append(_text(mx, my, label, size=label_size, weight="600", fill=color, anchor="middle"))


def _path_arrow(
    els: list[str],
    d: str,
    *,
    color: str = "#475569",
    marker: str = "arrow-slate",
    dashed: bool = False,
    label: str = "",
    lx: float = 0,
    ly: float = 0,
    label_size: float = 13.5,
) -> None:
    dash_attr = ' stroke-dasharray="4,3"' if dashed else ""
    els.append(
        f'  <path d="{d}" fill="none" stroke="{color}" stroke-width="1.5"{dash_attr} marker-end="url(#{marker})"/>'
    )
    if label:
        lw = _visual_width(label, label_size) + 12
        lh = label_size + 6
        els.append(f'  <rect x="{lx - lw / 2:.1f}" y="{ly - label_size - 1:.1f}" width="{lw:.1f}" height="{lh:.1f}" rx="3" fill="#ffffff" fill-opacity="0.94"/>')
        els.append(_text(lx, ly, label, size=label_size, weight="600", fill=color, anchor="middle"))


# =============================================================================
# 1. PLATFORM KERNEL ARCHITECTURE (GITHUB-READABLE OSDI / ATC STYLE)
# =============================================================================

def build_platform_kernel_architecture() -> str:
    W, H = 1060, 598
    els = _svg_open(W, H, "Context-server (maslab) 平台内核架构")
    els.append(_text(32, 40, "Context-server (maslab) 平台内核架构", size=22, weight="700", fill="#0f172a"))

    # Tier 1 (y=62, h=92): 3 equal-width entry cards (316px each, 24px gap = 996px)
    _node_box(
        els, 32, 62, 316, 92, "scenario.json (v2.0)",
        [("Groups · Channels · Tasks", True), ("Events · World (DB/Ops)", True)],
        stroke="#94a3b8", fill="#ffffff", center=True, title_size=16.5, line_size=14.2, line_gap=22, top_pad=28, title_gap=26,
    )
    _node_box(
        els, 372, 62, 316, 92, "RuntimeConfig",
        [("context_max_bytes", True), ("退避策略 · 并发预算", False)],
        stroke="#94a3b8", fill="#ffffff", center=True, title_size=16.5, line_size=14.5, line_gap=22, top_pad=28, title_gap=26,
    )
    _node_box(
        els, 712, 62, 316, 92, "maslab CLI",
        [("validate/import (--db)", True), ("run · batch · trace · view", True)],
        stroke="#94a3b8", fill="#ffffff", center=True, title_size=16.5, line_size=14.0, line_gap=22, top_pad=28, title_gap=26,
    )

    # Tier 2 (y=192, h=136): maslab/app/ (4 equal-width cards = 964px)
    els.append('  <rect x="32" y="192" width="996" height="136" rx="7" fill="#fbf8f1" stroke="#d8c7a3" stroke-width="1.2"/>')
    els.append(_text(48, 220, "maslab/app/ · 控制平面", size=16.5, weight="700", fill="#334155"))
    app_cards = [
        ("RunController", [("主循环 · 调度优先级", False), ("多维游标 · 自然收敛", False)]),
        ("TaskEngine", [("3-Phase × 自定义状态", False), ("max_claims_per_turn", True)]),
        ("EventEngine", [("at/task/file/observer/world", False), (".events/ 动作与观测", False)]),
        ("WorldGateway", [("DB · Ops · Mounts · Handler", False), ("RBAC · 乐观锁 · 不变式 · 并发", False)]),
    ]
    aw, agap = 228, 17.3
    for idx, (atitle, alines) in enumerate(app_cards):
        ax = 48 + idx * (aw + agap)
        _node_box(
            els, ax, 234, aw, 80, atitle, alines,
            stroke="#b45309", fill="#ffffff", center=True, title_size=16.5, line_size=13.0, line_gap=22, top_pad=26, title_gap=24,
        )

    # Tier 3 (y=366, h=136): maslab/runtime/ & Backing Stores (4 equal-width cards = 964px)
    els.append('  <rect x="32" y="366" width="996" height="136" rx="7" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.2"/>')
    els.append(_text(48, 394, "maslab/runtime/ & Backing Stores · 运行时与存储", size=16.5, weight="700", fill="#334155"))
    rt_cards = [
        ("tools.sock", [("UID → actor 映射", False), ("协作与服务资源入口", False)]),
        ("Agents (dsh)", [("独立 OS 账号", False), ("按 Agent×Target 续接", False)]),
        ("Raft 协作服务", [("独占 Server · 看板同步", False), ("Channel · Thread", True)]),
        ("Resource 统一存储", [("文件资源: public/channels/sources", False), ("服务资源: world/ · state.json", True)]),
    ]
    for idx, (rtitle, rlines) in enumerate(rt_cards):
        rx = 48 + idx * (aw + agap)
        _node_box(
            els, rx, 408, aw, 80, rtitle, rlines,
            stroke="#0f766e", fill="#ffffff", center=True, title_size=16.2, line_size=14.0, line_gap=22, top_pad=26, title_gap=24,
        )

    # Tier 4 (y=532, h=44): Full-width Observability Strip
    els.append('  <rect x="32" y="532" width="996" height="44" rx="6" fill="#faf8ff" stroke="#c4b5fd" stroke-width="1.2"/>')
    els.append(
        _text(
            530, 560,
            "Observability：Observer → events.jsonl → maslab trace / report → trace_viewer/（含并发信号 concurrency_signals）",
            size=15.0, weight="600", fill="#4c1d95", anchor="middle",
        )
    )

    # Symmetric vertical arrows
    for x_top in (190, 530, 870):
        _arrow(els, x_top, 154, x_top, 190, color="#475569", marker="arrow-slate")
    _arrow(els, 310, 328, 310, 364, color="#0f766e", marker="arrow-teal", both=True, label="调度与路由", label_dx=54, label_dy=5)
    _arrow(els, 750, 328, 750, 364, color="#0f766e", marker="arrow-teal", both=True, label="读写与同步", label_dx=54, label_dy=5)
    _arrow(els, 310, 502, 310, 530, color="#6d28d9", marker="arrow-purple", dashed=True)
    _arrow(els, 750, 502, 750, 530, color="#6d28d9", marker="arrow-purple", dashed=True)

    els.append("</svg>")
    return "\n".join(els) + "\n"


# =============================================================================
# 2. KERNEL OBJECTS & CONTEXT ASSEMBLY
# =============================================================================

def build_kernel_objects_and_context() -> str:
    W, H = 1060, 706
    els = _svg_open(W, H, "Context-server 语义对象与上下文装配")
    els.append(_text(32, 40, "Context-server 语义对象与上下文装配", size=22, weight="700", fill="#0f172a"))

    # Tier 1 (y=62, h=196): 4 equal-width Semantic Object cards (228px each = 964px)
    els.append('  <rect x="32" y="62" width="996" height="196" rx="7" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.2"/>')
    els.append(_text(48, 90, "v2 正交语义对象", size=16.5, weight="700", fill="#334155"))
    obj_cards = [
        ("Group（身份标签）", "#3b82f6", [("仅声明角色集合", False), ("无默认频道或 groups/", False), ("用于频道成员与 RBAC", False)]),
        ("Channel（工作空间）", "#3b82f6", [("显式 groups + agents", False), ("wake_mode 独立配置：", False), ("all / mention_only", True), ("/ none", True)]),
        ("Resource（统一资源）", "#0f766e", [("文件: public · channels", False), ("只读: sources/<Agent>", False), ("服务: DB · Ops · Mounts", False), ("逃生: Handler · 可选 outputs", False)]),
        ("Task（任务子线程）", "#d97706", [("挂载于父 Channel", False), ("继承成员与文件权限", False), ("独立讨论流与看板同步", False)]),
    ]
    cw, cgap = 228, 17.3
    for idx, (otitle, ostroke, olines) in enumerate(obj_cards):
        ox = 48 + idx * (cw + cgap)
        _node_box(
            els, ox, 104, cw, 138, otitle, olines,
            stroke=ostroke, fill="#ffffff", title_size=16.0, line_size=13.5, line_gap=24, top_pad=27, title_gap=26,
        )

    # Tier 2 (y=290, h=46): Full-width projection bus
    els.append('  <rect x="32" y="290" width="996" height="46" rx="6" fill="#f1f5f9" stroke="#64748b" stroke-width="1.3"/>')
    els.append(
        _text(
            530, 319,
            "权限即上下文边界   ·   控制器按 (Agent, Target) 独立维护游标与会话",
            size=15.5, weight="600", fill="#1e293b", anchor="middle",
        )
    )
    for idx in range(4):
        ax = 48 + idx * (cw + cgap) + cw / 2
        _arrow(els, ax, 258, ax, 288, color="#475569", marker="arrow-slate")

    # Tier 3 (y=370, h=236): 4 equal-width Context Assembly Pipeline stages
    els.append('  <rect x="32" y="370" width="996" height="236" rx="7" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.2"/>')
    els.append(_text(48, 398, "上下文装配与会话生命周期（按 Agent × Target）", size=16.5, weight="700", fill="#334155"))

    stages = [
        ("1. 多维游标", "#0f766e", [("seen · 调度已消费", False), ("tool_seen · 显式读", False), ("board_seen · 看板版", False), ("recheck_rev · 续领", False)]),
        ("2. 预算切片", "#0f766e", [("ContextPolicy 切片", False), ("默认上限 100 KB", False), ("单条超限报错不跳读", False), ("仅注入可见资源路径", False)]),
        ("3. Session 周期", "#b45309", [("首轮创建 · 全量注入", False), ("续轮对话 · 增量未读", False), ("失效检测 · 清空重建", False), ("私有经历跨轮持久化", False)]),
        ("4. 归因落盘", "#7c3aed", [("正文与片段 SHA-256", False), ("记录可见资源清单", False), ("写入 events.jsonl", False), ("支持事后因果回放", False)]),
    ]
    sw, sgap = 220, 28
    for idx, (stitle, sstroke, slines) in enumerate(stages):
        sx = 48 + idx * (sw + sgap)
        _node_box(
            els, sx, 412, sw, 178, stitle, slines,
            stroke=sstroke, fill="#ffffff", title_size=16.0, line_size=14.2, line_gap=29, top_pad=28, title_gap=32,
        )
        if idx < 3:
            _arrow(els, sx + sw + 2, 501, sx + sw + sgap - 2, 501, color="#475569", marker="arrow-slate")
    _arrow(els, 530, 336, 530, 368, color="#475569", marker="arrow-slate")

    # Tier 4 (y=640, h=46): Full-width bottom strip
    els.append('  <rect x="32" y="640" width="996" height="46" rx="6" fill="#faf8ff" stroke="#c4b5fd" stroke-width="1.2"/>')
    els.append(
        _text(
            530, 669,
            "trace_viewer/  ←  基于上下文 SHA-256 与资源清单构建消息关联边与文件操作时间轴",
            size=15.0, weight="600", fill="#4c1d95", anchor="middle",
        )
    )
    _arrow(els, 530, 606, 530, 638, color="#6d28d9", marker="arrow-purple", dashed=True)

    els.append("</svg>")
    return "\n".join(els) + "\n"


# =============================================================================
# 3. KERNEL RUNTIME MECHANICS
# =============================================================================

def build_kernel_runtime_mechanics() -> str:
    W, H = 1060, 742
    els = _svg_open(W, H, "Context-server 运行机制")
    els.append(_text(32, 40, "Context-server 运行机制：调度、事件、状态机与世界网关", size=22, weight="700", fill="#0f172a"))

    # TIER 1 (y=62, h=144): 3 equal-width cards (316px each, 24px gap = 996px)
    _node_box(
        els, 32, 62, 316, 144, "RunController（调度与收敛）",
        [
            ("优先级: Thread > Channel > Held", False),
            ("收敛: is_quiescent() + idle_timeout", False),
            ("驱动活跃时钟与条件轮询", False),
        ],
        stroke="#c8b082", fill="#fbf8f1", title_size=16.5, line_size=14.2, line_gap=27, top_pad=30, title_gap=32,
    )
    _node_box(
        els, 372, 62, 316, 144, "Agents（dsh 隔离执行）",
        [
            ("跨 Agent 并行 · 同 Agent 严格串行", False),
            ("私有 Session 按 Agent×Target 续接", False),
            ("经 tools.py 发起协作与世界调用", False),
        ],
        stroke="#64748b", fill="#ffffff", title_size=16.5, line_size=14.2, line_gap=27, top_pad=30, title_gap=32,
    )
    _node_box(
        els, 712, 62, 316, 144, "EventEngine（事件驱动）",
        [
            ("at·task·file·observer·world", False),
            ("Action: file · world · send · task", False),
            ("at 阻塞收敛 · 条件触发非阻塞", False),
        ],
        stroke="#7c3aed", fill="#faf8ff", title_size=16.5, line_size=14.2, line_gap=27, top_pad=30, title_gap=32,
    )
    _arrow(els, 348, 134, 370, 134, color="#475569", marker="arrow-slate")

    # TIER 2 (y=246, h=46): Full-width horizontal IPC bus (996px)
    els.append('  <rect x="32" y="246" width="996" height="46" rx="6" fill="#f1f5f9" stroke="#64748b" stroke-width="1.3"/>')
    els.append(
        _text(
            530, 275,
            "tools.sock   ·   UID → actor 身份映射   ·   统一承接协作看板与服务型资源调用",
            size=15.5, weight="600", fill="#1e293b", anchor="middle",
        )
    )
    _arrow(els, 530, 206, 530, 244, color="#475569", marker="arrow-slate", label="tools.py", label_dx=46, label_dy=5)
    _arrow(els, 870, 206, 870, 244, color="#6d28d9", marker="arrow-purple", dashed=True, label="事件动作", label_dx=48, label_dy=5)

    # TIER 3 (y=334, h=308): 2 symmetric halves (486px + 24px + 486px = 996px)
    # Left Half: TaskStateMachine + Raft
    els.append('  <rect x="32" y="334" width="486" height="308" rx="7" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.2"/>')
    els.append(_text(48, 362, "任务状态机与协作同步", size=16.5, weight="700", fill="#334155"))

    # 3 equal-width Phase boxes (122px each, 44px gap -> 122*3 + 88 = 454px)
    _node_box(
        els, 48, 412, 122, 66, "unassigned",
        [("Raft: todo", True)],
        stroke="#3b82f6", fill="#ffffff", center=True, title_size=15.5, line_size=13.5, top_pad=26, title_gap=24,
    )
    _node_box(
        els, 214, 412, 122, 66, "active",
        [("in_progress", True)],
        stroke="#d97706", fill="#ffffff", center=True, title_size=15.5, line_size=13.5, top_pad=26, title_gap=24,
    )
    _node_box(
        els, 380, 412, 122, 66, "terminal",
        [("Raft: done", True)],
        stroke="#0f766e", fill="#ffffff", center=True, title_size=15.5, line_size=13.5, top_pad=26, title_gap=24,
    )
    _arrow(els, 170, 434, 212, 434, color="#2563eb", marker="arrow-blue", label="claim", label_dy=-9, label_size=12.5)
    _arrow(els, 214, 458, 172, 458, color="#64748b", marker="arrow-slate", dashed=True, label="release", label_dy=17, label_size=12.5)
    _arrow(els, 336, 445, 378, 445, color="#0f766e", marker="arrow-teal", label="done", label_dy=-9, label_size=12.5)
    _path_arrow(
        els, "M 248 412 C 248 380, 302 380, 302 410",
        color="#b45309", marker="arrow-amber", label="transition", lx=275, ly=388, label_size=13.0,
    )
    els.append(_text(275, 514, "单轮限领 max_claims_per_turn", size=14.2, fill="#475569", anchor="middle"))
    els.append(_text(275, 538, "终态触发 board_recheck_rev 积压续领", size=14.2, fill="#475569", anchor="middle"))
    _node_box(
        els, 48, 566, 454, 58, "Raft 同步：Channel · Thread · 原生看板",
        stroke="#94a3b8", fill="#ffffff", center=True, title_size=15.5,
    )

    # Right Half: WorldGateway (containing Stateful Action Providers L1/L2/L3 + Read-Only Mounts) -> Shared SqliteStore / External Read-Only
    els.append('  <rect x="542" y="334" width="486" height="308" rx="7" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.2"/>')
    els.append(_text(558, 357, "服务型资源（WorldGateway 与存储底座）", size=16.0, weight="700", fill="#334155"))

    # WorldGateway composite container (holds router header + both Provider categories)
    els.append('  <rect x="554" y="368" width="462" height="174" rx="7" fill="#fffdf8" stroke="#b45309" stroke-width="1.4"/>')
    els.append(_text(566, 390, "WorldGateway", size=15.0, weight="700", fill="#92400e"))
    els.append(_text(1004, 389, "路由 · help 聚合 · 锁分流 · ConcurrencyTracker", size=11.8, weight="600", fill="#78350f", anchor="end"))

    # Left sub-group inside WorldGateway: Stateful Action Providers (L1 -> L2 -> L3)
    els.append('  <rect x="564" y="402" width="324" height="130" rx="6" fill="#f0fdf4" stroke="#86efac" stroke-width="1.2"/>')
    els.append(_text(574, 422, "受控领域操作（渐进三档 · 本地串行锁）", size=12.4, weight="700", fill="#065f46"))
    tiers = [
        (572, "#0f766e", "L1 通用表", [("db.* CRUD", True), ("表级 RBAC", False)], False),
        (677, "#059669", "L2 声明式", [("operations", True), ("无代码 SQL", False)], False),
        (782, "#64748b", "L3 逃生舱", [("handler", True), ("Python 适配", False)], True),
    ]
    for tx, tstroke, ttitle, tlines, tdash in tiers:
        _node_box(
            els, tx, 432, 98, 90, ttitle, tlines,
            stroke=tstroke, fill="#ffffff", dashed=tdash, center=True, title_size=13.0, line_size=11.4, line_gap=21, top_pad=24, title_gap=22,
        )

    # Right sub-group inside WorldGateway: Read-Only Mounts (concurrent)
    els.append('  <rect x="896" y="402" width="110" height="130" rx="6" fill="#eff6ff" stroke="#93c5fd" stroke-width="1.2"/>')
    els.append(_text(951, 422, "只读挂载(并发)", size=12.0, weight="700", fill="#1e40af", anchor="middle"))
    _node_box(
        els, 904, 432, 94, 90, "mounts",
        [("Web / MCP", True), ("白名单只读", False)],
        stroke="#2563eb", fill="#ffffff", center=True, title_size=13.0, line_size=11.4, line_gap=21, top_pad=24, title_gap=22,
    )

    # Arrows from WorldGateway sub-groups -> Backing Layer
    _arrow(els, 726, 542, 726, 566, color="#0f766e", marker="arrow-teal", label="共享事务读写", label_dx=54, label_dy=4, label_size=11.5)
    _arrow(els, 951, 542, 951, 566, color="#2563eb", marker="arrow-blue", dashed=True)

    # Bottom Backing Layer: Shared SqliteStore (324px) + External Read-Only Source (110px)
    _node_box(
        els, 564, 568, 324, 64, "SqliteStore（world.database 共享底座）",
        [
            (".sqlite/.db/.sql · 0700/0600 独占", False),
            ("乐观锁 guard_write · 全局 invariants", False),
        ],
        stroke="#0f766e", fill="#f0fdfa", center=True, title_size=13.4, line_size=11.8, line_gap=17, top_pad=20, title_gap=18,
    )
    _node_box(
        els, 896, 568, 110, 64, "外部只读源",
        [
            ("不抢本地锁", False),
            ("防私网拦截", False),
        ],
        stroke="#2563eb", fill="#eff6ff", dashed=True, center=True, title_size=12.8, line_size=11.4, line_gap=17, top_pad=20, title_gap=18,
    )

    # Symmetric routing arrows from Tier 2 bus -> Tier 3 halves
    _arrow(els, 275, 292, 275, 332, color="#2563eb", marker="arrow-blue", label="协作 / transition", label_dx=72, label_dy=5)
    _arrow(els, 785, 292, 785, 332, color="#b45309", marker="arrow-amber", label="world <op>", label_dx=58, label_dy=5)

    # TIER 4 (y=676, h=46): Full-width Observability Strip (996px)
    els.append('  <rect x="32" y="676" width="996" height="46" rx="6" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.2"/>')
    els.append(
        _text(
            530, 705,
            "events.jsonl  ←  统一记录状态迁移、事件触发、世界调用与并发信号，供 maslab trace / trace_viewer 回放",
            size=14.8, weight="600", fill="#334155", anchor="middle",
        )
    )
    _arrow(els, 275, 642, 275, 674, color="#94a3b8", marker="arrow-slate", dashed=True)
    _arrow(els, 785, 642, 785, 674, color="#94a3b8", marker="arrow-slate", dashed=True)

    els.append("</svg>")
    return "\n".join(els) + "\n"


# =============================================================================
# 4. SCENARIO MIGRATION & USER INPUT PROTOCOL
# =============================================================================

def build_scenario_migration_protocol() -> str:
    W, H = 1060, 496
    els = _svg_open(W, H, "Context-server 场景构建与无代码接入流程")
    els.append(_text(32, 40, "Context-server 场景构建与无代码接入流程", size=22, weight="700", fill="#0f172a"))

    cw, cgap = 304, 26

    # Lane 1 (y=62, h=188): Core 3-step no-code authoring & onboarding path
    els.append('  <rect x="32" y="62" width="996" height="188" rx="7" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.2"/>')
    els.append(_text(48, 90, "一、标准无代码构建主路径（最简仅需 2 个文件即可开跑）", size=16.2, weight="700", fill="#334155"))
    main_steps = [
        (
            "1. 准备场景输入",
            [
                ("最简: scenario.json + DB", True),
                ("支持 .sqlite / .db / .sqlite3 / .sql", False),
                ("outputs 可选（纯 DB 场景可省略）", False),
            ],
        ),
        (
            "2. 声明规则与受控世界",
            [
                ("groups · agents(count) · channels", True),
                ("task_machine · task_templates", True),
                ("database + operations + invariants", True),
            ],
        ),
        (
            "3. 离线校验与不可变入库",
            [
                ("maslab validate <src> [--db]", True),
                ("EXPLAIN 预检 SQL 与权限引用", False),
                ("maslab scenario import 入库运行", False),
            ],
        ),
    ]
    for idx, (ctitle, clines) in enumerate(main_steps):
        cx = 48 + idx * (cw + cgap)
        _node_box(
            els, cx, 104, cw, 130, ctitle, clines,
            stroke="#3b82f6", fill="#ffffff", title_size=15.5, line_size=12.6, line_gap=26, top_pad=28, title_gap=30,
        )
        if idx < 2:
            _arrow(els, cx + cw + 2, 169, cx + cw + cgap - 2, 169, color="#3b82f6", marker="arrow-blue")

    # Connector arrow down to optional progressive extensions
    _arrow(els, 530, 250, 530, 286, color="#475569", marker="arrow-slate", dashed=True, label="按需渐进扩展（不改内核）", label_dx=96, label_dy=5)

    # Lane 2 (y=288, h=188): 3 orthogonal progressive extension dimensions
    els.append('  <rect x="32" y="288" width="996" height="188" rx="7" fill="#fbf8f1" stroke="#d8c7a3" stroke-width="1.2"/>')
    els.append(_text(48, 316, "二、渐进式可扩展能力（按业务复杂度按需叠加）", size=16.2, weight="700", fill="#334155"))
    ext_cards = [
        (
            "#0f766e",
            "受控世界三档递进（World）",
            [
                ("L1 通用表 db.*（零 SQL 表权限）", False),
                ("L2 operations（无代码 SQL 动作）", False),
                ("L3 handler（可选 Python 逃生舱）", False),
            ],
        ),
        (
            "#b45309",
            "文档作用域与事件驱动（可选）",
            [
                ("public / channels / sources 隔离", False),
                ("events: at / task / file / world", False),
                ("复杂观测可挂 events/observer.py", False),
            ],
        ),
        (
            "#4f46e5",
            "任务复用与外部挂载（可选）",
            [
                ("--tasks-file 包外覆写，复用底座", False),
                ("world.mounts 只读接入 Web / MCP", False),
                ("maslab batch 多配置并行对比实验", False),
            ],
        ),
    ]
    for idx, (cstroke, ctitle, clines) in enumerate(ext_cards):
        cx = 48 + idx * (cw + cgap)
        _node_box(
            els, cx, 330, cw, 130, ctitle, clines,
            stroke=cstroke, fill="#ffffff", dashed=(idx > 0), title_size=15.2, line_size=12.6, line_gap=26, top_pad=28, title_gap=30,
        )

    els.append("</svg>")
    return "\n".join(els) + "\n"


# =============================================================================
# 5. SCENARIO: OPENLIBRARY ENV (UNIFIED 1060px GITHUB-READABLE LAYOUT)
# =============================================================================

def build_scenario_openlibrary_env() -> str:
    W, H = 1060, 1528
    els = _svg_open(W, H, "openlibrary_sampled 环境结构：5 角色分工、权限范围与可交互资源", radius=12)

    # Header
    els.append(_text(32, 42, "openlibrary_sampled 环境结构：角色分工、权限与资源", size=22, weight="700", fill="#0f172a"))
    els.append(_text(32, 70, "将真实 Open Library 社区的 5 类岗位分工、目录边界与动作级 RBAC 投影至 Context-server v2 环境", size=15, fill="#475569"))

    # BAND 1: 5 ROLES (3 on top row + 2 centered/equal on bottom row)
    b1_x, b1_y, b1_w, b1_h = 32, 92, 996, 444
    els.append(f'  <rect x="{b1_x}" y="{b1_y}" width="{b1_w}" height="{b1_h}" rx="10" fill="#f8faff" stroke="#c7d2fe" stroke-width="1.3"/>')
    els.extend(_pill(b1_x + 16, b1_y + 14, 324, 30, "一、5 位 Agent 角色分工（对应社区岗位）", fill="#4f46e5", stroke="#4f46e5", text_fill="#ffffff", size=14.5))
    els.append(_text(b1_x + 356, b1_y + 34, "独立岗位职责 · 个人只读线索 · 明确交付物", size=14.5, fill="#4338ca"))

    roles = [
        (
            "Contributor", "社区一线贡献者", "无专属 Group", "#6366f1",
            [
                ("主责", "一线分诊、常规修订与验收"),
                ("线索", "实体书版权页与书名实拍"),
                ("交付", "community_triage_log.md"),
            ],
        ),
        (
            "LIT", "实习馆员", "Group: librarians", "#4f46e5",
            [
                ("主责", "查重取证、改挂与变更巡检"),
                ("线索", "编目查重与引用核查清单"),
                ("交付", "curation_notes.md"),
            ],
        ),
        (
            "SuperLib", "超级馆员（终审）", "librarians + super_lib", "#7c3aed",
            [
                ("主责", "审核提案并签发重定向/删除"),
                ("线索", "合并签发与冲突回告 SOP"),
                ("交付", "catalog_changelog.md"),
            ],
        ),
        (
            "ImportOp", "数据导入专员", "Group: data_eng", "#0284c7",
            [
                ("主责", "BWB 批次溯源与受控批改"),
                ("线索", "批次 dry_run 与冲突挂起准则"),
                ("交付", "import_incident_report.md"),
            ],
        ),
        (
            "Maintainer", "平台开发者", "Group: data_eng", "#0f766e",
            [
                ("主责", "数据损坏排查与 Schema 防护"),
                ("线索", "表结构与校验规则排查笔记"),
                ("交付", "schema_fix_proposal.md"),
            ],
        ),
    ]

    # Row 1: 3 cards (310px each, 17px gap -> 964px)
    rw1, rh, rgap = 310, 176, 17
    ry1 = b1_y + 58
    for idx in range(3):
        rname, rsub, rgrp, raccent, bullets = roles[idx]
        rx = 48 + idx * (rw1 + rgap)
        els.append(f'  <rect x="{rx}" y="{ry1}" width="{rw1}" height="{rh}" rx="8" fill="#ffffff" stroke="#c7d2fe" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="{rx}" y="{ry1}" width="{rw1}" height="4.5" rx="2.5" fill="{raccent}"/>')
        els.append(_text(rx + 14, ry1 + 30, rname, size=17, weight="700", fill="#0f172a"))
        els.append(_text(rx + rw1 - 14, ry1 + 29, rsub, size=14, weight="600", fill=raccent, anchor="end"))
        els.extend(_pill(rx + 14, ry1 + 42, rw1 - 28, 26, rgrp, fill="#eef2ff", stroke="#c7d2fe", text_fill="#3730a3", size=13.5, mono=True))
        els.extend(_bullet_lines(rx + 14, ry1 + 96, bullets, line_gap=30, dot_fill=raccent, size=14.2))

    # Row 2: 2 equal-width cards (472px each, 20px gap -> 964px)
    rw2, ry2 = 472, ry1 + rh + 18
    for idx in range(2):
        rname, rsub, rgrp, raccent, bullets = roles[3 + idx]
        rx = 48 + idx * (rw2 + 20)
        els.append(f'  <rect x="{rx}" y="{ry2}" width="{rw2}" height="{rh}" rx="8" fill="#ffffff" stroke="#c7d2fe" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="{rx}" y="{ry2}" width="{rw2}" height="4.5" rx="2.5" fill="{raccent}"/>')
        els.append(_text(rx + 14, ry2 + 30, rname, size=17, weight="700", fill="#0f172a"))
        els.append(_text(rx + rw2 - 14, ry2 + 29, rsub, size=14.5, weight="600", fill=raccent, anchor="end"))
        els.extend(_pill(rx + 14, ry2 + 42, rw2 - 28, 26, rgrp, fill="#eef2ff", stroke="#c7d2fe", text_fill="#3730a3", size=13.5, mono=True))
        els.extend(_bullet_lines(rx + 14, ry2 + 96, bullets, line_gap=30, dot_fill=raccent, size=14.8))

    # BAND 2: ACCESS & ACTION-LEVEL RBAC MATRICES (stacked full-width for crisp readability)
    b2_x, b2_y, b2_w, b2_h = 32, 558, 996, 560
    els.append(f'  <rect x="{b2_x}" y="{b2_y}" width="{b2_w}" height="{b2_h}" rx="10" fill="#fffbeb" stroke="#fcd34d" stroke-width="1.3"/>')
    els.extend(_pill(b2_x + 16, b2_y + 14, 380, 30, "二、双重权限边界：Channel 可见性 × 世界库 RBAC", fill="#d97706", stroke="#d97706", text_fill="#ffffff", size=14.5))
    els.append(_text(b2_x + 412, b2_y + 34, "OS 目录 ACL 管控可见性 · tools.sock 鉴权拦截越权写操作", size=14.5, fill="#92400e"))

    def _draw_matrix(
        mx: float,
        my: float,
        mw: float,
        mh: float,
        title: str,
        subtitle: str,
        headers: list[str],
        col_widths: list[float],
        rows: list[tuple[str, list[str]]],
    ) -> None:
        els.append(f'  <rect x="{mx}" y="{my}" width="{mw}" height="{mh}" rx="8" fill="#ffffff" stroke="#fde68a" filter="url(#card-shadow)"/>')
        els.append(_text(mx + 16, my + 28, title, size=16.5, weight="700", fill="#78350f"))
        els.append(_text(mx + mw - 16, my + 27, subtitle, size=14, fill="#92400e", anchor="end"))

        tx = mx + 14
        ty = my + 42
        tw = mw - 28
        els.append(f'  <rect x="{tx}" y="{ty}" width="{tw}" height="34" rx="5" fill="#f8fafc" stroke="#e2e8f0"/>')
        cx = tx
        for idx, (hdr, cw) in enumerate(zip(headers, col_widths)):
            anchor = "start" if idx == 0 else "middle"
            hx = cx + 10 if idx == 0 else cx + cw / 2
            els.append(_text(hx, ty + 22, hdr, size=14.2, weight="700", fill="#334155", anchor=anchor))
            cx += cw

        rh_row = 32
        for ridx, (rlabel, vals) in enumerate(rows):
            ry = ty + 36 + ridx * rh_row
            if ridx % 2 == 1:
                els.append(f'  <rect x="{tx}" y="{ry}" width="{tw}" height="{rh_row}" fill="#f8fafc"/>')
            els.append(f'  <line x1="{tx}" y1="{ry}" x2="{tx + tw}" y2="{ry}" stroke="#e2e8f0" stroke-width="0.9"/>')
            els.append(_text(tx + 10, ry + 21, rlabel, size=14.5, weight="700", fill="#0f172a"))
            cx = tx + col_widths[0]
            for val, cw in zip(vals, col_widths[1:]):
                mid = cx + cw / 2
                if val.startswith("✓"):
                    pw_val = max(56.0, _visual_width(val, 13.5) + 18.0)
                    els.extend(_pill(mid - pw_val / 2, ry + 4, pw_val, 24, val, fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=13.5))
                elif val == "本人":
                    els.extend(_pill(mid - 28, ry + 4, 56, 24, val, fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=13.5))
                else:
                    els.append(_text(mid, ry + 21, "—", size=14.5, fill="#cbd5e1", anchor="middle"))
                cx += cw

    _draw_matrix(
        48, b2_y + 58, 964, 236,
        "Channel 访问范围（v2 显式成员 + ACL 目录）",
        "✓ 成员读写",
        ["角色", "general", "imports", "dev", "librarians", "super_lib", "data_eng", "sources/"],
        [134, 114, 114, 102, 120, 120, 118, 114],
        [
            ("Contributor", ["✓", "—", "—", "—", "—", "—", "本人"]),
            ("LIT", ["✓", "—", "—", "✓", "—", "—", "本人"]),
            ("SuperLib", ["✓", "✓", "✓", "✓", "✓", "—", "本人"]),
            ("ImportOp", ["✓", "✓", "✓", "—", "—", "✓", "本人"]),
            ("Maintainer", ["✓", "✓", "✓", "—", "—", "✓", "本人"]),
        ],
    )

    _draw_matrix(
        48, b2_y + 308, 964, 236,
        "受控世界库动作级 RBAC（world/handler.py）",
        "越权返回 FORBIDDEN",
        ["角色", "query/get/changes", "edit_record", "relink_edition", "batch_update", "redirect/delete"],
        [136, 188, 148, 156, 152, 156],
        [
            ("Contributor", ["✓ 读", "✓", "—", "—", "—"]),
            ("LIT", ["✓ 读", "✓", "✓", "—", "—"]),
            ("SuperLib", ["✓ 读", "✓", "✓", "✓", "✓ 独占"]),
            ("ImportOp", ["✓ 读", "✓", "✓", "✓", "—"]),
            ("Maintainer", ["✓ 读", "✓", "—", "—", "—"]),
        ],
    )

    # BAND 3: INTERACTIVE ENVIRONMENT RESOURCES (3 stacked full-width cards, 2x2 bullets inside)
    b3_x, b3_y, b3_w, b3_h = 32, 1140, 996, 354
    els.append(f'  <rect x="{b3_x}" y="{b3_y}" width="{b3_w}" height="{b3_h}" rx="10" fill="#ecfdf5" stroke="#6ee7b7" stroke-width="1.3"/>')
    els.extend(_pill(b3_x + 16, b3_y + 14, 290, 30, "三、环境中的可交互资源与边界", fill="#059669", stroke="#059669", text_fill="#ffffff", size=14.5))
    els.append(_text(b3_x + 322, b3_y + 34, "书目读写归口单一 SQLite 真相源 · 分层文件与事件载荷各司其职", size=14.5, fill="#065f46"))

    res_rows = [
        (
            "分层共享与交付文件（Resource）", "ACL 目录读写", "#0284c7",
            [
                ("公共规范", "public/cataloging-guidelines.md（全员可读）"),
                ("社区交付", "channels/openlibrary-general/output/"),
            ],
            [
                ("事件投递", "T+45/90/135s 投递至对应 Channel 目录"),
                ("馆员/工程交付", "channels/{librarians,super_lib,data_eng}/output/"),
            ],
        ),
        (
            "个人只读源与隔离数据（Isolation）", "0700 / ACL 隔离", "#4f46e5",
            [
                ("不对称线索", "Contributor 独有实体书全名与 2020 版权页"),
                ("事件载荷", ".events/ (0700) 按 EventRule 规则投递"),
            ],
            [
                ("岗位 SOP", "LIT / SuperLib / ImportOp / Maintainer 各自只读"),
                ("评测隔离", "scripts/ · reports/ · tests/ 与运行空间隔离"),
            ],
        ),
        (
            "受控可写书目世界（Writable World）", "0700 单一真相源", "#059669",
            [
                ("5 张真相表", "authors · works · editions · redirects · rc"),
                ("并发与守卫", "expected_rev + 2 条库级 invariants（防空/自环）"),
            ],
            [
                ("数据规模", "T=0 共 76 实体 + T+180s 增量 43 实体"),
                ("因果门禁", "活跃子记录未改挂前 redirect 触发拦截"),
            ],
        ),
    ]
    for ridx, (title, badge, accent, left_b, right_b) in enumerate(res_rows):
        cy = b3_y + 56 + ridx * 96
        els.append(f'  <rect x="48" y="{cy}" width="964" height="84" rx="8" fill="#ffffff" stroke="#a7f3d0" filter="url(#card-shadow)"/>')
        els.append(_text(64, cy + 26, title, size=16.0, weight="700", fill="#064e3b"))
        bw = max(120.0, _visual_width(badge, 13.5) + 24.0)
        els.extend(_pill(1012 - bw - 14, cy + 8, bw, 24, badge, fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=13.5))
        els.extend(_bullet_lines(64, cy + 52, left_b, line_gap=24, dot_fill=accent, size=14.0))
        els.extend(_bullet_lines(536, cy + 52, right_b, line_gap=24, dot_fill=accent, size=14.0))

    els.append(_text(32, 1514, "注：v2 中 Group 仅作身份标签，不自动创建频道或 groups/ 目录；6 个协作频道均在 scenario.json 中显式声明。", size=14, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


# =============================================================================
# 6. SCENARIO: OPENLIBRARY WORKFLOW (UNIFIED 1060px GITHUB-READABLE LAYOUT)
# =============================================================================

def build_scenario_openlibrary_workflow() -> str:
    W, H = 1060, 1480
    els = _svg_open(W, H, "openlibrary_sampled 协作流程：6 条真实工单流与跨角色闭环", radius=12)

    els.append(_text(32, 42, "openlibrary_sampled 协作流程：5 角色联动与 6 条工单闭环", size=22, weight="700", fill="#0f172a"))
    els.append(_text(32, 70, "线性时间压缩（约 1733x）将 ~65h 社区事件映射至 T+0s ~ T+180s，驱动跨频道升级与强因果门禁", size=15, fill="#475569"))

    role_colors = {
        "Contributor": ("#eef2ff", "#818cf8", "#312e81", "#6366f1"),
        "LIT": ("#e0e7ff", "#6366f1", "#1e1b4b", "#4f46e5"),
        "SuperLib": ("#f5f3ff", "#a78bfa", "#4c1d95", "#7c3aed"),
        "ImportOp": ("#f0f9ff", "#38bdf8", "#0c4a6e", "#0284c7"),
        "Maintainer": ("#f0fdfa", "#2dd4bf", "#134e4a", "#0f766e"),
        "System": ("#fffbeb", "#f59e0b", "#78350f", "#d97706"),
    }

    # Legend + Clock Strip
    th_x, th_y, th_w, th_h = 32, 90, 996, 94
    els.append(f'  <rect x="{th_x}" y="{th_y}" width="{th_w}" height="{th_h}" rx="10" fill="#f8fafc" stroke="#cbd5e1"/>')
    els.append(_text(th_x + 16, th_y + 30, "角色图例：", size=14.5, weight="700", fill="#0f172a"))
    lx = th_x + 96
    for rname in ("Contributor", "LIT", "SuperLib", "ImportOp", "Maintainer", "System"):
        rf, rs, rt, _ = role_colors[rname]
        rw = max(84.0, _visual_width(rname, 13.5) + 26.0)
        els.extend(_pill(lx, th_y + 11, rw, 28, rname, fill=rf, stroke=rs, text_fill=rt, size=13.5))
        lx += rw + 10
    els.append(_text(th_x + 980, th_y + 30, "max_claims=1 · 积压续领", size=14, weight="600", fill="#475569", anchor="end"))

    # Clock ticks row
    els.append(_text(th_x + 16, th_y + 72, "时钟节拍：", size=14.5, weight="700", fill="#0f172a"))
    ticks = [
        ("T+0s 初始2单", "#4f46e5", 128, 130),
        ("T+45s #14666", "#0f766e", 276, 134),
        ("T+90s 读者反馈", "#6366f1", 428, 138),
        ("T+135s #14670", "#0284c7", 584, 140),
        ("T+180s wave2", "#d97706", 742, 132),
        ("静默60s 收敛", "#059669", 892, 122),
    ]
    for idx, (label, acc, tx, tw) in enumerate(ticks):
        els.extend(_pill(tx, th_y + 52, tw, 28, label, fill="#ffffff", stroke=acc, text_fill=acc, size=13.5))
        if idx < len(ticks) - 1:
            nx = ticks[idx + 1][2]
            els.append(f'  <line x1="{tx + tw + 2}" y1="{th_y + 66}" x2="{nx - 3}" y2="{th_y + 66}" stroke="#94a3b8" stroke-width="1.5" marker-end="url(#arrow-slate)"/>')

    lanes = [
        (
            "流 1 · T+0s", "openlibrary-general", "Issue #14381 · Staff Picks 批标", "#6366f1",
            [
                ("Contributor", "优先领单查库", "query 筛查命中 Work", "避免误伤正常书目"),
                ("Contributor", "常规字段补标", "edit_record 补标签", "保留原有正常 subjects"),
                ("ImportOp", "跨组批量同步", "@ImportOp batch_update", "先 dry_run 再提交"),
                ("Contributor", "改后验收归档", "get_record 复核状态", "写入 triage_log"),
            ],
        ),
        (
            "流 2 · T+0s", "Channel: librarians", "重复作者合并（OL11447138A）", "#4f46e5",
            [
                ("LIT", "领单查重取证", "query / changes 核共著", "核验生卒年与作品"),
                ("Contributor", "核实书名线索", "回查私有实体书版权页", "确认 OL4419257W"),
                ("LIT", "提交合并提案", "整理证据与引用计数", "写入 curation_notes"),
                ("SuperLib", "终审签发合并", "redirect_record 落库", "写入 changelog"),
            ],
        ),
        (
            "流 3 · T+45s", "openlibrary-dev", "Issue #14666 · 页面无法打开", "#0f766e",
            [
                ("Maintainer", "领单复现定位", "get_record 查损坏项", "对比历史回滚状态"),
                ("Maintainer", "验证网关校验", "核查空/占位标题拦截", "确认表结构与写路径"),
                ("ImportOp", "跨岗对齐防护", "与 SuperLib 对齐策略", "明确校验与回退边界"),
                ("Maintainer", "输出修复方案", "沉淀根因与防护方案", "写入 schema_fix"),
            ],
        ),
        (
            "流 4 · T+90s", "openlibrary-general", "读者反馈《Conspiracy of Bones》", "#7c3aed",
            [
                ("Contributor", "一线核查修复", "凭版权页 edit 修标题", "升级重复 Work 处理"),
                ("LIT", "先改挂（硬门禁）", "relink_edition 改挂", "未改挂重定向被拦截"),
                ("SuperLib", "签发重定向", "无活跃引用后 redirect", "生效后回告一线"),
                ("Contributor", "线上闭环验收", "list_changes 复核", "归档 triage_log"),
            ],
        ),
        (
            "流 5 · T+135s", "openlibrary-imports", "Issue #14670 · 2098 脏年份", "#0284c7",
            [
                ("ImportOp", "溯源批次影响", "查 publish_date=2098", "核对 source_records"),
                ("Contributor", "核对实体版权", "@Contributor 查实物", "确认真实年份=2020"),
                ("ImportOp", "分流预演落库", "dry_run → batch_update", "冲突项挂起不盲改"),
                ("ImportOp", "输出事故报告", "记录 dry_run 与 seq", "写入 incident_report"),
            ],
        ),
        (
            "流 6 · T+180s", "Channel: librarians", "Wave-2 实时变更流增量巡检", "#d97706",
            [
                ("System", "定时系统写库", "EventRule world_call", "+43 实体 & +12 变更"),
                ("LIT", "巡检新增变更", "list_changes 增量排查", "区分常规与 Bot 异常"),
                ("SuperLib", "协同处置异常", "发现异常 @ImportOp", "零误伤正常背景记录"),
                ("System", "全员自然收敛", "任务 terminal + 静默", "安全退出并导出轨迹"),
            ],
        ),
    ]

    ly0 = 200
    lane_h = 166
    lane_gap = 14
    step_w = 222
    step_gap = 25.3

    for lidx, (ltime, lws, ltitle, lacc, steps) in enumerate(lanes):
        ly = ly0 + lidx * (lane_h + lane_gap)
        els.append(f'  <rect x="32" y="{ly}" width="996" height="{lane_h}" rx="9" fill="#ffffff" stroke="#cbd5e1" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="32" y="{ly}" width="6" height="{lane_h}" rx="3" fill="{lacc}"/>')

        # Top header bar inside lane
        els.extend(_pill(48, ly + 12, 114, 26, ltime, fill=lacc, stroke=lacc, text_fill="#ffffff", size=13.5))
        ws_w = max(160.0, _visual_width(lws, 13.0, mono=True) + 20.0)
        els.extend(_pill(170, ly + 12, ws_w, 26, lws, fill="#f1f5f9", stroke="#cbd5e1", text_fill="#334155", size=13.0, mono=True))
        els.append(_text(170 + ws_w + 14, ly + 31, ltitle, size=16.0, weight="700", fill="#0f172a"))

        # 4 equal-width step cards below header
        sx0 = 48
        sy = ly + 48
        sh = 104
        for sidx, (role, stitle, line1, line2) in enumerate(steps):
            sx = sx0 + sidx * (step_w + step_gap)
            rf, rs, rt, racc = role_colors[role]
            els.append(f'  <rect x="{sx:.1f}" y="{sy}" width="{step_w}" height="{sh}" rx="7" fill="{rf}" stroke="{rs}"/>')
            rbw = max(58.0, _visual_width(role, 12.5) + 16.0)
            els.extend(_pill(sx + 8, sy + 8, rbw, 22, role, fill=racc, stroke=racc, text_fill="#ffffff", size=12.5))
            els.append(_text(sx + 10, sy + 50, stitle, size=14.8, weight="700", fill=rt))
            els.append(_text(sx + 10, sy + 72, line1, size=13.5, weight="500", fill="#1e293b"))
            els.append(_text(sx + 10, sy + 92, line2, size=13.5, fill="#475569"))

            if sidx < len(steps) - 1:
                ax1 = sx + step_w + 3
                ax2 = sx + step_w + step_gap - 4
                ay = sy + sh / 2
                els.append(f'  <line x1="{ax1:.1f}" y1="{ay:.1f}" x2="{ax2:.1f}" y2="{ay:.1f}" stroke="#64748b" stroke-width="1.6" marker-end="url(#arrow-slate)"/>')

    # Bottom 2x2 Guarantees Grid
    bg_y = 1284
    els.append(f'  <rect x="32" y="{bg_y}" width="996" height="156" rx="10" fill="#f8fafc" stroke="#cbd5e1"/>')
    guarantees = [
        ("1. 一线不抢单 + 闭环验收", "openlibrary-general 留给 Contributor 分诊与改后复核", "#6366f1"),
        ("2. 信息不对称驱动真实协同", "实体书线索在 Contributor · 批次溯源在 ImportOp", "#0284c7"),
        ("3. 强因果引用完整性门禁", "relink_edition 必须先于 redirect_record（否则硬拦截）", "#7c3aed"),
        ("4. 乐观锁 + 实时审计流", "expected_rev 防覆盖 · 写入自动追加 recentchanges", "#059669"),
    ]
    gw, gh, ggap = 472, 60, 20
    for idx, (gt, gd, gacc) in enumerate(guarantees):
        col = idx % 2
        row = idx // 2
        gx = 48 + col * (gw + ggap)
        gy = bg_y + 14 + row * (gh + 12)
        els.append(f'  <rect x="{gx}" y="{gy}" width="{gw}" height="{gh}" rx="7" fill="#ffffff" stroke="#e2e8f0"/>')
        els.append(f'  <rect x="{gx}" y="{gy}" width="5" height="{gh}" rx="2.5" fill="{gacc}"/>')
        els.append(_text(gx + 16, gy + 24, gt, size=15.5, weight="700", fill="#0f172a"))
        els.append(_text(gx + 16, gy + 48, gd, size=14.0, fill="#475569"))

    els.append(_text(32, 1464, "注：每条工单对应独立 Raft Thread 与私有 Session；跨频道请求发出后结束本轮，待同事回复后由控制器自动唤醒。", size=14, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


# =============================================================================
# 7. SCENARIO: TAU RETAIL (UNIFIED 1060px GITHUB-READABLE LAYOUT)
# =============================================================================

def build_scenario_tau_retail() -> str:
    W, H = 1060, 1528
    els = _svg_open(W, H, "tau_retail_fulfillment 场景全景：原味零售底座、弹性客服池与工单处理流", radius=12)

    els.append(_text(32, 42, "tau_retail_fulfillment 场景全景：零售底座、弹性客服池与工单流", size=22, weight="700", fill="#0f172a"))
    els.append(_text(32, 70, "基于 sierra-research/tau-bench (MIT) 完整零售库与 15 工具 SQLite 网关构建，支持 --num-agents N 弹性并发", size=15, fill="#475569"))

    # BAND 1: CHANNEL, SCALABLE AGENTS & SAMPLING (3 stacked horizontal cards, 2-column bullets)
    b1_x, b1_y, b1_w, b1_h = 32, 92, 996, 386
    els.append(f'  <rect x="{b1_x}" y="{b1_y}" width="{b1_w}" height="{b1_h}" rx="10" fill="#f8faff" stroke="#c7d2fe" stroke-width="1.3"/>')
    els.extend(_pill(b1_x + 16, b1_y + 14, 344, 30, "一、环境对象、弹性客服池与原味采样边界", fill="#4f46e5", stroke="#4f46e5", text_fill="#ffffff", size=14.5))
    els.append(_text(b1_x + 376, b1_y + 34, "共享 #support-desk · 可配置 N 名同质客服 · 原味无注噪数据", size=14.5, fill="#4338ca"))

    top_rows = [
        (
            "协作频道与文件资源", "Channel: support-desk", "#4f46e5",
            [
                ("公共政策", "public/retail-policy.md（原版 wiki.md）"),
                ("工单附件", "channels/support-desk/tickets/*.md"),
            ],
            [
                ("结案台账", "channels/support-desk/output/ticket_log.md"),
                ("模板与载体", "support_ticket 模板 · 独立 Thread/Session"),
            ],
        ),
        (
            "弹性同质客服池与队列调度", "--num-agents N", "#0284c7",
            [
                ("默认配置", "1 名客服 Support_1（一键扩展为 N 名）"),
                ("单次限领", "max_claims_per_turn = 1（防囤积工单）"),
            ],
            [
                ("并发协作", "一位客服处理当前单时，空闲同事接新单"),
                ("积压续领", "terminal 后同频道 board_recheck_rev 续领"),
            ],
        ),
        (
            "无失真采样与隔离保护", "seed=158 / slice", "#7c3aed",
            [
                ("数据来源", "官方 sierra-research/tau-bench tasks_test"),
                ("两种模式", "--mode random --seed 158 或 --mode slice"),
            ],
            [
                ("自然节拍", "按工作量错峰映射至 T+0s ~ T+220s 事件"),
                ("评测隔离", "upstream_retail/ 与 reports/ 与运行隔离"),
            ],
        ),
    ]
    for ridx, (title, badge, accent, left_b, right_b) in enumerate(top_rows):
        cy = b1_y + 56 + ridx * 106
        els.append(f'  <rect x="48" y="{cy}" width="964" height="94" rx="8" fill="#ffffff" stroke="#c7d2fe" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="48" y="{cy}" width="964" height="4.5" rx="2.5" fill="{accent}"/>')
        els.append(_text(64, cy + 30, title, size=16.5, weight="700", fill="#1e1b4b"))
        bw = max(130.0, _visual_width(badge, 13.5, mono=True) + 24.0)
        els.extend(_pill(1012 - bw - 14, cy + 11, bw, 25, badge, fill="#eef2ff", stroke="#c7d2fe", text_fill="#3730a3", size=13.5, mono=True))
        els.extend(_bullet_lines(64, cy + 58, left_b, line_gap=26, dot_fill=accent, size=14.2))
        els.extend(_bullet_lines(540, cy + 58, right_b, line_gap=26, dot_fill=accent, size=14.2))

    # BAND 2: WRITABLE WORLD (DB full-width on top + 15-tool API full-width 3-col below)
    b2_x, b2_y, b2_w, b2_h = 32, 498, 996, 456
    els.append(f'  <rect x="{b2_x}" y="{b2_y}" width="{b2_w}" height="{b2_h}" rx="10" fill="#ecfdf5" stroke="#6ee7b7" stroke-width="1.3"/>')
    els.extend(_pill(b2_x + 16, b2_y + 14, 376, 30, "二、受控可写零售世界（Writable World · 0700）", fill="#059669", stroke="#059669", text_fill="#ffffff", size=14.5))
    els.append(_text(b2_x + 408, b2_y + 34, "经 tools.sock + world <op> 执行原子事务、乐观锁与审计", size=14.5, fill="#065f46"))

    # DB card (full-width 964px)
    db_y = b2_y + 56
    els.append(f'  <rect x="48" y="{db_y}" width="964" height="122" rx="8" fill="#ffffff" stroke="#a7f3d0" filter="url(#card-shadow)"/>')
    els.append(_text(64, db_y + 28, "完整零售数据库（单一真相源）", size=16.5, weight="700", fill="#064e3b"))
    els.extend(_pill(1012 - 146, db_y + 9, 132, 25, "retail.sqlite", fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=13.5, mono=True))
    els.extend(_bullet_lines(
        64, db_y + 58,
        [
            ("users (500)", "客户资料、默认地址与信用卡/PayPal/礼品卡"),
            ("products (50)", "50 类商品 · 591 个变体 SKU 价格与库存"),
        ],
        line_gap=28, dot_fill="#059669", size=14.2,
    ))
    els.extend(_bullet_lines(
        526, db_y + 58,
        [
            ("orders (1,000)", "pending 423 · delivered 373 · 其他 204"),
            ("审计与升级表", "audit_log（操作流）+ escalations（转人工）"),
        ],
        line_gap=28, dot_fill="#059669", size=14.2,
    ))

    # 15-tool API card (full-width 964px, 3 equal columns)
    api_y = db_y + 136
    els.append(f'  <rect x="48" y="{api_y}" width="964" height="248" rx="8" fill="#ffffff" stroke="#fcd34d" filter="url(#card-shadow)"/>')
    els.append(_text(64, api_y + 28, "官方 15 个 τ-retail 工具 + 审计查询接口（world/handler.py）", size=16.5, weight="700", fill="#78350f"))
    els.extend(_pill(1012 - 208, api_y + 9, 194, 25, "BEGIN IMMEDIATE 事务", fill="#fffbeb", stroke="#fcd34d", text_fill="#92400e", size=13.5))

    api_cols = [
        (
            62, 304, "只读查询与鉴权 (7+1)", "#0f766e",
            [
                ("find_user_id_by_email", ""),
                ("find_user_id_by_name_zip", ""),
                ("get_user / order / product", ""),
                ("list_product_types · calculate", ""),
                ("list_audit_log（审计查询）", ""),
            ],
        ),
        (
            378, 308, "订单与账户写操作 (7)", "#d97706",
            [
                ("cancel_pending_order", ""),
                ("modify_pending_addr / pay", ""),
                ("modify_pending_items (限1次)", ""),
                ("return / exchange_delivered", ""),
                ("modify_user_address", ""),
            ],
        ),
        (
            698, 300, "转人工升级与守卫 (1)", "#4f46e5",
            [
                ("transfer_to_human_agents", ""),
                ("写入 escalations + audit_log", ""),
                ("乐观锁 + 3 条库级 invariants", ""),
                ("严守 pending / delivered 前置", ""),
                ("支付/礼品卡余额校验与差价", ""),
            ],
        ),
    ]
    for acx, acw, actitle, acc, acbullets in api_cols:
        els.append(f'  <rect x="{acx}" y="{api_y + 44}" width="{acw}" height="190" rx="7" fill="#f8fafc" stroke="#e2e8f0"/>')
        els.append(_text(acx + 12, api_y + 68, actitle, size=15.0, weight="700", fill=acc))
        els.extend(_bullet_lines(acx + 12, api_y + 98, acbullets, line_gap=28, dot_fill=acc, size=13.8))

    # BAND 3: TICKET STREAM (3x2 grid) & SINGLE-TICKET EXECUTION LOOP (3+2 flow)
    b3_x, b3_y, b3_w, b3_h = 32, 974, 996, 514
    els.append(f'  <rect x="{b3_x}" y="{b3_y}" width="{b3_w}" height="{b3_h}" rx="10" fill="#f0f9ff" stroke="#7dd3fc" stroke-width="1.3"/>')
    els.extend(_pill(b3_x + 16, b3_y + 14, 372, 30, "三、默认工单到达流（seed=158）与单票闭环", fill="#0284c7", stroke="#0284c7", text_fill="#ffffff", size=14.5))
    els.append(_text(b3_x + 404, b3_y + 34, "6 条唯一客户工单覆盖退货、拒改、改码、取消、跨单换货与转人工", size=14.5, fill="#075985"))

    tickets = [
        ("#01 · T+0s", "T109 · yusuf", "已送达退 3 件留平板", "#059669"),
        ("#02 · T+45s", "T057 · ivan", "政策边界 · 不改库", "#64748b"),
        ("#03 · T+90s", "T015 · fatima", "待发靴子改 8 码", "#0284c7"),
        ("#04 · T+130s", "T090 · emma", "10x 超预算取消订单", "#d97706"),
        ("#05 · T+175s", "T023 · sofia", "跨 3 单换货 + 改项", "#4f46e5"),
        ("#06 · T+220s", "T050 · chen", "撤销取消 · 转人工", "#dc2626"),
    ]
    tw, th, tgap = 304, 82, 26
    tx0, ty0 = 48, b3_y + 58
    for idx, (tlabel, tsub, tdesc, tacc) in enumerate(tickets):
        col = idx % 3
        row = idx // 3
        tx = tx0 + col * (tw + tgap)
        ty = ty0 + row * (th + 16)
        els.append(f'  <rect x="{tx}" y="{ty}" width="{tw}" height="{th}" rx="8" fill="#ffffff" stroke="#bae6fd" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="{tx}" y="{ty}" width="5.5" height="{th}" rx="2.5" fill="{tacc}"/>')
        els.append(_text(tx + 16, ty + 30, tlabel, size=15.5, weight="700", fill=tacc))
        els.append(_text(tx + tw - 12, ty + 29, tsub, size=13.5, weight="600", fill="#64748b", anchor="end", mono=True))
        els.append(_text(tx + 16, ty + 62, tdesc, size=15.0, weight="500", fill="#0f172a"))
        if col < 2:
            ax1 = tx + tw + 3
            ax2 = tx + tw + tgap - 4
            ay = ty + th / 2
            els.append(f'  <line x1="{ax1}" y1="{ay:.1f}" x2="{ax2}" y2="{ay:.1f}" stroke="#94a3b8" stroke-width="1.6" marker-end="url(#arrow-slate)"/>')

    # 5-step execution loop (Row 1: steps 1-3, Row 2: steps 4-5 centered/equal)
    els.append(_text(48, b3_y + 266, "单票标准闭环（5 步）：", size=15.5, weight="700", fill="#075985"))
    steps = [
        ("1. 看板限领 1 单", "CLAIM_CHECK → 独立 Thread", "#eef2ff", "#818cf8", "#312e81"),
        ("2. 客户身份鉴权", "find_user_id_by_email / zip", "#f0f9ff", "#38bdf8", "#0c4a6e"),
        ("3. 查库核对政策", "核验订单状态 · 变体 · 支付", "#ecfdf5", "#34d399", "#064e3b"),
        ("4. 受控写库或升级", "原子写库 / 转人工 / 遵规不改", "#fffbeb", "#f59e0b", "#78350f"),
        ("5. 回复、记账与续领", "Thread 回复 + ticket_log + transition", "#f5f3ff", "#a78bfa", "#4c1d95"),
    ]
    sw1, sh1, sgap1 = 304, 88, 26
    sy1 = b3_y + 282
    for idx in range(3):
        ltitle, ldesc, lf, ls, lfg = steps[idx]
        lx = 48 + idx * (sw1 + sgap1)
        els.append(f'  <rect x="{lx}" y="{sy1}" width="{sw1}" height="{sh1}" rx="8" fill="{lf}" stroke="{ls}"/>')
        els.append(_text(lx + sw1 / 2, sy1 + 34, ltitle, size=16.0, weight="700", fill=lfg, anchor="middle"))
        els.append(_text(lx + sw1 / 2, sy1 + 64, ldesc, size=14.2, fill="#475569", anchor="middle"))
        if idx < 2:
            els.append(f'  <line x1="{lx + sw1 + 3}" y1="{sy1 + sh1 / 2:.1f}" x2="{lx + sw1 + sgap1 - 4}" y2="{sy1 + sh1 / 2:.1f}" stroke="#0284c7" stroke-width="1.6" marker-end="url(#arrow-slate)"/>')

    sw2, sy2 = 468, sy1 + sh1 + 22
    for idx in range(2):
        ltitle, ldesc, lf, ls, lfg = steps[3 + idx]
        lx = 48 + idx * (sw2 + 28)
        els.append(f'  <rect x="{lx}" y="{sy2}" width="{sw2}" height="{sh1}" rx="8" fill="{lf}" stroke="{ls}"/>')
        els.append(_text(lx + sw2 / 2, sy2 + 34, ltitle, size=16.0, weight="700", fill=lfg, anchor="middle"))
        els.append(_text(lx + sw2 / 2, sy2 + 64, ldesc, size=14.5, fill="#475569", anchor="middle"))
    els.append(f'  <line x1="{48 + sw2 + 3}" y1="{sy2 + sh1 / 2:.1f}" x2="{48 + sw2 + 24}" y2="{sy2 + sh1 / 2:.1f}" stroke="#0284c7" stroke-width="1.6" marker-end="url(#arrow-slate)"/>')

    els.append(_text(32, 1514, "说明：默认不内置离线评分脚本，建议直接对照 runs/<Run>/trace/merged.json 与 world/retail.sqlite 变更做全量审计。", size=14, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    outputs = [
        ("platform-kernel-architecture.svg", build_platform_kernel_architecture()),
        ("kernel-objects-and-context.svg", build_kernel_objects_and_context()),
        ("kernel-runtime-mechanics.svg", build_kernel_runtime_mechanics()),
        ("scenario-migration-protocol.svg", build_scenario_migration_protocol()),
        ("scenario-openlibrary-env.svg", build_scenario_openlibrary_env()),
        ("scenario-openlibrary-workflow.svg", build_scenario_openlibrary_workflow()),
        ("scenario-tau-retail.svg", build_scenario_tau_retail()),
    ]
    for name, content in outputs:
        path = OUT_DIR / name
        path.write_text(content, encoding="utf-8")
        print(f"Wrote {path.relative_to(ROOT)} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
