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


def build_scenario_openlibrary() -> str:
    W, H = 1440, 896
    els = _svg_open(W, H, "openlibrary_sampled 场景全景：环境对象、5 角色分工与协作工作流")

    # Header
    els.append(_text(36, 40, "openlibrary_sampled 场景全景：环境对象、5 角色分工与实时协同流", size=20, weight="700", fill="#0f172a"))
    els.append(_text(36, 63, "真实 Open Library API + GitHub Issues 配套采样（6 实体历史回滚 · 0 悬空引用），基于受控可写 SQLite 书目库的多角色异步协作环境", size=12, fill="#475569"))
    els.extend(_pill(1042, 22, 112, 24, "团队与角色", fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=11))
    els.extend(_pill(1164, 22, 114, 24, "可写世界库", fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=11))
    els.extend(_pill(1288, 22, 116, 24, "模拟工作流", fill="#f0f9ff", stroke="#7dd3fc", text_fill="#075985", size=11))

    # =========================================================================
    # BAND 1: TEAM, WORKSPACES & 5 AGENTS
    # =========================================================================
    b1_x, b1_y, b1_w, b1_h = 32, 82, 1376, 300
    els.append(f'  <rect x="{b1_x}" y="{b1_y}" width="{b1_w}" height="{b1_h}" rx="14" fill="#f8faff" stroke="#c7d2fe" stroke-width="1.4"/>')
    els.extend(_pill(b1_x + 16, b1_y + 12, 286, 24, "团队（Group）、工作空间与 5 角色分工", fill="#4f46e5", stroke="#4f46e5", text_fill="#ffffff", size=11))
    els.append(_text(b1_x + 316, b1_y + 28, "3 个 Workspace（实现层 Raft Channel）+ 3 个 Group（身份频道）+ 5 份岗位只读私有信息源（sources/）", size=12, fill="#4338ca"))

    roles = [
        (
            "Contributor", "社区一线贡献者", "无专属 Group", "#6366f1",
            [
                ("空间", "openlibrary-general"),
                ("私有源", "role_notes.md"),
                ("写权", "world edit_record"),
                ("职责", "一线分诊 #14381 与反馈"),
                ("交付", "community_triage_log.md"),
            ],
        ),
        (
            "LIT", "实习馆员", "Group: librarians", "#4f46e5",
            [
                ("空间", "general · librarians"),
                ("私有源", "lit_checklist.md"),
                ("写权", "edit · relink_edition"),
                ("职责", "查重取证与变更巡检"),
                ("交付", "curation_notes.md"),
            ],
        ),
        (
            "SuperLib", "超级馆员（终审）", "librarians + super_lib", "#7c3aed",
            [
                ("空间", "全 3 Workspace + 2 组"),
                ("私有源", "super_librarian_sop.md"),
                ("写权", "独占 redirect / delete"),
                ("职责", "审核并签发合并重定向"),
                ("交付", "catalog_changelog.md"),
            ],
        ),
        (
            "ImportOp", "数据导入专员", "Group: data_eng", "#0284c7",
            [
                ("空间", "general · imports · dev"),
                ("私有源", "import_ops_notes.md"),
                ("写权", "relink · batch_update"),
                ("职责", "排查 2098 脏年份与批次"),
                ("交付", "import_incident_report"),
            ],
        ),
        (
            "Maintainer", "平台开发者", "Group: data_eng", "#0f766e",
            [
                ("空间", "general · imports · dev"),
                ("私有源", "maintainer_notes.md"),
                ("写权", "edit_record（诊断为主）"),
                ("职责", "排查 #14666 与校验缺陷"),
                ("交付", "schema_fix_proposal.md"),
            ],
        ),
    ]
    rw, rh, rgap = 258, 198, 14
    rx0, ry0 = 48, b1_y + 46
    for idx, (rname, rsub, rgrp, raccent, bullets) in enumerate(roles):
        rx = rx0 + idx * (rw + rgap)
        els.append(f'  <rect x="{rx}" y="{ry0}" width="{rw}" height="{rh}" rx="10" fill="#ffffff" stroke="#c7d2fe" filter="url(#card-shadow)"/>')
        els.append(f'  <rect x="{rx}" y="{ry0}" width="{rw}" height="5" rx="3" fill="{raccent}"/>')
        els.append(_text(rx + 12, ry0 + 25, rname, size=14, weight="700", fill="#0f172a"))
        els.append(_text(rx + rw - 12, ry0 + 24, rsub, size=11, weight="600", fill=raccent, anchor="end"))
        els.extend(_pill(rx + 12, ry0 + 34, rw - 24, 21, rgrp, fill="#eef2ff", stroke="#c7d2fe", text_fill="#3730a3", size=10, mono=True))
        els.extend(_bullet_lines(rx + 12, ry0 + 76, bullets, line_gap=24, dot_fill=raccent, size=11))

    # Workspace & Group strip at bottom of Band 1
    ws_y = b1_y + 256
    els.append(f'  <rect x="48" y="{ws_y}" width="1346" height="32" rx="8" fill="#ffffff" stroke="#c7d2fe"/>')
    els.append(_text(62, ws_y + 20, "协作空间拓扑：", size=11.5, weight="700", fill="#312e81"))
    els.extend(_pill(158, ws_y + 5, 232, 22, "Workspace: openlibrary-general (5人)", fill="#eef2ff", stroke="#a5b4fc", text_fill="#3730a3", size=10))
    els.extend(_pill(400, ws_y + 5, 240, 22, "Workspace: openlibrary-imports (3人)", fill="#f0f9ff", stroke="#7dd3fc", text_fill="#075985", size=10))
    els.extend(_pill(650, ws_y + 5, 216, 22, "Workspace: openlibrary-dev (3人)", fill="#f0fdfa", stroke="#5eead4", text_fill="#115e59", size=10))
    els.extend(_pill(876, ws_y + 5, 294, 22, "Groups: librarians · super_librarians · data_eng", fill="#f5f3ff", stroke="#c4b5fd", text_fill="#5b21b6", size=10))
    els.extend(_pill(1180, ws_y + 5, 202, 22, "实现层载体：Raft Channel", fill="#f0fdfa", stroke="#99f6e4", text_fill="#0f766e", size=10))

    # =========================================================================
    # BAND 2: INTERACTIVE ENVIRONMENT OBJECTS (WRITABLE WORLD & RBAC)
    # =========================================================================
    b2_x, b2_y, b2_w, b2_h = 32, 400, 1376, 218
    els.append(f'  <rect x="{b2_x}" y="{b2_y}" width="{b2_w}" height="{b2_h}" rx="14" fill="#ecfdf5" stroke="#6ee7b7" stroke-width="1.4"/>')
    els.extend(_pill(b2_x + 16, b2_y + 12, 326, 24, "环境核心对象：受控可写书目世界与 RBAC 网关", fill="#059669", stroke="#059669", text_fill="#ffffff", size=11))
    els.append(_text(b2_x + 356, b2_y + 28, "单一真相源独占于 runs/<Run>/world/ (0700)，全员仅通过 tools.sock + world <op> 受控读写，禁止裸文件直改", size=12, fill="#065f46"))

    # Left card: Writable SQLite World
    w1_x, w1_y, w1_w, w1_h = 48, b2_y + 46, 658, 158
    els.append(f'  <rect x="{w1_x}" y="{w1_y}" width="{w1_w}" height="{w1_h}" rx="10" fill="#ffffff" stroke="#a7f3d0" filter="url(#card-shadow)"/>')
    els.append(_text(w1_x + 14, w1_y + 24, "受控可写书目库（Writable World · world/openlibrary.sqlite）", size=13, weight="700", fill="#064e3b"))
    els.extend(_pill(w1_x + w1_w - 118, w1_y + 9, 106, 21, "0700 真相源", fill="#ecfdf5", stroke="#6ee7b7", text_fill="#065f46", size=10))
    els.extend(_bullet_lines(
        w1_x + 14, w1_y + 52,
        [
            ("T=0 初始子图", "30 Authors · 19 Works · 27 Editions（0 悬空引用，含正常背景池）"),
            ("历史现场回滚", "6 个关键实体按 ?v=rev-1 回滚至 Issue/合并发生前状态"),
            ("T+180s 增量注库", "系统 world_calls 原子写入 +43 实体与 +12 条 recentchanges"),
            ("5 张实时真相表", "authors · works · editions(含 source_records) · redirects · recentchanges"),
        ],
        line_gap=25, dot_fill="#059669", size=11.5,
    ))

    # Right card: Action-level RBAC & Domain Guards
    w2_x, w2_y, w2_w, w2_h = 730, b2_y + 46, 664, 158
    els.append(f'  <rect x="{w2_x}" y="{w2_y}" width="{w2_w}" height="{w2_h}" rx="10" fill="#ffffff" stroke="#fcd34d" filter="url(#card-shadow)"/>')
    els.append(_text(w2_x + 14, w2_y + 24, "领域网关动作级 RBAC 与强不变量（world/handler.py）", size=13, weight="700", fill="#78350f"))
    els.extend(_pill(w2_x + w2_w - 134, w2_y + 9, 122, 21, "SO_PEERCRED 鉴权", fill="#fffbeb", stroke="#fcd34d", text_fill="#92400e", size=10))
    els.extend(_bullet_lines(
        w2_x + 14, w2_y + 52,
        [
            ("只读查询（全员）", "query (mode=ro) · get_record · list_changes"),
            ("分级写权（RBAC）", "edit_record(全员) · relink_edition(LIT/Super/Import) · batch_update(Import/Super)"),
            ("高危独占（SuperLib）", "redirect_record · delete_record（普通角色调用直接拒绝）"),
            ("强制护栏不变量", "expected_rev 乐观锁 · 占位标题/2098 校验 · 活跃引用拦截 PRECONDITION_FAILED"),
        ],
        line_gap=25, dot_fill="#d97706", size=11.5,
    ))

    # =========================================================================
    # BAND 3: SIMULATED WORKFLOW & EVENT TIMELINE
    # =========================================================================
    b3_x, b3_y, b3_w, b3_h = 32, 636, 1376, 224
    els.append(f'  <rect x="{b3_x}" y="{b3_y}" width="{b3_w}" height="{b3_h}" rx="14" fill="#f0f9ff" stroke="#7dd3fc" stroke-width="1.4"/>')
    els.extend(_pill(b3_x + 16, b3_y + 12, 294, 24, "场景模拟时间线与跨角色协作工作流", fill="#0284c7", stroke="#0284c7", text_fill="#ffffff", size=11))
    els.append(_text(b3_x + 324, b3_y + 28, "线性时间压缩（约 1733x）将 ~65h 真实事件映射至 T=0s ~ T+180s，驱动 5 角色多粒度异步闭环直至自然收敛", size=12, fill="#075985"))

    stages = [
        (
            "T+0s 开班工单 (2单)", "#4f46e5",
            "Staff Picks & 作者查重",
            [
                ("general", "#14381 由 Contributor 分诊"),
                ("协作", "edit_record / @ImportOp 批改"),
                ("librarians", "LIT 查重 → SuperLib 签发"),
            ],
        ),
        (
            "T+45s ev_issue_14666", "#0f766e",
            "页面无法打开缺陷",
            [
                ("dev", "Maintainer 领取 #14666"),
                ("查库", "核查 OL62720972M 与校验"),
                ("产出", "schema_fix_proposal.md"),
            ],
        ),
        (
            "T+90s ev_feedback", "#6366f1",
            "读者反馈跨组闭环",
            [
                ("general", "Contributor 核查常规缺陷"),
                ("门禁", "先 relink_edition 改挂"),
                ("终审", "再 SuperLib 重定向并回告"),
            ],
        ),
        (
            "T+135s ev_issue_14670", "#0284c7",
            "2098 BWB 脏年份修复",
            [
                ("imports", "ImportOp 查 source_records"),
                ("协同", "核实实体年，冲突项挂起"),
                ("落库", "dry_run → batch_update"),
            ],
        ),
        (
            "T+180s ev_rc_stream", "#d97706",
            "实时变更流增量巡检",
            [
                ("world_calls", "+43 实体 +12 变更写库"),
                ("librarians", "甄别正常编辑 vs 异常导入"),
                ("收敛", "全部 done + 静默 60s 退出"),
            ],
        ),
    ]
    sw, sh, sgap = 254, 162, 19
    sx0, sy0 = 48, b3_y + 46
    for idx, (st_time, st_accent, st_title, bullets) in enumerate(stages):
        sx = sx0 + idx * (sw + sgap)
        els.append(f'  <rect x="{sx}" y="{sy0}" width="{sw}" height="{sh}" rx="10" fill="#ffffff" stroke="#bae6fd" filter="url(#card-shadow)"/>')
        els.extend(_pill(sx + 10, sy0 + 10, sw - 20, 22, st_time, fill=st_accent, stroke=st_accent, text_fill="#ffffff", size=10.5))
        els.append(_text(sx + 12, sy0 + 50, st_title, size=13, weight="700", fill="#0c4a6e"))
        els.extend(_bullet_lines(sx + 12, sy0 + 74, bullets, line_gap=26, dot_fill=st_accent, size=11))
        if idx < len(stages) - 1:
            ax1 = sx + sw + 2
            ax2 = sx + sw + sgap - 3
            ay = sy0 + sh / 2
            els.append(f'  <line x1="{ax1}" y1="{ay:.1f}" x2="{ax2}" y2="{ay:.1f}" stroke="#0284c7" stroke-width="1.8" marker-end="url(#arrow-slate)"/>')

    els.append(_text(36, 882, "公共规范：public/cataloging-guidelines.md（全员可读）；采样脚本与 Ground Truth 报告位于 scripts/ 与 reports/，初始化时通过 hidden_roots 严格隔离。", size=11, fill="#64748b"))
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
        ("scenario-openlibrary.svg", build_scenario_openlibrary()),
        ("scenario-tau-retail.svg", build_scenario_tau_retail()),
    ]
    for name, content in outputs:
        path = OUT_DIR / name
        path.write_text(content, encoding="utf-8")
        print(f"Wrote {path.relative_to(ROOT)} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
