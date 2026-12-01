#!/usr/bin/env python3
"""Generate clean, self-contained SVG architecture diagrams for Context-server.

Zero third-party dependencies. Re-run anytime to regenerate:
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


def _visual_width(text: str, size: float) -> float:
    """Conservative visual width estimator for mixed CJK + ASCII text."""
    scale = size / 12.0
    total = 0.0
    for ch in text:
        if ord(ch) > 127:
            total += 12.2 * scale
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
        '    <marker id="arrow-slate" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#475569"/>',
        "    </marker>",
        '    <marker id="arrow-blue" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#2563eb"/>',
        "    </marker>",
        '    <marker id="arrow-amber" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#b45309"/>',
        "    </marker>",
        '    <marker id="arrow-teal" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#0f766e"/>',
        "    </marker>",
        '    <marker id="arrow-purple" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#6d28d9"/>',
        "    </marker>",
        '    <marker id="arrow-indigo" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">',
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
    size: float = 12,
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
    size: float = 10.5,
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
    line_gap: float = 24,
    dot_fill: str = "#4f46e5",
    lead_fill: str = "#0f172a",
    body_fill: str = "#475569",
    size: float = 11.5,
) -> list[str]:
    out: list[str] = []
    for idx, (lead, body) in enumerate(items):
        cy = y + idx * line_gap
        out.append(f'  <circle cx="{x + 4:.1f}" cy="{cy - 4:.1f}" r="2.5" fill="{dot_fill}"/>')
        if body:
            out.append(
                f'  <text x="{x + 14:.1f}" y="{cy:.1f}" font-family="{FONT_SANS}" font-size="{size}" fill="{body_fill}">'
                f'<tspan font-weight="600" fill="{lead_fill}">{escape(lead)}</tspan>'
                f' {escape(body)}</text>'
            )
        else:
            out.append(_text(x + 14, cy, lead, size=size, weight="500", fill=lead_fill))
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
    title_size: float = 12,
    line_size: float = 10.2,
    line_gap: float = 16,
) -> None:
    dash_attr = ' stroke-dasharray="4,3"' if dashed else ""
    els.append(
        f'  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="5" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1.2"{dash_attr}/>'
    )
    if accent:
        els.append(f'  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="3" rx="1.5" fill="{accent}"/>')
    tx = x + w / 2 if center else x + 12
    anchor = "middle" if center else "start"
    ty = y + (22 if accent else 19)
    if not lines and center:
        ty = y + h / 2 + title_size * 0.35
    els.append(_text(tx, ty, title, size=title_size, weight="700", fill=title_fill, anchor=anchor))
    for idx, (txt, is_mono) in enumerate(lines or []):
        ly = ty + 18 + idx * line_gap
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
    label_dy: float = -6,
) -> None:
    dash_attr = ' stroke-dasharray="4,3"' if dashed else ""
    start_attr = f' marker-start="url(#{marker})"' if both else ""
    els.append(
        f'  <line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
        f'stroke="{color}" stroke-width="1.4"{dash_attr}{start_attr} marker-end="url(#{marker})"/>'
    )
    if label:
        mx = (x1 + x2) / 2 + label_dx
        my = (y1 + y2) / 2 + label_dy
        lw = _visual_width(label, 9.8) + 10
        els.append(f'  <rect x="{mx - lw / 2:.1f}" y="{my - 11:.1f}" width="{lw:.1f}" height="15" rx="3" fill="#ffffff" fill-opacity="0.92"/>')
        els.append(_text(mx, my, label, size=9.8, weight="600", fill=color, anchor="middle"))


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
) -> None:
    dash_attr = ' stroke-dasharray="4,3"' if dashed else ""
    els.append(
        f'  <path d="{d}" fill="none" stroke="{color}" stroke-width="1.4"{dash_attr} marker-end="url(#{marker})"/>'
    )
    if label:
        lw = _visual_width(label, 9.8) + 10
        els.append(f'  <rect x="{lx - lw / 2:.1f}" y="{ly - 11:.1f}" width="{lw:.1f}" height="15" rx="3" fill="#ffffff" fill-opacity="0.92"/>')
        els.append(_text(lx, ly, label, size=9.8, weight="600", fill=color, anchor="middle"))


# =============================================================================
# 1. PLATFORM KERNEL ARCHITECTURE (OSDI / ATC STYLE)
# =============================================================================

def build_platform_kernel_architecture() -> str:
    W, H = 1060, 560
    els = _svg_open(W, H, "Context-server (maslab) 平台内核架构")
    els.append(_text(32, 34, "Context-server (maslab) 平台内核架构", size=15.5, weight="700", fill="#0f172a"))

    # Tier 1 (y=54, h=62): 3 equal-width entry cards (316px each, 24px gap = 996px)
    _node_box(
        els, 32, 54, 316, 62, "scenario.json (v2.0)",
        [("Groups · Channels · Tasks · Events · World", True)],
        stroke="#94a3b8", fill="#ffffff", center=True, title_size=11.4, line_size=9.4,
    )
    _node_box(
        els, 372, 54, 316, 62, "RuntimeConfig",
        [("context_max_bytes · 退避 · 并发预算", False)],
        stroke="#94a3b8", fill="#ffffff", center=True, title_size=11.4, line_size=9.6,
    )
    _node_box(
        els, 712, 54, 316, 62, "maslab CLI",
        [("validate · run · chat · batch · report · view", True)],
        stroke="#94a3b8", fill="#ffffff", center=True, title_size=11.4, line_size=9.4,
    )

    # Tier 2 (y=142, h=86): maslab/protocol/ (5 equal-width cards = 964px)
    els.append('  <rect x="32" y="142" width="996" height="86" rx="6" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.1"/>')
    els.append(_text(46, 162, "maslab/protocol/ · 纯内存契约层（Zero-I/O）", size=11, weight="700", fill="#334155"))
    proto_items = [
        ("models", "核心数据结构"),
        ("policy", "上下文切片"),
        ("task_machine", "3-Phase 状态机"),
        ("task_templates", "参数模板展开"),
        ("tool_protocol", "工具消息契约"),
    ]
    pw, pgap = 180, 16
    for idx, (pname, pdesc) in enumerate(proto_items):
        px = 48 + idx * (pw + pgap)
        _node_box(
            els, px, 174, pw, 42, pname, [(pdesc, False)],
            stroke="#3b82f6", fill="#ffffff", center=True, title_size=10.8, line_size=9.4,
        )

    # Tier 3 (y=256, h=102): maslab/app/ (4 equal-width cards = 964px)
    els.append('  <rect x="32" y="256" width="996" height="102" rx="6" fill="#fbf8f1" stroke="#d8c7a3" stroke-width="1.1"/>')
    els.append(_text(46, 276, "maslab/app/ · 控制平面", size=11, weight="700", fill="#334155"))
    app_cards = [
        ("RunController", [("主循环 · 调度优先级", False), ("多维游标 · 自然收敛", False)]),
        ("TaskEngine", [("3-Phase × 自定义状态", False), ("max_claims_per_turn", True)]),
        ("EventEngine", [("at / task / world 触发", False), (".events/ 动作执行", False)]),
        ("WorldGateway", [("SQLite · Mounts · Handler", True), ("动作级 RBAC · 乐观锁", False)]),
    ]
    aw, agap = 228, 17.3
    for idx, (atitle, alines) in enumerate(app_cards):
        ax = 48 + idx * (aw + agap)
        _node_box(
            els, ax, 288, aw, 58, atitle, alines,
            stroke="#b45309", fill="#ffffff", center=True, title_size=11.2, line_size=9.4, line_gap=15,
        )

    # Tier 4 (y=386, h=96): maslab/runtime/ & Backing Stores (4 equal-width cards = 964px)
    els.append('  <rect x="32" y="386" width="996" height="96" rx="6" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.1"/>')
    els.append(_text(46, 406, "maslab/runtime/ & Backing Stores · 运行时与存储", size=11, weight="700", fill="#334155"))
    rt_cards = [
        ("tools.sock", [("UID → actor 映射", False), ("协作与世界统一入口", False)]),
        ("Agents (dsh)", [("独立 OS 账号", False), ("按 Agent×Target 续接", False)]),
        ("Raft 协作服务", [("独占 Server · 看板同步", False), ("Channel · Thread", True)]),
        ("目录与世界存储", [("public / channels / sources", True), ("world/ · state.json", True)]),
    ]
    for idx, (rtitle, rlines) in enumerate(rt_cards):
        rx = 48 + idx * (aw + agap)
        _node_box(
            els, rx, 416, aw, 54, rtitle, rlines,
            stroke="#0f766e", fill="#ffffff", center=True, title_size=11.0, line_size=9.2, line_gap=14,
        )

    # Tier 5 (y=508, h=34): Full-width Observability Strip
    els.append('  <rect x="32" y="508" width="996" height="34" rx="5" fill="#faf8ff" stroke="#c4b5fd" stroke-width="1.1"/>')
    els.append(
        _text(
            530, 529,
            "Observability：Observer  →  events.jsonl  →  maslab report / trace (merged.json)  →  trace_viewer/",
            size=10.5, weight="600", fill="#4c1d95", anchor="middle",
        )
    )

    # Symmetric vertical arrows
    for x_top in (190, 530, 870):
        _arrow(els, x_top, 116, x_top, 140, color="#475569", marker="arrow-slate")
    _arrow(els, 310, 228, 310, 254, color="#2563eb", marker="arrow-blue", dashed=True, label="规则契约", label_dx=36, label_dy=4)
    _arrow(els, 750, 228, 750, 254, color="#2563eb", marker="arrow-blue", dashed=True, label="协议校验", label_dx=36, label_dy=4)
    _arrow(els, 310, 358, 310, 384, color="#0f766e", marker="arrow-teal", both=True, label="调度与路由", label_dx=42, label_dy=4)
    _arrow(els, 750, 358, 750, 384, color="#0f766e", marker="arrow-teal", both=True, label="读写与同步", label_dx=42, label_dy=4)
    _arrow(els, 310, 482, 310, 506, color="#6d28d9", marker="arrow-purple", dashed=True)
    _arrow(els, 750, 482, 750, 506, color="#6d28d9", marker="arrow-purple", dashed=True)

    els.append("</svg>")
    return "\n".join(els) + "\n"


# =============================================================================
# 2. KERNEL OBJECTS & CONTEXT ASSEMBLY
# =============================================================================

def build_kernel_objects_and_context() -> str:
    W, H = 1060, 526
    els = _svg_open(W, H, "Context-server 语义对象与上下文装配")
    els.append(_text(32, 34, "Context-server 语义对象与上下文装配", size=15.5, weight="700", fill="#0f172a"))

    # Tier 1 (y=54, h=142): 4 equal-width Semantic Object cards (228px each = 964px)
    els.append('  <rect x="32" y="54" width="996" height="142" rx="6" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.1"/>')
    els.append(_text(46, 74, "v2 正交语义对象", size=11, weight="700", fill="#334155"))
    obj_cards = [
        ("Group（身份标签）", "#3b82f6", [("仅声明角色集合", False), ("无默认频道或 groups/", False), ("用于频道成员与 RBAC", False)]),
        ("Channel（工作空间）", "#3b82f6", [("显式 groups + agents", False), ("wake_mode 独立配置:", False), ("all / mention_only / none", True)]),
        ("Resource（文件域）", "#0f766e", [("public/ · channels/<cid>/", True), ("sources/<aid>/ 个人只读", True), ("outputs 白名单交付", False)]),
        ("Task（任务子线程）", "#d97706", [("挂载于父 Channel", False), ("继承成员与文件权限", False), ("独立讨论流与看板同步", False)]),
    ]
    cw, cgap = 228, 17.3
    for idx, (otitle, ostroke, olines) in enumerate(obj_cards):
        ox = 48 + idx * (cw + cgap)
        _node_box(
            els, ox, 86, cw, 96, otitle, olines,
            stroke=ostroke, fill="#ffffff", title_size=11.4, line_size=9.5, line_gap=18,
        )

    # Tier 2 (y=222, h=36): Sleek full-width projection bus
    els.append('  <rect x="32" y="222" width="996" height="36" rx="5" fill="#f1f5f9" stroke="#64748b" stroke-width="1.2"/>')
    els.append(
        _text(
            530, 244,
            "权限即上下文边界   ·   控制器按 (Agent, Target) 独立维护游标与会话",
            size=10.8, weight="600", fill="#1e293b", anchor="middle",
        )
    )
    for idx in range(4):
        ax = 48 + idx * (cw + cgap) + cw / 2
        _arrow(els, ax, 196, ax, 220, color="#475569", marker="arrow-slate")

    # Tier 3 (y=286, h=164): 4 equal-width Context Assembly Pipeline stages
    els.append('  <rect x="32" y="286" width="996" height="164" rx="6" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.1"/>')
    els.append(_text(46, 306, "上下文装配与会话生命周期（按 Agent × Target）", size=11, weight="700", fill="#334155"))

    stages = [
        ("1. 多维游标", "#0f766e", [("seen · 调度已消费", False), ("tool_seen · 显式 read", False), ("board_seen · 看板版本", False), ("recheck_rev · 积压续领", False)]),
        ("2. 预算切片", "#0f766e", [("ContextPolicy", True), ("context_max_bytes = 100 KB", False), ("单条超限报错不跳读", False), ("仅注入可见资源路径", False)]),
        ("3. Session 生命周期", "#b45309", [("首轮创建 · 全量注入", False), ("续轮对话 · 增量未读", False), ("失效检测 · 清空重建", False), ("私有经历跨轮次持久化", False)]),
        ("4. 归因落盘", "#7c3aed", [("记录正文与片段 SHA-256", False), ("记录可见资源清单", False), ("写入 events.jsonl", False), ("支持事后因果回放", False)]),
    ]
    sw, sgap = 218, 30.6
    for idx, (stitle, sstroke, slines) in enumerate(stages):
        sx = 48 + idx * (sw + sgap)
        _node_box(
            els, sx, 318, sw, 118, stitle, slines,
            stroke=sstroke, fill="#ffffff", title_size=11.4, line_size=9.5, line_gap=18,
        )
        if idx < 3:
            _arrow(els, sx + sw + 2, 377, sx + sw + sgap - 2, 377, color="#475569", marker="arrow-slate")
    _arrow(els, 530, 258, 530, 284, color="#475569", marker="arrow-slate")

    # Tier 4 (y=474, h=34): Full-width bottom strip
    els.append('  <rect x="32" y="474" width="996" height="34" rx="5" fill="#faf8ff" stroke="#c4b5fd" stroke-width="1.1"/>')
    els.append(
        _text(
            530, 495,
            "trace_viewer/   ←   基于上下文 SHA-256 与资源清单构建消息关联边与文件操作时间轴",
            size=10.5, weight="500", fill="#4c1d95", anchor="middle",
        )
    )
    _arrow(els, 530, 450, 530, 472, color="#6d28d9", marker="arrow-purple", dashed=True)

    els.append("</svg>")
    return "\n".join(els) + "\n"



def build_scenario_migration_protocol() -> str:
    W, H = 1060, 526
    els = _svg_open(W, H, "Context-server 场景迁移与用户输入协议")
    els.append(_text(32, 34, "Context-server 场景迁移与用户输入协议（User Input Contract）", size=15.5, weight="700", fill="#0f172a"))

    lanes = [
        (
            54, "#f8fafc", "#cbd5e1", "一、场景构建者（Scenario Author）", "#3b82f6", "arrow-blue",
            [
                ("1. 场景包（目录 / ZIP）", [("scenario.json (v2.0)", True), ("public · channels · sources · world", True), ("声明顶层 outputs 交付白名单", False)]),
                ("2. 任务模板（task_templates）", [("{param_name} 单次替换", False), ("保留参数值中的字面花括号", False), ("静态 tasks 与 task_create 共享", False)]),
                ("3. 离线校验（maslab validate）", [("maslab validate <dir | zip>", True), ("校验配置引用、资格与输出路径", False), ("输出资源计数摘要，失败非零退出", False)]),
            ],
        ),
        (
            214, "#fbf8f1", "#d8c7a3", "二、实验操作者（Experiment Operator）", "#b45309", "arrow-amber",
            [
                ("4. 包外任务（--tasks-file）", [("默认追加 · 可选 mode: replace", False), ("任务原件存于操作者私有目录", False), ("恢复 Run 时校验配置指纹", False)]),
                ("5. 凭据与外部依赖", [("key <Agent> / --key-from", True), ("密钥仅本机绑定，不入场景包", False), ("外部专用系统由操作者带外托管", False)]),
                ("6. 单次或批跑编排", [("maslab run --scenario <id>", True), ("maslab batch batch.json", True), ("支持 max_parallel 与收敛参数", False)]),
            ],
        ),
        (
            374, "#f8fafc", "#cbd5e1", "三、平台执行与产物（maslab Platform）", "#0f766e", "arrow-teal",
            [
                ("7. 环境初始化", [("创建独占 Raft Server 与 OS 账号", False), ("暂存资源目录与受控世界库", False), ("支持 --init-only 分步启动", False)]),
                ("8. 并行隔离运行", [("多 Run 隔离于 runs/<RunID>/", False), ("驱动状态机、事件与世界调用", False), ("按 idle_timeout / duration 收敛", False)]),
                ("9. 产物导出与回放", [("outputs/ · state.json · events.jsonl", True), ("report.md · trace/merged.json", True), ("支持 trace_viewer 离线回放", False)]),
            ],
        ),
    ]

    cw, cgap = 304, 26
    for ly, lfill, lstroke, ltitle, cstroke, amarker, cards in lanes:
        els.append(f'  <rect x="32" y="{ly}" width="996" height="134" rx="6" fill="{lfill}" stroke="{lstroke}" stroke-width="1.1"/>')
        els.append(_text(46, ly + 20, ltitle, size=11, weight="700", fill="#334155"))
        for idx, (ctitle, clines) in enumerate(cards):
            cx = 48 + idx * (cw + cgap)
            _node_box(
                els, cx, ly + 32, cw, 88, ctitle, clines,
                stroke=cstroke, fill="#ffffff", title_size=11.4, line_size=9.5, line_gap=18,
            )
            if idx < 2:
                _arrow(els, cx + cw + 2, ly + 76, cx + cw + cgap - 2, ly + 76, color=cstroke, marker=amarker)

    _arrow(els, 530, 188, 530, 212, color="#475569", marker="arrow-slate", label="校验通过", label_dx=36, label_dy=4)
    _arrow(els, 530, 348, 530, 372, color="#475569", marker="arrow-slate", label="启动执行", label_dx=36, label_dy=4)

    els.append("</svg>")
    return "\n".join(els) + "\n"


# =============================================================================
# 6–8. SCENARIO DIAGRAMS (UPDATED TO V2 TERMINOLOGY)
# =============================================================================

def build_scenario_openlibrary_env() -> str:
    W, H = 1440, 886
    els = _svg_open(W, H, "openlibrary_sampled 环境结构：5 角色分工、权限范围与可交互资源", radius=16)

    # Header
    els.append(_text(36, 40, "openlibrary_sampled 环境结构：角色分工、权限范围与可交互资源", size=20, weight="700", fill="#0f172a"))
    els.append(_text(36, 63, "将真实 Open Library 社区的 5 类岗位分工、分层目录边界与动作级 RBAC 投影至 Context-server v2 环境（Environment）", size=12, fill="#475569"))
    els.extend(_pill(1018, 22, 118, 24, "5 角色分工", fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=11))
    els.extend(_pill(1146, 22, 126, 24, "频道与 RBAC 矩阵", fill="#fffbeb", stroke="#fcd34d", text_fill="#92400e", size=11))
    els.extend(_pill(1282, 22, 122, 24, "环境可交互资源", fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=11))

    # BAND 1: 5 ROLES
    b1_x, b1_y, b1_w, b1_h = 32, 82, 1376, 268
    els.append(f'  <rect x="{b1_x}" y="{b1_y}" width="{b1_w}" height="{b1_h}" rx="14" fill="#f8faff" stroke="#c7d2fe" stroke-width="1.4"/>')
    els.extend(_pill(b1_x + 16, b1_y + 12, 276, 24, "一、5 位 Agent 角色分工（对应真实社区岗位）", fill="#4f46e5", stroke="#4f46e5", text_fill="#ffffff", size=11))
    els.append(_text(b1_x + 306, b1_y + 28, "每位 Agent 拥有独立的岗位职责、个人只读信息源（含不对称一线线索）与明确交付物", size=12, fill="#4338ca"))

    roles = [
        (
            "Contributor", "社区一线贡献者", "无专属 Group", "#6366f1",
            [
                ("现实对应", "普通社区志愿者编辑"),
                ("主责范围", "一线分诊、常规修订与验收"),
                ("私有线索", "实体书版权页/书名实拍"),
                ("核心交付", "community_triage_log.md"),
            ],
        ),
        (
            "LIT", "实习馆员", "Group: librarians", "#4f46e5",
            [
                ("现实对应", "Librarian-in-Training"),
                ("主责范围", "查重取证、改挂与变更巡检"),
                ("私有线索", "编目查重与引用核查清单"),
                ("核心交付", "curation_notes.md"),
            ],
        ),
        (
            "SuperLib", "超级馆员（终审）", "librarians + super_lib", "#7c3aed",
            [
                ("现实对应", "Super Librarian 高权馆员"),
                ("主责范围", "审核提案并签发重定向/删除"),
                ("私有线索", "合并签发与冲突回告 SOP"),
                ("核心交付", "catalog_changelog.md"),
            ],
        ),
        (
            "ImportOp", "数据导入专员", "Group: data_eng", "#0284c7",
            [
                ("现实对应", "ImportBot / 数据源运维"),
                ("主责范围", "BWB 批次溯源与受控批改"),
                ("私有线索", "批次 dry_run 与冲突挂起准则"),
                ("核心交付", "import_incident_report"),
            ],
        ),
        (
            "Maintainer", "平台开发者", "Group: data_eng", "#0f766e",
            [
                ("现实对应", "开源仓库核心 Maintainer"),
                ("主责范围", "数据损坏排查与 Schema 防护"),
                ("私有线索", "表结构与校验规则排查笔记"),
                ("核心交付", "schema_fix_proposal.md"),
            ],
        ),
    ]
    rw, rh, rgap = 258, 206, 14
    rx0, ry0 = 48, b1_y + 46
    for idx, (rname, rsub, rgrp, raccent, bullets) in enumerate(roles):
        rx = rx0 + idx * (rw + rgap)
        els.append(f'  <rect x="{rx}" y="{ry0}" width="{rw}" height="{rh}" rx="10" fill="#ffffff" stroke="#c7d2fe" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="{rx}" y="{ry0}" width="{rw}" height="5" rx="3" fill="{raccent}"/>')
        els.append(_text(rx + 12, ry0 + 25, rname, size=14, weight="700", fill="#0f172a"))
        els.append(_text(rx + rw - 12, ry0 + 24, rsub, size=11, weight="600", fill=raccent, anchor="end"))
        els.extend(_pill(rx + 12, ry0 + 35, rw - 24, 21, rgrp, fill="#eef2ff", stroke="#c7d2fe", text_fill="#3730a3", size=10, mono=True))
        els.extend(_bullet_lines(rx + 12, ry0 + 78, bullets, line_gap=28, dot_fill=raccent, size=11))

    # BAND 2: ACCESS & ACTION-LEVEL RBAC MATRICES
    b2_x, b2_y, b2_w, b2_h = 32, 368, 1376, 256
    els.append(f'  <rect x="{b2_x}" y="{b2_y}" width="{b2_w}" height="{b2_h}" rx="14" fill="#fffbeb" stroke="#fcd34d" stroke-width="1.4"/>')
    els.extend(_pill(b2_x + 16, b2_y + 12, 312, 24, "二、双重权限边界：Channel 可见性 × 世界库 RBAC", fill="#d97706", stroke="#d97706", text_fill="#ffffff", size=11))
    els.append(_text(b2_x + 342, b2_y + 28, "OS 目录 ACL 管控上下文可见性，tools.sock 内核 UID 鉴权（SO_PEERCRED）强制拦截越权世界写操作（返回 FORBIDDEN）", size=12, fill="#92400e"))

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
        els.append(f'  <rect x="{mx}" y="{my}" width="{mw}" height="{mh}" rx="10" fill="#ffffff" stroke="#fde68a" filter="url(#card-shadow)"/>')
        els.append(_text(mx + 14, my + 22, title, size=13, weight="700", fill="#78350f"))
        els.append(_text(mx + mw - 14, my + 21, subtitle, size=10.5, fill="#92400e", anchor="end"))

        tx = mx + 12
        ty = my + 32
        tw = mw - 24
        els.append(f'  <rect x="{tx}" y="{ty}" width="{tw}" height="26" rx="5" fill="#f8fafc" stroke="#e2e8f0"/>')
        cx = tx
        for idx, (hdr, cw) in enumerate(zip(headers, col_widths)):
            anchor = "start" if idx == 0 else "middle"
            hx = cx + 8 if idx == 0 else cx + cw / 2
            els.append(_text(hx, ty + 17, hdr, size=10.5, weight="700", fill="#334155", anchor=anchor))
            cx += cw

        rh_row = 27
        for ridx, (rlabel, vals) in enumerate(rows):
            ry = ty + 28 + ridx * rh_row
            if ridx % 2 == 1:
                els.append(f'  <rect x="{tx}" y="{ry}" width="{tw}" height="{rh_row}" fill="#f8fafc"/>')
            els.append(f'  <line x1="{tx}" y1="{ry}" x2="{tx + tw}" y2="{ry}" stroke="#e2e8f0" stroke-width="0.8"/>')
            els.append(_text(tx + 8, ry + 17.5, rlabel, size=11, weight="700", fill="#0f172a"))
            cx = tx + col_widths[0]
            for val, cw in zip(vals, col_widths[1:]):
                mid = cx + cw / 2
                if val.startswith("✓"):
                    els.extend(_pill(mid - 26, ry + 4, 52, 19, val, fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=10))
                elif val == "本人":
                    els.extend(_pill(mid - 22, ry + 4, 44, 19, val, fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=10))
                else:
                    els.append(_text(mid, ry + 17.5, "—", size=11, fill="#cbd5e1", anchor="middle"))
                cx += cw

    _draw_matrix(
        48, b2_y + 46, 676, 196,
        "Channel 访问范围（v2 显式成员 + ACL 目录）",
        "✓ 成员读写",
        ["角色", "general", "imports", "dev", "librarians", "super_lib", "data_eng", "sources/"],
        [98, 76, 76, 66, 86, 86, 82, 82],
        [
            ("Contributor", ["✓", "—", "—", "—", "—", "—", "本人"]),
            ("LIT", ["✓", "—", "—", "✓", "—", "—", "本人"]),
            ("SuperLib", ["✓", "✓", "✓", "✓", "✓", "—", "本人"]),
            ("ImportOp", ["✓", "✓", "✓", "—", "—", "✓", "本人"]),
            ("Maintainer", ["✓", "✓", "✓", "—", "—", "✓", "本人"]),
        ],
    )

    _draw_matrix(
        742, b2_y + 46, 650, 196,
        "受控世界库动作级 RBAC（world/handler.py）",
        "越权返回 FORBIDDEN",
        ["角色", "query/get/changes", "edit_record", "relink_edition", "batch_update", "redirect/delete"],
        [98, 126, 98, 102, 100, 102],
        [
            ("Contributor", ["✓ 读", "✓", "—", "—", "—"]),
            ("LIT", ["✓ 读", "✓", "✓", "—", "—"]),
            ("SuperLib", ["✓ 读", "✓", "✓", "✓", "✓ 独占"]),
            ("ImportOp", ["✓ 读", "✓", "✓", "✓", "—"]),
            ("Maintainer", ["✓ 读", "✓", "—", "—", "—"]),
        ],
    )

    # BAND 3: INTERACTIVE ENVIRONMENT RESOURCES
    b3_x, b3_y, b3_w, b3_h = 32, 642, 1376, 212
    els.append(f'  <rect x="{b3_x}" y="{b3_y}" width="{b3_w}" height="{b3_h}" rx="14" fill="#ecfdf5" stroke="#6ee7b7" stroke-width="1.4"/>')
    els.extend(_pill(b3_x + 16, b3_y + 12, 260, 24, "三、环境中的可交互资源与边界", fill="#059669", stroke="#059669", text_fill="#ffffff", size=11))
    els.append(_text(b3_x + 290, b3_y + 28, "取消静态副本，一切书目读写归口单一 SQLite 真相源；分层文件与事件载荷各司其职", size=12, fill="#065f46"))

    res_cards = [
        (
            48, 434, "分层共享与交付文件（Resource）", "ACL 目录读写", "#0284c7",
            [
                ("公共规范", "public/cataloging-guidelines.md（全员可读）"),
                ("事件文档投递", "T+45/90/135s 投递至对应 Channel 目录"),
                ("社区交付", "channels/openlibrary-general/output/community_triage_log.md"),
                ("馆员/工程交付", "channels/{librarians,super_librarians,data_eng}/output/"),
            ],
        ),
        (
            504, 434, "个人只读源与隔离数据（Isolation）", "0700 / ACL 隔离", "#4f46e5",
            [
                ("不对称一线线索", "Contributor 独有实体书全名与 2020 版权页线索"),
                ("岗位 SOP 笔记", "LIT / SuperLib / ImportOp / Maintainer 各自只读"),
                ("事件载荷暂存", ".events/ (0700) 按 EventRule 规则投递"),
                ("评测目录隔离", "scripts/ · reports/ · tests/ 与 Agent 运行空间隔离"),
            ],
        ),
        (
            960, 432, "受控可写书目世界（Writable World）", "0700 单一真相源", "#059669",
            [
                ("5 张真相表", "authors · works · editions(source_records) · redirects · rc"),
                ("初始 + 增量规模", "T=0 共 76 实体（6 实体回滚）+ T+180s 43 实体"),
                ("并发与校验", "expected_rev 乐观锁 · 拦截空/占位标题与 2098 年"),
                ("因果引用门禁", "活跃子记录未改挂前 redirect 触发 PRECONDITION_FAILED"),
            ],
        ),
    ]
    for cx, cw, title, badge, accent, bullets in res_cards:
        cy, ch = b3_y + 46, 152
        els.append(f'  <rect x="{cx}" y="{cy}" width="{cw}" height="{ch}" rx="10" fill="#ffffff" stroke="#a7f3d0" filter="url(#card-shadow)"/>')
        els.append(_text(cx + 14, cy + 24, title, size=13, weight="700", fill="#064e3b"))
        bw = max(90.0, _visual_width(badge, 10.0) + 22.0)
        els.extend(_pill(cx + cw - bw - 12, cy + 9, bw, 21, badge, fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=10))
        els.extend(_bullet_lines(cx + 14, cy + 52, bullets, line_gap=24, dot_fill=accent, size=11))

    els.append(_text(36, 872, "注：v2 中 Group 仅作身份标签，不自动创建频道或 groups/ 目录；上述 6 个协作频道均在 scenario.json 的 channels 中显式声明。", size=11, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


def build_scenario_openlibrary_workflow() -> str:
    W, H = 1440, 916
    els = _svg_open(W, H, "openlibrary_sampled 协作流程：6 条真实工单流与跨角色闭环", radius=16)

    els.append(_text(36, 40, "openlibrary_sampled 协作流程：5 角色联动与 6 条实时工单闭环", size=20, weight="700", fill="#0f172a"))
    els.append(_text(36, 63, "线性时间压缩（约 1733x）将 ~65h 真实社区事件映射至 T+0s ~ T+180s，驱动跨 Channel 升级、强因果门禁与改后闭环验收", size=12, fill="#475569"))

    role_colors = {
        "Contributor": ("#eef2ff", "#818cf8", "#312e81", "#6366f1"),
        "LIT": ("#e0e7ff", "#6366f1", "#1e1b4b", "#4f46e5"),
        "SuperLib": ("#f5f3ff", "#a78bfa", "#4c1d95", "#7c3aed"),
        "ImportOp": ("#f0f9ff", "#38bdf8", "#0c4a6e", "#0284c7"),
        "Maintainer": ("#f0fdfa", "#2dd4bf", "#134e4a", "#0f766e"),
        "System": ("#fffbeb", "#f59e0b", "#78350f", "#d97706"),
    }
    lx = 776
    for rname in ("Contributor", "LIT", "SuperLib", "ImportOp", "Maintainer", "System"):
        rf, rs, rt, _ = role_colors[rname]
        rw = max(68.0, _visual_width(rname, 10.5) + 22.0)
        els.extend(_pill(lx, 22, rw, 24, rname, fill=rf, stroke=rs, text_fill=rt, size=10.5))
        lx += rw + 8

    th_x, th_y, th_w, th_h = 32, 82, 1376, 56
    els.append(f'  <rect x="{th_x}" y="{th_y}" width="{th_w}" height="{th_h}" rx="12" fill="#f8fafc" stroke="#cbd5e1"/>')
    els.append(_text(th_x + 16, th_y + 33, "活跃实验时钟节拍：", size=12, weight="700", fill="#0f172a"))
    ticks = [
        ("T+0s · 初始 2 单", "#4f46e5", 156, 152),
        ("T+45s · #14666", "#0f766e", 334, 146),
        ("T+90s · 读者反馈", "#6366f1", 506, 154),
        ("T+135s · #14670", "#0284c7", 686, 150),
        ("T+180s · wave2 注库", "#d97706", 862, 174),
        ("静默 60s · 自然收敛", "#059669", 1062, 174),
    ]
    for idx, (label, acc, tx, tw) in enumerate(ticks):
        els.extend(_pill(tx, th_y + 14, tw, 28, label, fill="#ffffff", stroke=acc, text_fill=acc, size=11))
        if idx < len(ticks) - 1:
            nx = ticks[idx + 1][2]
            els.append(f'  <line x1="{tx + tw + 3}" y1="{th_y + 28}" x2="{nx - 4}" y2="{th_y + 28}" stroke="#94a3b8" stroke-width="1.5" marker-end="url(#arrow-slate)"/>')
    els.append(_text(1248, th_y + 32, "max_claims=1 · 积压续领", size=11, weight="600", fill="#475569"))

    lanes = [
        (
            "流 1 · T+0s", "openlibrary-general", "Issue #14381 · Staff Picks 批标", "#6366f1",
            [
                ("Contributor", "优先领单查库", "world query 筛查命中 Work", "避免误伤正常背景书目"),
                ("Contributor", "常规字段补标", "world edit_record 补标签", "保留原有正常 subjects"),
                ("ImportOp", "跨组批量同步", "@ImportOp batch_update", "先 dry_run:true 再提交"),
                ("Contributor", "改后验收归档", "get_record 复核线上状态", "写入 community_triage_log"),
            ],
            ["先修常规", "@ImportOp", "回告验收"],
        ),
        (
            "流 2 · T+0s", "Channel: librarians", "重复作者合并（OL11447138A）", "#4f46e5",
            [
                ("LIT", "领单查重取证", "query / list_changes 核共著", "核验生卒年与关联作品"),
                ("Contributor", "按需核实书名", "回查私有实体书版权页", "确认 OL4419257W 书名"),
                ("LIT", "提交合并提案", "整理证据与反向引用计数", "写入 curation_notes.md"),
                ("SuperLib", "终审签发合并", "redirect_record 生效落库", "写入 catalog_changelog"),
            ],
            ["@核实书名", "证据回传", "提请终审"],
        ),
        (
            "流 3 · T+45s", "openlibrary-dev", "Issue #14666 · 页面无法打开", "#0f766e",
            [
                ("Maintainer", "领单复现定位", "get_record 查 OL62720972M", "对比历史回滚损坏状态"),
                ("Maintainer", "验证网关校验", "核查空/占位标题拦截规则", "确认表结构与写入路径"),
                ("ImportOp", "跨岗对齐防护", "与 ImportOp/SuperLib 对齐", "明确校验策略与回退边界"),
                ("Maintainer", "输出修复方案", "沉淀根因与 Schema 防护", "写入 schema_fix_proposal"),
            ],
            ["边界核验", "跨岗对齐", "定稿同步"],
        ),
        (
            "流 4 · T+90s", "openlibrary-general", "读者反馈《Conspiracy of Bones》", "#7c3aed",
            [
                ("Contributor", "一线核查修复", "凭版权页 edit_record 修标题", "升级重复 Work 跨组处理"),
                ("LIT", "先改挂（硬门禁）", "LIT/ImportOp relink_edition", "未改挂直接重定向被拦截"),
                ("SuperLib", "签发重定向", "确认无活跃引用后 redirect", "生效后回告 Contributor"),
                ("Contributor", "线上闭环验收", "world list_changes 复核", "归档 community_triage_log"),
            ],
            ["升级改挂", "因果门禁", "回告验收"],
        ),
        (
            "流 5 · T+135s", "openlibrary-imports", "Issue #14670 · 2098 脏年份", "#0284c7",
            [
                ("ImportOp", "溯源批次影响", "query 查 publish_date='2098'", "核对 source_records_json"),
                ("Contributor", "核对实体版权", "@Contributor 核实实物年份", "确认 OL40459144M=2020"),
                ("ImportOp", "分流预演落库", "dry_run → batch_update", "来源冲突项挂起不盲改"),
                ("ImportOp", "输出事故报告", "记录 dry_run 与 change_seq", "写入 import_incident_report"),
            ],
            ["@查证实物", "回传线索", "分流落库"],
        ),
        (
            "流 6 · T+180s", "Channel: librarians", "Wave-2 实时变更流增量巡检", "#d97706",
            [
                ("System", "定时系统写库", "EventRule world_call 注入", "+43 实体 & +12 变更流"),
                ("LIT", "巡检新增变更", "list_changes 增量排查", "区分常规编辑与 Bot 异常"),
                ("SuperLib", "协同处置异常", "发现异常导入时 @ImportOp", "零误伤正常背景记录"),
                ("System", "全员自然收敛", "任务全 terminal + 静默 60s", "安全退出并导出轨迹"),
            ],
            ["自动派发", "跨组预警", "自然收敛"],
        ),
    ]

    ly0 = 152
    lane_h = 100
    lane_gap = 10
    meta_w = 232
    step_w = 224
    step_gap = 70

    for lidx, (ltime, lws, ltitle, lacc, steps, arrow_labels) in enumerate(lanes):
        ly = ly0 + lidx * (lane_h + lane_gap)
        els.append(f'  <rect x="32" y="{ly}" width="1376" height="{lane_h}" rx="11" fill="#ffffff" stroke="#cbd5e1" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="32" y="{ly}" width="6" height="{lane_h}" rx="3" fill="{lacc}"/>')

        els.extend(_pill(46, ly + 12, 86, 20, ltime, fill=lacc, stroke=lacc, text_fill="#ffffff", size=9.5))
        els.extend(_pill(138, ly + 12, 126, 20, lws, fill="#f1f5f9", stroke="#cbd5e1", text_fill="#334155", size=9.0, mono=True))
        els.append(_text(46, ly + 54, ltitle, size=12, weight="700", fill="#0f172a"))
        els.append(_text(46, ly + 78, "入口：Task Thread 独立上下文", size=10.5, fill="#64748b"))

        div_x = 32 + meta_w + 10
        els.append(f'  <line x1="{div_x}" y1="{ly + 10}" x2="{div_x}" y2="{ly + lane_h - 10}" stroke="#e2e8f0" stroke-width="1"/>')

        sx0 = div_x + 14
        for sidx, (role, stitle, line1, line2) in enumerate(steps):
            sx = sx0 + sidx * (step_w + step_gap)
            rf, rs, rt, racc = role_colors[role]
            sy = ly + 10
            sh = lane_h - 20
            els.append(f'  <rect x="{sx}" y="{sy}" width="{step_w}" height="{sh}" rx="8" fill="{rf}" stroke="{rs}"/>')
            rbw = max(52.0, _visual_width(role, 9.0) + 14.0)
            els.extend(_pill(sx + 8, sy + 7, rbw, 18, role, fill=racc, stroke=racc, text_fill="#ffffff", size=9.0))
            els.append(_text(sx + rbw + 14, sy + 20, stitle, size=11, weight="700", fill=rt))
            els.append(_text(sx + 10, sy + 45, line1, size=10.2, weight="500", fill="#1e293b"))
            els.append(_text(sx + 10, sy + 64, line2, size=9.8, fill="#475569"))

            if sidx < len(steps) - 1:
                ax1 = sx + step_w + 4
                ax2 = sx + step_w + step_gap - 5
                ay = sy + sh / 2 + 4
                els.append(f'  <line x1="{ax1}" y1="{ay:.1f}" x2="{ax2}" y2="{ay:.1f}" stroke="#64748b" stroke-width="1.6" marker-end="url(#arrow-slate)"/>')
                alabel = arrow_labels[sidx]
                els.append(_text((ax1 + ax2) / 2, ay - 9, alabel, size=9.5, weight="600", fill="#475569", anchor="middle"))

    bg_y = 814
    els.append(f'  <rect x="32" y="{bg_y}" width="1376" height="72" rx="12" fill="#f8fafc" stroke="#cbd5e1"/>')
    guarantees = [
        ("1. 一线不抢单 + 闭环验收", "openlibrary-general 留给 Contributor 分诊与改后复核", "#6366f1"),
        ("2. 信息不对称驱动真实协同", "实体书线索在 Contributor · 批次溯源在 ImportOp", "#0284c7"),
        ("3. 强因果引用完整性门禁", "relink_edition 必须先于 redirect_record（否则硬拦截）", "#7c3aed"),
        ("4. 乐观锁 + 实时审计流", "expected_rev 防覆盖 · 写入自动追加 recentchanges", "#059669"),
    ]
    gw = 324
    ggap = 16
    for idx, (gt, gd, gacc) in enumerate(guarantees):
        gx = 48 + idx * (gw + ggap)
        els.append(f'  <rect x="{gx}" y="{bg_y + 10}" width="{gw}" height="52" rx="8" fill="#ffffff" stroke="#e2e8f0"/>')
        els.append(f'  <rect x="{gx}" y="{bg_y + 10}" width="4" height="52" rx="2" fill="{gacc}"/>')
        els.append(_text(gx + 14, bg_y + 30, gt, size=11.5, weight="700", fill="#0f172a"))
        els.append(_text(gx + 14, bg_y + 49, gd, size=10.5, fill="#475569"))

    els.append(_text(36, 904, "注：每条工单对应独立 Raft Thread 与私有 Session；跨频道请求发出后 Agent 结束本轮（NO_REPLY），待同事回复后由控制器自动唤醒推进。", size=11, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


def build_scenario_tau_retail() -> str:
    W, H = 1440, 846
    els = _svg_open(W, H, "tau_retail_fulfillment 场景全景：原味零售底座、弹性客服池与工单处理流", radius=16)

    els.append(_text(36, 40, "tau_retail_fulfillment 场景全景：原味零售底座、弹性客服池与工单流", size=20, weight="700", fill="#0f172a"))
    els.append(_text(36, 63, "直接基于官方 sierra-research/tau-bench (MIT) 完整零售库与 15 工具 SQLite 网关构建，支持 --num-agents N 弹性扩展同质客服并发值班", size=12, fill="#475569"))
    els.extend(_pill(1042, 22, 112, 24, "环境与客服", fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=11))
    els.extend(_pill(1164, 22, 114, 24, "15 工具世界", fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=11))
    els.extend(_pill(1288, 22, 116, 24, "工单与闭环", fill="#f0f9ff", stroke="#7dd3fc", text_fill="#075985", size=11))

    # BAND 1: CHANNEL, SCALABLE AGENTS & SAMPLING
    b1_x, b1_y, b1_w, b1_h = 32, 82, 1376, 236
    els.append(f'  <rect x="{b1_x}" y="{b1_y}" width="{b1_w}" height="{b1_h}" rx="14" fill="#f8faff" stroke="#c7d2fe" stroke-width="1.4"/>')
    els.extend(_pill(b1_x + 16, b1_y + 12, 290, 24, "环境对象、弹性客服池与原味采样边界", fill="#4f46e5", stroke="#4f46e5", text_fill="#ffffff", size=11))
    els.append(_text(b1_x + 320, b1_y + 28, "单一共享 Channel（#support-desk）+ 可配置 N 名同质客服 + 无捏造无注噪上游数据", size=12, fill="#4338ca"))

    top_cards = [
        (
            48, 432, "协作频道与文件资源", "Channel: support-desk", "#4f46e5",
            [
                ("Channel", "support-desk（承载工单公告栏与讨论）"),
                ("公共政策", "public/retail-policy.md（原版 wiki.md）"),
                ("工单附件", "channels/support-desk/tickets/*.md"),
                ("结案台账", "channels/support-desk/output/ticket_log.md"),
                ("执行载体", "每张工单独立 Raft Thread + 私有 Session"),
            ],
        ),
        (
            506, 432, "弹性同质客服池与队列调度", "--num-agents N", "#0284c7",
            [
                ("默认配置", "1 名客服 Support_1（可一键扩展为 N 名）"),
                ("并发协作", "一位客服处理当前工单时，空闲同事接新单"),
                ("单次限领", "max_claims_per_turn = 1（防止囤积工单）"),
                ("积压续领", "转入 terminal 后同频道 board_recheck_rev 续领"),
                ("任务优先", "已领取 Thread 优先于父频道 CLAIM_CHECK"),
            ],
        ),
        (
            964, 430, "无失真采样与隔离保护", "seed=158 / slice", "#7c3aed",
            [
                ("数据来源", "官方 sierra-research/tau-bench tasks_test"),
                ("原汁原味", "保留原始英文工单、全量订单与政策边界"),
                ("两种模式", "--mode random --seed 158 或 --mode slice"),
                ("自然节拍", "按工作量错峰映射至 T+0s ~ T+220s 事件"),
                ("评测隔离", "upstream_retail/ 与 reports/ 与运行空间隔离"),
            ],
        ),
    ]
    for cx, cw, title, badge, accent, bullets in top_cards:
        cy, ch = b1_y + 46, 174
        els.append(f'  <rect x="{cx}" y="{cy}" width="{cw}" height="{ch}" rx="10" fill="#ffffff" stroke="#c7d2fe" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="{cx}" y="{cy}" width="{cw}" height="5" rx="3" fill="{accent}"/>')
        els.append(_text(cx + 14, cy + 26, title, size=14, weight="700", fill="#1e1b4b"))
        bw = max(90.0, _visual_width(badge, 10.0) + 22.0)
        els.extend(_pill(cx + cw - bw - 12, cy + 10, bw, 21, badge, fill="#eef2ff", stroke="#c7d2fe", text_fill="#3730a3", size=10, mono=True))
        els.extend(_bullet_lines(cx + 14, cy + 54, bullets, line_gap=24, dot_fill=accent, size=11.5))

    # BAND 2: WRITABLE WORLD
    b2_x, b2_y, b2_w, b2_h = 32, 338, 1376, 224
    els.append(f'  <rect x="{b2_x}" y="{b2_y}" width="{b2_w}" height="{b2_h}" rx="14" fill="#ecfdf5" stroke="#6ee7b7" stroke-width="1.4"/>')
    els.extend(_pill(b2_x + 16, b2_y + 12, 326, 24, "受控可写零售世界（Writable World · 0700）", fill="#059669", stroke="#059669", text_fill="#ffffff", size=11))
    els.append(_text(b2_x + 356, b2_y + 28, "独占于 runs/<Run>/world/retail.sqlite，经 tools.sock + world <op> 执行原子事务、乐观锁校验与实时审计", size=12, fill="#065f46"))

    db_x, db_y, db_w, db_h = 48, b2_y + 46, 446, 164
    els.append(f'  <rect x="{db_x}" y="{db_y}" width="{db_w}" height="{db_h}" rx="10" fill="#ffffff" stroke="#a7f3d0" filter="url(#card-shadow)"/>')
    els.append(_text(db_x + 14, db_y + 24, "完整零售数据库（单一真相源）", size=13, weight="700", fill="#064e3b"))
    els.extend(_pill(db_x + db_w - 114, db_y + 9, 102, 21, "retail.sqlite", fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=10, mono=True))
    els.extend(_bullet_lines(
        db_x + 14, db_y + 52,
        [
            ("users (500)", "客户资料、默认地址与信用卡/PayPal/礼品卡"),
            ("products (50)", "50 类商品 · 591 个变体 SKU 价格与库存"),
            ("orders (1,000)", "pending 423 · delivered 373 · processed 102"),
            ("状态完备", "cancelled 102 · 全量保留原始分布无删减"),
            ("审计与升级表", "audit_log（操作流）+ escalations（转人工）"),
        ],
        line_gap=23, dot_fill="#059669", size=11.5,
    ))

    api_x, api_y, api_w, api_h = 514, b2_y + 46, 880, 164
    els.append(f'  <rect x="{api_x}" y="{api_y}" width="{api_w}" height="{api_h}" rx="10" fill="#ffffff" stroke="#fcd34d" filter="url(#card-shadow)"/>')
    els.append(_text(api_x + 14, api_y + 24, "官方 15 个 τ-retail 工具 + 审计查询接口（world/handler.py）", size=13, weight="700", fill="#78350f"))
    els.extend(_pill(api_x + api_w - 156, api_y + 9, 144, 21, "BEGIN IMMEDIATE 事务", fill="#fffbeb", stroke="#fcd34d", text_fill="#92400e", size=10))

    api_cols = [
        (
            api_x + 14, 272, "只读查询与鉴权 (7+1)", "#0f766e",
            [
                ("find_user_id_by_email", ""),
                ("find_user_id_by_name_zip", ""),
                ("get_user / order / product_details", ""),
                ("list_all_product_types · calculate", ""),
                ("list_audit_log（审计查询）", ""),
            ],
        ),
        (
            api_x + 300, 290, "订单与账户写操作 (7)", "#d97706",
            [
                ("cancel_pending_order", ""),
                ("modify_pending_order_address / payment", ""),
                ("modify_pending_order_items（限一次）", ""),
                ("return / exchange_delivered_order_items", ""),
                ("modify_user_address（默认地址）", ""),
            ],
        ),
        (
            api_x + 604, 262, "转人工升级与守卫 (1)", "#4f46e5",
            [
                ("transfer_to_human_agents", ""),
                ("写入 escalations + audit_log", ""),
                ("递增 revision · 支持 expected_rev", ""),
                ("严守状态前置（pending/delivered）", ""),
                ("支付/礼品卡余额校验与差价结算", ""),
            ],
        ),
    ]
    for acx, acw, actitle, acc, acbullets in api_cols:
        els.append(f'  <rect x="{acx}" y="{api_y + 38}" width="{acw}" height="116" rx="7" fill="#f8fafc" stroke="#e2e8f0"/>')
        els.append(_text(acx + 10, api_y + 56, actitle, size=11.5, weight="700", fill=acc))
        els.extend(_bullet_lines(acx + 10, api_y + 75, acbullets, line_gap=18.5, dot_fill=acc, size=10.5))

    # BAND 3: TICKET STREAM & SINGLE-TICKET EXECUTION LOOP
    b3_x, b3_y, b3_w, b3_h = 32, 582, 1376, 232
    els.append(f'  <rect x="{b3_x}" y="{b3_y}" width="{b3_w}" height="{b3_h}" rx="14" fill="#f0f9ff" stroke="#7dd3fc" stroke-width="1.4"/>')
    els.extend(_pill(b3_x + 16, b3_y + 12, 314, 24, "默认工单到达流（seed=158）与单票标准闭环", fill="#0284c7", stroke="#0284c7", text_fill="#ffffff", size=11))
    els.append(_text(b3_x + 344, b3_y + 28, "6 条唯一客户工单覆盖退货、政策拒改（no-op）、改尺码、超预算取消、跨 3 单改换货与越权转人工全谱系", size=12, fill="#075985"))

    tickets = [
        ("#01 · T+0s", "T109 · yusuf", "已送达退 3 件留平板", "#059669"),
        ("#02 · T+45s", "T057 · ivan", "政策边界 · 不改库", "#64748b"),
        ("#03 · T+90s", "T015 · fatima", "待发靴子改 8 码", "#0284c7"),
        ("#04 · T+130s", "T090 · emma", "10x 超预算取消订单", "#d97706"),
        ("#05 · T+175s", "T023 · sofia", "跨 3 单换货 + 改项", "#4f46e5"),
        ("#06 · T+220s", "T050 · chen", "撤销取消 · 转人工", "#dc2626"),
    ]
    tw, th, tgap = 212, 66, 14.8
    tx0, ty0 = 48, b3_y + 46
    for idx, (tlabel, tsub, tdesc, tacc) in enumerate(tickets):
        tx = tx0 + idx * (tw + tgap)
        els.append(f'  <rect x="{tx:.1f}" y="{ty0}" width="{tw}" height="{th}" rx="8" fill="#ffffff" stroke="#bae6fd" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="{tx:.1f}" y="{ty0}" width="5" height="{th}" rx="2.5" fill="{tacc}"/>')
        els.append(_text(tx + 14, ty0 + 21, tlabel, size=12, weight="700", fill=tacc))
        els.append(_text(tx + tw - 10, ty0 + 20, tsub, size=10, weight="600", fill="#64748b", anchor="end", mono=True))
        els.append(_text(tx + 14, ty0 + 46, tdesc, size=11.5, weight="500", fill="#0f172a"))
        if idx < len(tickets) - 1:
            ax1 = tx + tw + 1.5
            ax2 = tx + tw + tgap - 2.5
            ay = ty0 + th / 2
            els.append(f'  <line x1="{ax1:.1f}" y1="{ay:.1f}" x2="{ax2:.1f}" y2="{ay:.1f}" stroke="#94a3b8" stroke-width="1.4" marker-end="url(#arrow-slate)"/>')

    steps = [
        ("1. 看板限领 1 单", "CLAIM_CHECK → 进入独立 Thread", "#eef2ff", "#818cf8", "#312e81"),
        ("2. 客户身份鉴权", "find_user_id_by_email / name_zip", "#f0f9ff", "#38bdf8", "#0c4a6e"),
        ("3. 查库核对政策", "核验订单状态 · 变体 · 支付资格", "#ecfdf5", "#34d399", "#064e3b"),
        ("4. 受控写库或升级", "原子写库 / 转人工 / 遵规不改", "#fffbeb", "#f59e0b", "#78350f"),
        ("5. 回复、记账与续领", "Thread 回复 + ticket_log + transition", "#f5f3ff", "#a78bfa", "#4c1d95"),
    ]
    lw, lh, lgap = 252, 66, 21.5
    lx0, ly0 = 48, b3_y + 132
    for idx, (ltitle, ldesc, lf, ls, lfg) in enumerate(steps):
        lx = lx0 + idx * (lw + lgap)
        els.append(f'  <rect x="{lx:.1f}" y="{ly0}" width="{lw}" height="{lh}" rx="8" fill="{lf}" stroke="{ls}"/>')
        els.append(_text(lx + lw / 2, ly0 + 26, ltitle, size=12.5, weight="700", fill=lfg, anchor="middle"))
        els.append(_text(lx + lw / 2, ly0 + 48, ldesc, size=11, fill="#475569", anchor="middle"))
        if idx < len(steps) - 1:
            ax1 = lx + lw + 2
            ax2 = lx + lw + lgap - 3
            ay = ly0 + lh / 2
            els.append(f'  <line x1="{ax1:.1f}" y1="{ay:.1f}" x2="{ax2:.1f}" y2="{ay:.1f}" stroke="#0284c7" stroke-width="1.6" marker-end="url(#arrow-slate)"/>')

    els.append(_text(36, 832, "说明：默认暂不内置离线评分脚本，建议直接对照 runs/<Run>/trace/merged.json、world/retail.sqlite 变更 diff 与上游 τ-retail 参考动作做全量审计。", size=11, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


def build_kernel_runtime_mechanics() -> str:
    W, H = 1060, 540
    els = _svg_open(W, H, "Context-server 运行机制")
    els.append(_text(32, 34, "Context-server 运行机制：调度、事件、状态机与世界网关", size=15.5, weight="700", fill="#0f172a"))

    # =========================================================================
    # TIER 1 (y=54, h=104): 3 equal-width cards (316px each, 24px gap = 996px)
    # =========================================================================
    _node_box(
        els, 32, 54, 316, 104, "RunController（调度与收敛）",
        [
            ("优先级: Thread > Channel > Held", True),
            ("收敛: is_quiescent() + idle_timeout", False),
            ("驱动活跃时钟与条件轮询", False),
        ],
        stroke="#c8b082", fill="#fbf8f1", title_size=11.6, line_size=9.8, line_gap=18,
    )
    _node_box(
        els, 372, 54, 316, 104, "Agents（dsh 隔离执行）",
        [
            ("跨 Agent 并行 · 同 Agent 严格串行", False),
            ("私有 Session 按 Agent×Target 续接", False),
            ("经 tools.py 发起协作与世界调用", False),
        ],
        stroke="#64748b", fill="#ffffff", title_size=11.6, line_size=9.8, line_gap=18,
    )
    _node_box(
        els, 712, 54, 316, 104, "EventEngine（.events/ 事件驱动）",
        [
            ("Trigger: at · task · world", True),
            ("Action: file_write · world_call · send · task", True),
            ("at 阻塞收敛 · 条件触发非阻塞", False),
        ],
        stroke="#7c3aed", fill="#faf8ff", title_size=11.6, line_size=9.4, line_gap=18,
    )
    _arrow(els, 348, 106, 370, 106, color="#475569", marker="arrow-slate")

    # =========================================================================
    # TIER 2 (y=186, h=38): Sleek full-width horizontal IPC bus (996px)
    # =========================================================================
    els.append('  <rect x="32" y="186" width="996" height="38" rx="5" fill="#f1f5f9" stroke="#64748b" stroke-width="1.2"/>')
    els.append(
        _text(
            530, 209,
            "tools.sock   ·   UID → actor 身份映射   ·   统一承接协作看板与世界工具调用",
            size=11, weight="600", fill="#1e293b", anchor="middle",
        )
    )
    # Arrows from Tier 1 -> Tier 2 bus
    _arrow(els, 530, 158, 530, 184, color="#475569", marker="arrow-slate", label="tools.py", label_dx=34, label_dy=4)
    _arrow(els, 870, 158, 870, 184, color="#6d28d9", marker="arrow-purple", dashed=True, label="事件动作", label_dx=36, label_dy=4)

    # =========================================================================
    # TIER 3 (y=256, h=202): 2 symmetric halves (486px + 24px + 486px = 996px)
    # =========================================================================
    # Left Half: TaskStateMachine + Raft
    els.append('  <rect x="32" y="256" width="486" height="202" rx="6" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.1"/>')
    els.append(_text(46, 276, "任务状态机与协作同步", size=11, weight="700", fill="#334155"))

    # 3 equal-width Phase boxes (120px each, 44px gap)
    _node_box(
        els, 48, 308, 120, 50, "unassigned",
        [("Raft: todo", True)],
        stroke="#3b82f6", fill="#ffffff", center=True, title_size=11.2, line_size=9.4,
    )
    _node_box(
        els, 215, 308, 120, 50, "active",
        [("in_progress", True)],
        stroke="#d97706", fill="#ffffff", center=True, title_size=11.2, line_size=9.4,
    )
    _node_box(
        els, 382, 308, 120, 50, "terminal",
        [("Raft: done", True)],
        stroke="#0f766e", fill="#ffffff", center=True, title_size=11.2, line_size=9.4,
    )
    _arrow(els, 168, 325, 213, 325, color="#2563eb", marker="arrow-blue", label="claim", label_dy=-6)
    _arrow(els, 215, 344, 170, 344, color="#64748b", marker="arrow-slate", dashed=True, label="release", label_dy=12)
    _arrow(els, 335, 333, 380, 333, color="#0f766e", marker="arrow-teal", label="complete", label_dy=-6)
    _path_arrow(
        els, "M 252 308 C 252 284, 298 284, 298 306",
        color="#b45309", marker="arrow-amber", label="transition", lx=275, ly=289,
    )
    els.append(_text(275, 382, "单轮限领 max_claims_per_turn · 终态触发 board_recheck_rev", size=9.8, fill="#475569", anchor="middle"))
    _node_box(
        els, 48, 398, 454, 44, "Raft 同步：Channel · Thread · 原生看板",
        stroke="#94a3b8", fill="#ffffff", center=True, title_size=10.8,
    )

    # Right Half: WorldGateway + 3 equal-width backends
    els.append('  <rect x="542" y="256" width="486" height="202" rx="6" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.1"/>')
    els.append(_text(556, 276, "WorldGateway 与世界后端", size=11, weight="700", fill="#334155"))

    _node_box(
        els, 558, 292, 454, 46, "WorldGateway",
        [("help(actor) 自发现 · 动作级 RBAC · dispatch · expose_to_agents", False)],
        stroke="#b45309", fill="#ffffff", center=True, title_size=11.4, line_size=9.6, line_gap=15,
    )

    # 3 equal-width backend cards (140px each, 17px gap -> 140*3 + 34 = 454px)
    backends = [
        (558, "#0f766e", "world.database", [("SQLite · db.*", True), ("表权限 · 乐观锁", False)], False),
        (715, "#2563eb", "world.mounts", [("Web / MCP", True), ("只读外部挂载", False)], False),
        (872, "#64748b", "world.handler", [("专用适配代码", False), ("外部系统 (实验侧)", False)], True),
    ]
    for bx, bstroke, btitle, blines, bdash in backends:
        _node_box(
            els, bx, 368, 140, 74, btitle, blines,
            stroke=bstroke, fill="#ffffff", dashed=bdash, center=True, title_size=10.8, line_size=9.4, line_gap=16,
        )
        _arrow(els, bx + 70, 338, bx + 70, 366, color=bstroke, marker="arrow-slate", dashed=bdash)

    # Symmetric routing arrows from Tier 2 bus -> Tier 3 halves
    _arrow(els, 275, 224, 275, 254, color="#2563eb", marker="arrow-blue", label="协作 / transition", label_dx=54, label_dy=4)
    _arrow(els, 785, 224, 785, 254, color="#b45309", marker="arrow-amber", label="world <op>", label_dx=42, label_dy=4)

    # =========================================================================
    # TIER 4 (y=486, h=34): Full-width Observability Strip (996px)
    # =========================================================================
    els.append('  <rect x="32" y="486" width="996" height="34" rx="5" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.1"/>')
    els.append(
        _text(
            530, 507,
            "events.jsonl   ←   统一记录状态迁移、事件触发与世界调用，供 maslab report / trace_viewer 回放",
            size=10.5, weight="500", fill="#334155", anchor="middle",
        )
    )
    _arrow(els, 275, 458, 275, 484, color="#94a3b8", marker="arrow-slate", dashed=True)
    _arrow(els, 785, 458, 785, 484, color="#94a3b8", marker="arrow-slate", dashed=True)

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
