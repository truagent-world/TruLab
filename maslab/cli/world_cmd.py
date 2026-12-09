from __future__ import annotations

"""World inspect, scaffold, and handler validation commands."""

import argparse
import json
import sys
from pathlib import Path


def add_world(sub: argparse._SubParsersAction) -> None:
    world = sub.add_parser("world", help="Inspect databases and scaffold or validate world handlers")
    world_actions = world.add_subparsers(dest="world_action", required=True)
    inspect = world_actions.add_parser("inspect", help="Print offline SQLite schema JSON")
    inspect.add_argument("path", type=Path)
    scaffold = world_actions.add_parser("scaffold", help="Generate or sync world/handler.py")
    scaffold.add_argument("scenario_dir", type=Path)
    scaffold.add_argument("--out", default=None, help="Output path, or - to print the source")
    scaffold.add_argument("--sync", action="store_true", help="Refresh only the scenario context block")
    check_handler = world_actions.add_parser("validate-handler", help="Validate world/handler.py for a scenario")
    check_handler.add_argument("scenario_dir", type=Path)
    check_handler.add_argument("--no-smoke", action="store_true", help="Skip the isolated subprocess smoke load")


def handle(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from maslab.protocol.errors import RegistryError
    from maslab.scenario import load_template
    from maslab.world import generate_handler_scaffold, inspect_database

    try:
        if args.world_action == "inspect":
            print(json.dumps(inspect_database(args.path), ensure_ascii=False, indent=2))
            return
        if args.world_action == "scaffold":
            scenario = Path(args.scenario_dir)
            if args.out == "-":
                source, _context_hash = generate_handler_scaffold(scenario)
                sys.stdout.write(source if source.endswith("\n") else source + "\n")
                return
            out_path = Path(args.out) if args.out else scenario / "world" / "handler.py"
            if out_path.is_symlink():
                raise RegistryError("输出路径不能是符号链接")
            existing = None
            if out_path.exists():
                if not args.sync:
                    raise RegistryError(f"拒绝覆盖已存在的 handler: {out_path}（使用 --sync 更新上下文块）")
                if not out_path.is_file():
                    raise RegistryError("输出路径必须是文件")
                existing = out_path.read_text(encoding="utf-8")
            source, context_hash = generate_handler_scaffold(scenario, existing_code=existing)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(source, encoding="utf-8")
            print(f"WROTE {out_path} (context_hash={context_hash})")
            return
        if args.world_action == "validate-handler":
            reports: list = []
            load_template(
                Path(args.scenario_dir),
                handler_report_out=reports,
                run_handler_smoke=not args.no_smoke,
            )
            if not reports:
                raise RegistryError("场景未配置 world.handler")
            print(json.dumps(reports[0], ensure_ascii=False, indent=2))
            return
        parser.error("未知 world 子命令")
    except (RegistryError, OSError, ValueError) as exc:
        parser.error(str(exc))
