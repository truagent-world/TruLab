#!/usr/bin/env python3
"""Generate clean, self-contained SVG architecture diagrams for README.md.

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
            total += 12.4 * scale
        elif ch in "ilIjtf.,:;!|' ":
            total += 4.2 * scale
        elif ch in "MW@#%&":
            total += 9.5 * scale
        else:
            total += 7.1 * scale
    return total


def _svg_open(width: int, height: int, title: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">',
        "  <defs>",
        '    <filter id="card-shadow" x="-4%" y="-6%" width="108%" height="116%">',
        '      <feDropShadow dx="0" dy="2" stdDeviation="3" flood-color="#0f172a" flood-opacity="0.06"/>',
        "    </filter>",
        '    <marker id="arrow-indigo" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#6366f1"/>',
        "    </marker>",
        '    <marker id="arrow-amber" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#d97706"/>',
        "    </marker>",
        '    <marker id="arrow-slate" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#64748b"/>',
        "    </marker>",
        '    <marker id="arrow-teal" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '      <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#0d9488"/>',
        "    </marker>",
        "  </defs>",
        f'  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="16" fill="#ffffff" stroke="#e2e8f0"/>',
    ]


def _text(
    x: float,
    y: float,
    content: str,
    *,
    size: float = 13,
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
    size: float = 11,
    weight: str = "600",
    mono: bool = False,
) -> list[str]:
    return [
        f'  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{h / 2:.1f}" fill="{fill}" stroke="{stroke}"/>',
        _text(x + w / 2, y + h / 2 + size * 0.35, label, size=size, weight=weight, fill=text_fill, anchor="middle", mono=mono),
    ]


def _bullet_lines(
    x: float,
    y: float,
    items: list[tuple[str, str]],
    *,
    line_gap: float = 24,
    dot_fill: str = "#6366f1",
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


def build_platform_architecture() -> str:
    W, H = 1440, 840
    els = _svg_open(W, H, "Context-server 平台架构：逻辑抽象层与运行实现层")

    # Header
    els.append(_text(36, 40, "Context-server (maslab) 平台架构：逻辑抽象层与运行实现层", size=20, weight="700", fill="#0f172a"))
    els.append(_text(36, 63, "上层定义声明式“环境与语义对象”抽象模型，中层由控制器与统一工具协议仲裁，下层映射至隔离运行载体与持久化存储", size=12, fill="#475569"))
    els.extend(_pill(1040, 22, 110, 24, "逻辑抽象层", fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=11))
    els.extend(_pill(1162, 22, 114, 24, "控制与协议", fill="#fffbeb", stroke="#fcd34d", text_fill="#92400e", size=11))
    els.extend(_pill(1288, 22, 116, 24, "运行实现层", fill="#f0fdfa", stroke="#5eead4", text_fill="#115e59", size=11))

    # 4 equal columns with generous horizontal margin (320px each, 24px gap)
    cols = [
        (48, 320),
        (392, 320),
        (736, 320),
        (1080, 312),
    ]

    # =========================================================================
    # BAND 1: LOGICAL / CONCEPTUAL LAYER
    # =========================================================================
    b1_x, b1_y, b1_w, b1_h = 32, 82, 1376, 220
    els.append(f'  <rect x="{b1_x}" y="{b1_y}" width="{b1_w}" height="{b1_h}" rx="14" fill="#f8faff" stroke="#c7d2fe" stroke-width="1.4"/>')
    els.extend(_pill(b1_x + 16, b1_y + 12, 224, 24, "逻辑抽象层 · Logical Layer", fill="#4f46e5", stroke="#4f46e5", text_fill="#ffffff", size=11))
    els.append(_text(b1_x + 254, b1_y + 28, "实验者通过 scenario.json 定义的环境语义（屏蔽底层 Raft / OS / SQLite 细节）", size=12, fill="#4338ca"))

    logical_cards = [
        (
            "团队与工作环境",
            "Team & Workspace",
            [
                ("Group", "角色组与组织身份边界"),
                ("Workspace", "协作工作环境抽象"),
                ("Agent", "岗位职责、成员与权限主体"),
                ("协作语义", "分工、@提及与跨空间协同"),
            ],
        ),
        (
            "任务、上下文与经历",
            "Task, Context & Experience",
            [
                ("Task", "open → claimed → done + 回执"),
                ("Scheduled Event", "活跃时钟外部事件流"),
                ("Context", "按权限与游标装配可见上下文"),
                ("Experience", "Agent 跨轮次累积的个体经历"),
            ],
        ),
        (
            "资源与受控世界",
            "Resource & Writable World",
            [
                ("共享 Resource", "公共 / 组 / 工作空间文件"),
                ("私有信息源", "按岗位隔离的只读材料"),
                ("Writable World", "业务单一真相源与规则"),
                ("治理不变量", "RBAC、版本锁与实时审计流"),
            ],
        ),
        (
            "实验编排与观测",
            "Experiment & Evaluation",
            [
                ("Scenario 模板", "声明式配置与可复现采样"),
                ("Run 生命周期", "创建 / 恢复 / 绑定 / 删除"),
                ("运行模式", "交互式 / 无头自然收敛退出"),
                ("事后分析", "离线快照报告与因果轨迹审计"),
            ],
        ),
    ]
    for (cx, cw), (title, sub, bullets) in zip(cols, logical_cards):
        cy, ch = b1_y + 46, 160
        els.append(f'  <rect x="{cx}" y="{cy}" width="{cw}" height="{ch}" rx="10" fill="#ffffff" stroke="#c7d2fe" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="{cx}" y="{cy}" width="{cw}" height="5" rx="3" fill="#6366f1"/>')
        els.append(_text(cx + 14, cy + 25, title, size=14, weight="700", fill="#1e1b4b"))
        els.append(_text(cx + 14, cy + 42, sub, size=10, weight="600", fill="#6366f1", mono=True))
        els.extend(_bullet_lines(cx + 14, cy + 66, bullets, line_gap=23, dot_fill="#6366f1", size=11.5))

    # =========================================================================
    # BAND 2: CONTROL PLANE & PROTOCOL BUS
    # =========================================================================
    b2_x, b2_y, b2_w, b2_h = 32, 340, 1376, 118
    els.append(f'  <rect x="{b2_x}" y="{b2_y}" width="{b2_w}" height="{b2_h}" rx="14" fill="#fffbeb" stroke="#fcd34d" stroke-width="1.5"/>')
    els.extend(_pill(b2_x + 16, b2_y + 12, 276, 24, "控制平面与工具协议 · Control Plane", fill="#d97706", stroke="#d97706", text_fill="#ffffff", size=11))
    els.append(_text(b2_x + 306, b2_y + 28, "唯一仲裁层：将逻辑层语义翻译为实现层调用，强制执行身份鉴权、调度规则与审计边界", size=12, fill="#92400e"))

    s1_x, s1_y, s1_w, s1_h = 48, b2_y + 46, 468, 60
    els.append(f'  <rect x="{s1_x}" y="{s1_y}" width="{s1_w}" height="{s1_h}" rx="8" fill="#ffffff" stroke="#fbbf24"/>')
    els.append(_text(s1_x + 14, s1_y + 22, "maslab 调度与规则引擎（RunController）", size=12.5, weight="700", fill="#78350f"))
    els.append(_text(s1_x + 14, s1_y + 43, "Thread > Channel > Held · 单次 CLAIM_CHECK 限领 1 单 · 同频道积压续领", size=11, fill="#475569"))

    s2_x, s2_y, s2_w, s2_h = 534, b2_y + 46, 476, 60
    els.append(f'  <rect x="{s2_x}" y="{s2_y}" width="{s2_w}" height="{s2_h}" rx="8" fill="#ffffff" stroke="#fbbf24"/>')
    els.append(_text(s2_x + 14, s2_y + 22, "统一工具协议边界（tools.sock · SO_PEERCRED UID 鉴权）", size=12.5, weight="700", fill="#78350f"))
    els.append(_text(s2_x + 14, s2_y + 43, "协作协议 read/send/claim/complete/create  +  世界网关 world <op>", size=11, fill="#475569"))

    s3_x, s3_y, s3_w, s3_h = 1028, b2_y + 46, 364, 60
    els.append(f'  <rect x="{s3_x}" y="{s3_y}" width="{s3_w}" height="{s3_h}" rx="8" fill="#ffffff" stroke="#fbbf24"/>')
    els.append(_text(s3_x + 14, s3_y + 22, "活跃时钟与可观测引擎（Clock & Observer）", size=12.5, weight="700", fill="#78350f"))
    els.append(_text(s3_x + 14, s3_y + 43, "驱动定时事件 / world_calls · 静默收敛 is_quiescent()", size=11, fill="#475569"))

    # Vertical mapping arrows: Band 1 -> Band 2
    for cx, cw in cols:
        mx = cx + cw / 2
        els.append(
            f'  <line x1="{mx:.1f}" y1="{b1_y + b1_h}" x2="{mx:.1f}" y2="{b2_y - 2}" '
            'stroke="#6366f1" stroke-width="1.8" stroke-dasharray="5,3" marker-end="url(#arrow-indigo)"/>'
        )
    els.extend(_pill(W / 2 - 118, b1_y + b1_h + 8, 236, 22, "抽象语义 ↓ 规则仲裁与协议映射", fill="#ffffff", stroke="#a5b4fc", text_fill="#4338ca", size=10.5))

    # =========================================================================
    # BAND 3: IMPLEMENTATION / RUNTIME LAYER
    # =========================================================================
    b3_x, b3_y, b3_w, b3_h = 32, 496, 1376, 310
    els.append(f'  <rect x="{b3_x}" y="{b3_y}" width="{b3_w}" height="{b3_h}" rx="14" fill="#f0fdfa" stroke="#99f6e4" stroke-width="1.4"/>')
    els.extend(_pill(b3_x + 16, b3_y + 12, 260, 24, "运行实现层 · Implementation Layer", fill="#0f766e", stroke="#0f766e", text_fill="#ffffff", size=11))
    els.append(_text(b3_x + 290, b3_y + 28, "实际承载抽象对象的底层服务、进程沙箱、文件系统与轨迹存储（Channel / Thread / Session 位于本层）", size=12, fill="#115e59"))

    # Vertical mapping arrows: Band 2 <-> Band 3
    for cx, cw in cols:
        mx = cx + cw / 2
        els.append(
            f'  <line x1="{mx:.1f}" y1="{b2_y + b2_h + 2}" x2="{mx:.1f}" y2="{b3_y - 2}" '
            'stroke="#0d9488" stroke-width="1.8" marker-end="url(#arrow-teal)" marker-start="url(#arrow-amber)"/>'
        )
    els.extend(_pill(W / 2 - 134, b2_y + b2_h + 8, 268, 22, "实现载体 ↕ 读写同步、鉴权执行与事件采集", fill="#ffffff", stroke="#5eead4", text_fill="#0f766e", size=10.5))

    impl_cards = [
        (
            "Raft 协作服务",
            "Workspace / Group → Channel",
            [
                ("独占 Server", "每个 Run 绑定独立逻辑空间"),
                ("Raft Channel", "承载 Workspace 与 Group 频道"),
                ("原生看板同步", "todo / in_progress / done 镜像"),
                ("写序冲突检测", "seq 冲突拦截并返回 send_held"),
                ("凭据隔离", "Agent 仅经 tools.sock 间接发信"),
            ],
        ),
        (
            "隔离 dsh 运行时与会话",
            "Task / 经历 → Thread & Session",
            [
                ("Raft Thread", "单任务隔离讨论，沿用父权限"),
                ("dsh Session", "按 Agent×Target 续接 / 重建"),
                ("多维游标", "seen · tool_seen · board_seen"),
                ("切片与归因", "100 KB 预算 · SHA-256 清单"),
                ("OS 进程沙箱", "独立账号 · TMPDIR · 禁外网"),
            ],
        ),
        (
            "分层存储与受控世界库",
            "Resource / World → ACL & 0700",
            [
                ("共享读写目录", "public · groups · channels"),
                ("个人只读源", "sources/<aid>/ (Linux ACL)"),
                ("受控世界库", "world/handler.py + *.sqlite (0700)"),
                ("事件载荷暂存", ".scheduled_events/ (0700)"),
                ("模板隐藏保护", "hidden_roots 探针防越权读取"),
            ],
        ),
        (
            "状态持久化与轨迹系统",
            "沉淀 → State · Report · Viewer",
            [
                ("原子状态库", "state.json（文件锁 + fsync）"),
                ("规范事件流", "events.jsonl · controller.events"),
                ("世界调用埋点", "world.tool_called（读/写/拒绝）"),
                ("离线报告", "maslab report 生成 report.md"),
                ("轨迹查看器", "maslab trace/view → merged.json"),
            ],
        ),
    ]
    for (cx, cw), (title, mapping_badge, bullets) in zip(cols, impl_cards):
        cy, ch = b3_y + 46, 246
        els.append(f'  <rect x="{cx}" y="{cy}" width="{cw}" height="{ch}" rx="10" fill="#ffffff" stroke="#99f6e4" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="{cx}" y="{cy}" width="{cw}" height="5" rx="3" fill="#0d9488"/>')
        els.append(_text(cx + 14, cy + 26, title, size=14, weight="700", fill="#134e4a"))
        els.extend(_pill(cx + 14, cy + 36, cw - 28, 22, mapping_badge, fill="#f0fdfa", stroke="#99f6e4", text_fill="#0f766e", size=10.5, mono=True))
        els.extend(_bullet_lines(cx + 14, cy + 82, bullets, line_gap=29, dot_fill="#0d9488", size=11.5))

    els.append(_text(36, 826, "注：代码与配置字段（scenario.json 的 channels、runs/<Run>/channels/）沿用实现层命名；概念建模中将其统一称为 Workspace（由 Raft Channel 实现）。", size=11, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


def build_environment_objects() -> str:
    W, H = 1440, 770
    els = _svg_open(W, H, "实验环境（Environment）：三大可交互语义对象模块")

    # Header
    els.append(_text(36, 40, "实验环境（Environment）：可交互的语义对象与三大核心模块", size=20, weight="700", fill="#0f172a"))
    els.append(_text(36, 63, "每个独立 Run 构成一个封闭可交互环境，由“上下文、任务与经历”“文件数据与交互接口”“团队与 Agent 交互”三大模块耦合而成", size=12, fill="#475569"))

    # Outer Environment container
    env_x, env_y, env_w, env_h = 28, 82, 1384, 658
    els.append(f'  <rect x="{env_x}" y="{env_y}" width="{env_w}" height="{env_h}" rx="16" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.5"/>')
    els.extend(_pill(env_x + 16, env_y + 12, 246, 24, "Run 环境 · Interactive Environment", fill="#0f172a", stroke="#0f172a", text_fill="#ffffff", size=11))
    els.extend(_pill(env_x + 886, env_y + 12, 150, 24, "抽象层：语义对象", fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=11))
    els.extend(_pill(env_x + 1046, env_y + 12, 152, 24, "实现层：运行载体", fill="#f0fdfa", stroke="#5eead4", text_fill="#115e59", size=11))
    els.extend(_pill(env_x + 1208, env_y + 12, 160, 24, "协议与平台硬约束", fill="#fffbeb", stroke="#fcd34d", text_fill="#92400e", size=11))

    # Three wide pillar columns (432px each, 26px gutter)
    pillars = [
        (46, 432, "#eef2ff", "#818cf8", "#4f46e5", "#312e81", "模块一", "上下文、任务与经历", "Context · Tasks · Experience"),
        (504, 432, "#ecfdf5", "#34d399", "#059669", "#064e3b", "模块二", "文件数据与交互接口", "Files · World Data · Interfaces"),
        (962, 432, "#f0f9ff", "#38bdf8", "#0284c7", "#0c4a6e", "模块三", "团队与 Agent 交互", "Team · Workspace · Agents"),
    ]
    py, ph = 132, 464

    for px, pw, bg, border, accent, title_fg, tag, title, sub in pillars:
        els.append(f'  <rect x="{px}" y="{py}" width="{pw}" height="{ph}" rx="12" fill="{bg}" stroke="{border}" stroke-width="1.4"/>')
        els.extend(_pill(px + 14, py + 14, 62, 22, tag, fill=accent, stroke=accent, text_fill="#ffffff", size=11))
        els.append(_text(px + 86, py + 30, title, size=15, weight="700", fill=title_fg))
        els.append(_text(px + 14, py + 52, sub, size=10.5, weight="600", fill=accent, mono=True))

    def _subcard(
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        badge: str,
        badge_kind: str,
        bullets: list[tuple[str, str]],
        dot: str,
    ) -> None:
        els.append(f'  <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" fill="#ffffff" stroke="#e2e8f0" filter="url(#card-shadow)"/>')
        els.append(_text(x + 14, y + 24, title, size=13, weight="700", fill="#0f172a"))
        if badge_kind == "abstract":
            bf, bs, bt = "#eef2ff", "#c7d2fe", "#3730a3"
        elif badge_kind == "impl":
            bf, bs, bt = "#f0fdfa", "#99f6e4", "#115e59"
        else:
            bf, bs, bt = "#fffbeb", "#fcd34d", "#92400e"
        bw = max(78.0, _visual_width(badge, 10.0) + 22.0)
        els.extend(_pill(x + w - bw - 12, y + 9, bw, 21, badge, fill=bf, stroke=bs, text_fill=bt, size=10))
        els.extend(_bullet_lines(x + 14, y + 48, bullets, line_gap=23, dot_fill=dot, size=11.5))

    cw = 404

    # --- Pillar 1: 上下文、任务与经历 ---
    p1x = 60
    _subcard(
        p1x, 198, cw, 118,
        "任务（Task）与子讨论", "Task → Thread", "abstract",
        [
            ("状态机", "open → claimed → done + 委托回执"),
            ("实现载体", "Raft Thread + 原生看板双向同步"),
            ("作用域", "沿用父 Workspace 成员权限与文件"),
        ],
        "#4f46e5",
    )
    _subcard(
        p1x, 326, cw, 96,
        "定时外部事件（Scheduled Event）", "活跃时钟驱动", "abstract",
        [
            ("触发载体", "按 at_seconds 投递文件 / world_calls"),
            ("通知方式", "向目标空间发布 task_create 或 send"),
        ],
        "#4f46e5",
    )
    _subcard(
        p1x, 432, cw, 148,
        "上下文装配与个体经历", "dsh Session", "impl",
        [
            ("独立游标", "seen / tool_seen / board_seen / recheck"),
            ("私有经历", "Session 按 Agent×Target 续接与重建"),
            ("增量策略", "首轮全量 + 续轮增量（100 KB 预算）"),
            ("因果归因", "记录提交片段 SHA-256 与资源清单"),
        ],
        "#0d9488",
    )

    # --- Pillar 2: 文件数据与交互接口 ---
    p2x = 518
    _subcard(
        p2x, 198, cw, 118,
        "分层文件资源（Resource）", "ACL 权限边界", "abstract",
        [
            ("共享读写", "public/ · groups/ · channels/ (02770)"),
            ("私有只读", "sources/<Agent>/（仅本人只读）"),
            ("隔离防漏", "scripts / reports / eval 禁越权读取"),
        ],
        "#059669",
    )
    _subcard(
        p2x, 326, cw, 118,
        "受控可写世界（Writable World）", "0700 真相源", "abstract",
        [
            ("控制器独占", "world/*.sqlite 严禁 Agent 裸改"),
            ("领域网关", "world/handler.py 校验 RBAC 与不变量"),
            ("乐观并发", "expected_rev 版本锁 + 实时审计流"),
        ],
        "#059669",
    )
    _subcard(
        p2x, 454, cw, 126,
        "统一工具交互接口（tools.sock）", "SO_PEERCRED", "protocol",
        [
            ("进程鉴权", "内核读取调用者 UID，严禁自报身份"),
            ("协作协议", "channels / read / send / list / claim / create"),
            ("世界协议", "world help 自发现 + world <op> --params"),
        ],
        "#d97706",
    )

    # --- Pillar 3: 团队与 Agent 交互 ---
    p3x = 976
    _subcard(
        p3x, 198, cw, 118,
        "团队与工作空间", "Workspace → Channel", "abstract",
        [
            ("Group", "角色组织边界，成员变动自动同步权限"),
            ("Workspace", "工作环境抽象（由 Raft Channel 实现）"),
            ("空间要素", "融合讨论流、共享文件与任务公告栏"),
        ],
        "#0284c7",
    )
    _subcard(
        p3x, 326, cw, 118,
        "多 Agent 协同与并发模型", "并行 / 串行调度", "impl",
        [
            ("执行并发", "跨 Agent 并行 · 同 Agent 严格串行"),
            ("调度优先", "活跃 Thread > 普通 Channel > Held 复核"),
            ("显式协同", "@handle 提及 · 跨空间通知 · 委托回执"),
        ],
        "#0284c7",
    )
    _subcard(
        p3x, 454, cw, 126,
        "看板竞争与冲突控制规则", "平台硬约束", "protocol",
        [
            ("单次限领", "一次 CLAIM_CHECK 最多领取 1 个任务"),
            ("积压续领", "complete 后同频道 board_recheck_rev 唤醒"),
            ("写序冲突", "并发发言触发 send_held 有界复核（≤2）"),
        ],
        "#d97706",
    )

    # Subtle cross-pillar bidirectional connectors
    for y_arr in (256, 384, 514):
        els.append(
            f'  <line x1="480" y1="{y_arr}" x2="502" y2="{y_arr}" '
            'stroke="#94a3b8" stroke-width="1.6" marker-end="url(#arrow-slate)" marker-start="url(#arrow-slate)"/>'
        )
        els.append(
            f'  <line x1="938" y1="{y_arr}" x2="960" y2="{y_arr}" '
            'stroke="#94a3b8" stroke-width="1.6" marker-end="url(#arrow-slate)" marker-start="url(#arrow-slate)"/>'
        )

    # Bottom execution loop strip tying all 3 modules together
    loop_x, loop_y, loop_w, loop_h = 46, 616, 1348, 106
    els.append(f'  <rect x="{loop_x}" y="{loop_y}" width="{loop_w}" height="{loop_h}" rx="12" fill="#ffffff" stroke="#cbd5e1"/>')
    els.append(_text(loop_x + 16, loop_y + 24, "三模块闭环交互流（单次任务推进周期）", size=12.5, weight="700", fill="#0f172a"))
    els.append(_text(loop_x + 276, loop_y + 24, "外部刺激 → 队列领取 → 上下文装配 → 工具读写 → 协作交付与收敛", size=11.5, fill="#64748b"))

    steps = [
        ("1. 事件 / 工单到达", "定时事件注入 Workspace", "#eef2ff", "#818cf8", "#312e81"),
        ("2. CLAIM_CHECK 领取", "单轮限领 1 单 · 唤醒 Thread", "#f0f9ff", "#38bdf8", "#0c4a6e"),
        ("3. 上下文与经历装配", "游标切片 + 续接 Session", "#eef2ff", "#818cf8", "#312e81"),
        ("4. 文件与世界工具操作", "tools.sock 读写 ACL / world", "#ecfdf5", "#34d399", "#064e3b"),
        ("5. 协作交付与自动续领", "send / complete → 积压重检", "#fffbeb", "#f59e0b", "#78350f"),
    ]
    sw, sh, gap = 246, 56, 21.5
    sx0 = loop_x + 16
    sy0 = loop_y + 38
    for idx, (st_title, st_desc, sf, ss, st_fg) in enumerate(steps):
        sx = sx0 + idx * (sw + gap)
        els.append(f'  <rect x="{sx:.1f}" y="{sy0}" width="{sw}" height="{sh}" rx="8" fill="{sf}" stroke="{ss}"/>')
        els.append(_text(sx + sw / 2, sy0 + 23, st_title, size=12, weight="700", fill=st_fg, anchor="middle"))
        els.append(_text(sx + sw / 2, sy0 + 42, st_desc, size=11, fill="#475569", anchor="middle"))
        if idx < len(steps) - 1:
            ax1 = sx + sw + 2
            ax2 = sx + sw + gap - 3
            ay = sy0 + sh / 2
            els.append(f'  <line x1="{ax1:.1f}" y1="{ay:.1f}" x2="{ax2:.1f}" y2="{ay:.1f}" stroke="#64748b" stroke-width="1.6" marker-end="url(#arrow-slate)"/>')

    els.append(_text(36, 756, "抽象层概念（Group · Workspace · Task · Resource · Writable World）定义“环境是什么”；实现层载体（Channel · Thread · Session · tools.sock）负责“如何安全运行”。", size=11, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


def build_scenario_openlibrary_env() -> str:
    W, H = 1440, 886
    els = _svg_open(W, H, "openlibrary_sampled 环境结构：5 角色分工、权限范围与可交互资源")

    # Header
    els.append(_text(36, 40, "openlibrary_sampled 环境结构：角色分工、权限范围与可交互资源", size=20, weight="700", fill="#0f172a"))
    els.append(_text(36, 63, "将真实 Open Library 社区的 5 类岗位分工、分层目录边界与动作级 RBAC 忠实投影至 Context-server 环境（Environment）", size=12, fill="#475569"))
    els.extend(_pill(1018, 22, 118, 24, "5 角色分工", fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=11))
    els.extend(_pill(1146, 22, 126, 24, "空间与 RBAC 矩阵", fill="#fffbeb", stroke="#fcd34d", text_fill="#92400e", size=11))
    els.extend(_pill(1282, 22, 122, 24, "环境可交互资源", fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=11))

    # =========================================================================
    # BAND 1: 5 ROLES & REAL-WORLD COMMUNITY MAPPING
    # =========================================================================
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

    # =========================================================================
    # BAND 2: ACCESS & ACTION-LEVEL RBAC MATRICES
    # =========================================================================
    b2_x, b2_y, b2_w, b2_h = 32, 368, 1376, 256
    els.append(f'  <rect x="{b2_x}" y="{b2_y}" width="{b2_w}" height="{b2_h}" rx="14" fill="#fffbeb" stroke="#fcd34d" stroke-width="1.4"/>')
    els.extend(_pill(b2_x + 16, b2_y + 12, 312, 24, "二、双重权限边界：空间/目录可见性 × 世界库 RBAC", fill="#d97706", stroke="#d97706", text_fill="#ffffff", size=11))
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

        # Table header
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

        # Table rows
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
                elif val == "只读":
                    els.extend(_pill(mid - 22, ry + 4, 44, 19, val, fill="#f0f9ff", stroke="#7dd3fc", text_fill="#075985", size=10))
                elif val == "本人":
                    els.extend(_pill(mid - 22, ry + 4, 44, 19, val, fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=10))
                else:
                    els.append(_text(mid, ry + 17.5, "—", size=11, fill="#cbd5e1", anchor="middle"))
                cx += cw

    # Left Matrix: Workspace & Group Scope Visibility
    _draw_matrix(
        48, b2_y + 46, 676, 196,
        "Workspace / Group 访问范围（实现层 Raft Channel + ACL）",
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

    # Right Matrix: Writable World Action-level RBAC
    _draw_matrix(
        742, b2_y + 46, 650, 196,
        "受控世界库动作级 RBAC（world/handler.py 硬拦截）",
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

    # =========================================================================
    # BAND 3: INTERACTIVE ENVIRONMENT RESOURCES
    # =========================================================================
    b3_x, b3_y, b3_w, b3_h = 32, 642, 1376, 212
    els.append(f'  <rect x="{b3_x}" y="{b3_y}" width="{b3_w}" height="{b3_h}" rx="14" fill="#ecfdf5" stroke="#6ee7b7" stroke-width="1.4"/>')
    els.extend(_pill(b3_x + 16, b3_y + 12, 260, 24, "三、环境中的可交互资源与硬护栏", fill="#059669", stroke="#059669", text_fill="#ffffff", size=11))
    els.append(_text(b3_x + 290, b3_y + 28, "取消静态副本，一切书目读写归口单一 SQLite 真相源；分层文件与定时载荷各司其职", size=12, fill="#065f46"))

    res_cards = [
        (
            48, 434, "分层共享与交付文件（Resource）", "ACL 目录读写", "#0284c7",
            [
                ("公共规范", "public/cataloging-guidelines.md（全员可读）"),
                ("定时事件文档", "T+45/90/135s 投递至对应 Workspace 目录"),
                ("社区交付", "openlibrary-general/output/community_triage_log.md"),
                ("馆员/工程交付", "librarians · super_librarians · data_eng output/"),
            ],
        ),
        (
            504, 434, "个人只读源与隔离数据（Isolation）", "0700 / ACL 隔离", "#4f46e5",
            [
                ("不对称一线线索", "Contributor 独有实体书全名与 2020 版权页线索"),
                ("岗位 SOP 笔记", "LIT / SuperLib / ImportOp / Maintainer 各自只读"),
                ("事件载荷暂存", ".scheduled_events/ (0700) 按时钟精准投递"),
                ("防剧透保护", "scripts/ · reports/ · tests/ 经 hidden_roots 隔离"),
            ],
        ),
        (
            960, 432, "受控可写书目世界（Writable World）", "0700 单一真相源", "#059669",
            [
                ("5 张真相表", "authors · works · editions(source_records) · redirects · rc"),
                ("初始 + 增量规模", "T=0 共 76 实体（6 实体 ?v=rev-1 回滚）+ T+180s 43 实体"),
                ("并发与校验护栏", "expected_rev 乐观锁 · 拦截空/占位标题与 2098 年"),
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

    els.append(_text(36, 872, "注：左侧空间矩阵中的 general / imports / dev 属于抽象层 Workspace，librarians / super_lib / data_eng 属于 Group，实现层均由 Raft Channel 承载。", size=11, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


def build_scenario_openlibrary_workflow() -> str:
    W, H = 1440, 916
    els = _svg_open(W, H, "openlibrary_sampled 协作流程：6 条真实工单流与跨角色闭环")

    # Header
    els.append(_text(36, 40, "openlibrary_sampled 协作流程：5 角色联动与 6 条实时工单闭环", size=20, weight="700", fill="#0f172a"))
    els.append(_text(36, 63, "线性时间压缩（约 1733x）将 ~65h 真实社区事件映射至 T+0s ~ T+180s，驱动跨 Workspace 升级、强因果门禁与改后闭环验收", size=12, fill="#475569"))

    # Role color legend pills at top right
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

    # =========================================================================
    # TIMELINE HEADER STRIP
    # =========================================================================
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
    els.append(_text(1252, th_y + 32, "单轮限领 1 单 · 积压续领", size=11, weight="600", fill="#475569"))

    # =========================================================================
    # 6 COLLABORATION WORKFLOW LANES
    # =========================================================================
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
            "流 2 · T+0s", "librarians (Group)", "重复作者合并（OL11447138A）", "#4f46e5",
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
                ("Maintainer", "验证网关护栏", "核查空/占位标题拦截规则", "确认表结构与写入路径"),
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
            "流 6 · T+180s", "librarians (Group)", "Wave-2 实时变更流增量巡检", "#d97706",
            [
                ("System", "定时系统写库", "world_calls ingest_entities", "+43 实体 & +12 变更流"),
                ("LIT", "巡检新增变更", "list_changes 增量排查", "区分常规编辑与 Bot 异常"),
                ("SuperLib", "协同处置异常", "发现异常导入时 @ImportOp", "零误伤正常背景记录"),
                ("System", "全员自然收敛", "任务全 done + 静默 60s", "安全退出并导出轨迹"),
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

        # Left meta column
        els.extend(_pill(46, ly + 12, 86, 20, ltime, fill=lacc, stroke=lacc, text_fill="#ffffff", size=9.5))
        els.extend(_pill(138, ly + 12, 126, 20, lws, fill="#f1f5f9", stroke="#cbd5e1", text_fill="#334155", size=9.2, mono=True))
        els.append(_text(46, ly + 54, ltitle, size=12, weight="700", fill="#0f172a"))
        els.append(_text(46, ly + 78, "入口：Task Thread 独立上下文", size=10.5, fill="#64748b"))

        # Vertical divider
        div_x = 32 + meta_w + 10
        els.append(f'  <line x1="{div_x}" y1="{ly + 10}" x2="{div_x}" y2="{ly + lane_h - 10}" stroke="#e2e8f0" stroke-width="1"/>')

        # 4 step boxes in this lane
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

    # =========================================================================
    # BOTTOM: 4 CROSS-CUTTING COLLABORATION GUARANTEES
    # =========================================================================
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

    els.append(_text(36, 904, "注：每条工单对应独立 Raft Thread 与私有 Session；跨组请求发出后 Agent 主动结束本轮（NO_REPLY），待同事 send 回复后由控制器自动唤醒推进。", size=11, fill="#64748b"))
    els.append("</svg>")
    return "\n".join(els) + "\n"


def build_scenario_tau_retail() -> str:
    W, H = 1440, 846
    els = _svg_open(W, H, "tau_retail_fulfillment 场景全景：原味零售底座、弹性客服池与工单处理流")

    # Header
    els.append(_text(36, 40, "tau_retail_fulfillment 场景全景：原味零售底座、弹性客服池与工单流", size=20, weight="700", fill="#0f172a"))
    els.append(_text(36, 63, "直接基于官方 sierra-research/tau-bench (MIT) 完整零售库与 15 工具 SQLite 网关构建，支持 --num-agents N 弹性扩展同质客服并发值班", size=12, fill="#475569"))
    els.extend(_pill(1042, 22, 112, 24, "环境与客服", fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=11))
    els.extend(_pill(1164, 22, 114, 24, "15 工具世界", fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=11))
    els.extend(_pill(1288, 22, 116, 24, "工单与闭环", fill="#f0f9ff", stroke="#7dd3fc", text_fill="#075985", size=11))

    # =========================================================================
    # BAND 1: WORKSPACE, SCALABLE AGENTS & SAMPLING
    # =========================================================================
    b1_x, b1_y, b1_w, b1_h = 32, 82, 1376, 236
    els.append(f'  <rect x="{b1_x}" y="{b1_y}" width="{b1_w}" height="{b1_h}" rx="14" fill="#f8faff" stroke="#c7d2fe" stroke-width="1.4"/>')
    els.extend(_pill(b1_x + 16, b1_y + 12, 290, 24, "环境对象、弹性客服池与原味采样边界", fill="#4f46e5", stroke="#4f46e5", text_fill="#ffffff", size=11))
    els.append(_text(b1_x + 320, b1_y + 28, "单一共享 Workspace（实现层 Raft Channel #support-desk）+ 可配置 N 名同质客服 + 无捏造无注噪上游数据", size=12, fill="#4338ca"))

    top_cards = [
        (
            48, 432, "工作空间与文件资源", "Workspace → Channel", "#4f46e5",
            [
                ("Workspace", "support-desk（承载工单公告栏与讨论）"),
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
                ("单次限领", "每次 CLAIM_CHECK 最多领取 1 张工单防囤积"),
                ("积压续领", "complete 后同空间 board_recheck_rev 续领"),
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
                ("防剧透隔离", "upstream_retail/ 与 reports/ 严禁 Agent 读取"),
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

    # =========================================================================
    # BAND 2: WRITABLE WORLD (SQLITE + 15 OFFICIAL TOOLS)
    # =========================================================================
    b2_x, b2_y, b2_w, b2_h = 32, 338, 1376, 224
    els.append(f'  <rect x="{b2_x}" y="{b2_y}" width="{b2_w}" height="{b2_h}" rx="14" fill="#ecfdf5" stroke="#6ee7b7" stroke-width="1.4"/>')
    els.extend(_pill(b2_x + 16, b2_y + 12, 326, 24, "受控可写零售世界（Writable World · 0700）", fill="#059669", stroke="#059669", text_fill="#ffffff", size=11))
    els.append(_text(b2_x + 356, b2_y + 28, "独占于 runs/<Run>/world/retail.sqlite，经 tools.sock + world <op> 执行原子事务、乐观锁校验与实时审计", size=12, fill="#065f46"))

    # Left: Full SQLite DB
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

    # Right: Official 15 tools + list_audit_log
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

    # =========================================================================
    # BAND 3: TICKET STREAM & SINGLE-TICKET EXECUTION LOOP
    # =========================================================================
    b3_x, b3_y, b3_w, b3_h = 32, 582, 1376, 232
    els.append(f'  <rect x="{b3_x}" y="{b3_y}" width="{b3_w}" height="{b3_h}" rx="14" fill="#f0f9ff" stroke="#7dd3fc" stroke-width="1.4"/>')
    els.extend(_pill(b3_x + 16, b3_y + 12, 314, 24, "默认工单到达流（seed=158）与单票标准闭环", fill="#0284c7", stroke="#0284c7", text_fill="#ffffff", size=11))
    els.append(_text(b3_x + 344, b3_y + 28, "6 条唯一客户工单覆盖退货、政策拒改（no-op）、改尺码、超预算取消、跨 3 单改换货与越权转人工全谱系", size=12, fill="#075985"))

    # Row 1: 6 sampled tickets timeline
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

    # Row 2: 5-step single-ticket lifecycle
    steps = [
        ("1. 看板限领 1 单", "CLAIM_CHECK → 进入独立 Thread", "#eef2ff", "#818cf8", "#312e81"),
        ("2. 客户身份鉴权", "find_user_id_by_email / name_zip", "#f0f9ff", "#38bdf8", "#0c4a6e"),
        ("3. 查库核对政策", "核验订单状态 · 变体 · 支付资格", "#ecfdf5", "#34d399", "#064e3b"),
        ("4. 受控写库或升级", "原子写库 / 转人工 / 遵规不改", "#fffbeb", "#f59e0b", "#78350f"),
        ("5. 回复、记账与续领", "Thread 回复 + ticket_log + complete", "#f5f3ff", "#a78bfa", "#4c1d95"),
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


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    outputs = [
        ("platform-architecture.svg", build_platform_architecture()),
        ("environment-objects.svg", build_environment_objects()),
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
