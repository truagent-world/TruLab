"""Initialize a Run from a validated v2 scenario package."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile

from maslab.platform.core.events_engine import stage_events
from maslab.platform.core.package_io import read_input_json, under_operator_home
from maslab.platform.core.runtime_config import RuntimeConfig
from maslab.platform.tools.world_gateway import WorldGateway, stage_world
from maslab.protocol.errors import RegistryError
# The legacy app.scenario module also exposes these validation entry points.
from maslab.protocol.event_schema import validate_events
from maslab.protocol.scenario_package import validate_package
from maslab.protocol.scenario_schema import (
    ALLOWED_CONFIG_KEYS,
    WAKE_MODES,
    _expand_agents,
    _validate_names,
    _with_tasks_overlay,
    check_binding,
    load_template as _load_template,
    scenario_path,
)
from maslab.protocol.task_machine import TaskStateMachine, validate_selectors, validate_task_machine
from maslab.protocol.task_templates import assignment_action, expand_task, validate_task
from maslab.protocol.world_schema import validate_world_config


def _with_tasks_file(config: dict, source: Path) -> dict:
    overlay = read_input_json(source, "tasks-file", private_outside_home=True)
    return _with_tasks_overlay(config, overlay)


def load_scenario(template: Path, *, tasks_file: Path | None = None) -> tuple[dict, str]:
    config, fingerprint, _ = load_template(template, tasks_file=tasks_file)
    return config, fingerprint


def load_template(template: Path, *, tasks_file: Path | None = None) -> tuple[dict, str, dict]:
    if tasks_file is None:
        return _load_template(template)
    path = Path(tasks_file)
    overlay = read_input_json(path, "tasks-file", private_outside_home=True)
    config, fingerprint, manifest = _load_template(template, tasks_overlay=overlay)
    # Initialization also checks the external original under the agent's OS UID.
    config["_tasks_file_path"] = str(path.absolute())
    return config, fingerprint, manifest


def _copy_tree(source: Path, destination: Path, run_root: Path, *, personal: bool = False) -> None:
    if not source.exists():
        return
    run_root = run_root.resolve()

    def check(path: Path) -> None:
        if not path.resolve().is_relative_to(run_root):
            raise RegistryError("模板目标越出 Run 目录")
        for part in [path, *path.parents]:
            if part == run_root:
                break
            if part.is_symlink():
                raise RegistryError("模板目标不允许符号链接")

    for file in sorted(source.rglob("*")):
        if file.is_symlink():
            raise RegistryError("模板源不允许符号链接")
        target = destination / file.relative_to(source)
        check(target)
        if file.is_dir():
            if not target.exists():
                target.mkdir(parents=True)
                target.chmod(0o755 if personal else 0o2770)
        elif file.is_file() and not target.exists():
            check(target.parent)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".seed-", dir=target.parent)
            try:
                with os.fdopen(fd, "wb") as output, file.open("rb") as input_file:
                    shutil.copyfileobj(input_file, output)
                    output.flush()
                    os.fsync(output.fileno())
                    os.fchmod(output.fileno(), 0o644 if personal else 0o660)
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    pass
            finally:
                Path(temporary).unlink(missing_ok=True)


def initialize(controller, template: Path, api_key=None, *, prepared=None) -> None:
    template = Path(template)
    state = controller.registry.read()
    check_binding(state, template.name)
    if state.get("scenario_initialized"):
        if prepared is not None and state.get("scenario_fingerprint") != prepared[1]:
            raise RegistryError("已初始化 Run 的任务编排或场景指纹不匹配")
        return
    if not state.get("scenario") and (state["agents"] or state["channels"] or state["groups"]):
        raise RegistryError("只能给空 Run 初始化场景")
    config, fingerprint = prepared or load_scenario(template)
    if state.get("scenario_fingerprint") not in (None, fingerprint):
        raise RegistryError("未完成初始化的场景模板已改变，拒绝混合配置；请恢复模板或使用新 Run")
    if state.get("scenario") and not state.get("scenario_fingerprint"):
        raise RegistryError("旧的未完成初始化没有配置指纹；请保留它并用新 Run 初始化")

    with controller.registry.transaction() as data:
        data["scenario"] = template.name
        data["scenario_fingerprint"] = fingerprint
        data["config"]["briefing"] = config.get("briefing", "")
        data["config"]["task_machine"] = config["task_machine"]

    groups: dict[str, str] = {}
    for name in config.get("groups", []):
        groups[name] = controller.create_group(name)

    agents: dict[str, str] = {}
    source_owners: dict[str, set[str]] = {}
    expanded_agents = config.get("expanded_agents") or config.get("agents", [])
    for item in expanded_agents:
        aname = item["name"]
        base_name = item.get("base_name", aname)
        source_owners[aname] = {aname, base_name}
        aid = next((aid for aid, a in controller.registry.read()["agents"].items() if a["name"] == aname), None)
        agents[aname] = aid or controller.create_agent(aname, item.get("role", ""), api_key=api_key)
        for group in item.get("groups", []):
            controller.join_group(agents[aname], groups[group])

    channels: dict[str, str] = {}
    for item in config.get("channels", []):
        cid = next((cid for cid, c in controller.registry.read()["channels"].items() if c["name"] == item["name"]), None)
        ch_gids = [groups[g] for g in item.get("groups", [])]
        channels[item["name"]] = cid or controller.create_channel(
            item["name"],
            groups=ch_gids,
            wake_mode=item.get("wake_mode", "all"),
        )
        for aname in item.get("agents", []):
            controller.set_member(agents[aname], channels[item["name"]], True)

    directories = {"public": controller.env.data_root / "public"}
    directories.update(
        {f"channels/{item['name']}": controller.env.paths(channels[item["name"]]).channel_dir for item in config.get("channels", [])}
    )
    for source, destination in directories.items():
        _copy_tree(template / source, destination, controller.registry.directory)

    resolved_template = template.resolve()
    allowed_top = {"public", "channels", "sources"}
    hidden_roots = [
        entry
        for entry in sorted(resolved_template.iterdir())
        if entry.name not in allowed_top
        and entry.name not in {"__pycache__", ".DS_Store"}
        and not entry.name.startswith(".")
        and (entry.is_dir() or entry.name == "scenario.json")
    ]
    external = config.get("_tasks_file_path")
    if external and under_operator_home(Path(external)):
        hidden_roots.append(Path(external))
    if (template / "sources").is_dir() or hidden_roots:
        controller.env.check_source_originals(
            template / "sources",
            agents,
            extra_hidden_roots=hidden_roots,
            source_owners=source_owners,
        )

    for item in expanded_agents:
        aname = item["name"]
        base_name = item.get("base_name", aname)
        aid = agents[aname]
        src_specific = template / "sources" / aname
        src_base = template / "sources" / base_name
        source = src_specific if src_specific.is_dir() else src_base
        if source.is_dir():
            destination = controller.env.prepare_sources(aid)
            _copy_tree(source, destination, controller.registry.directory, personal=True)

    if config.get("world"):
        reg_state = controller.registry.read()
        groups_set = {g["name"] for g in reg_state["groups"].values()}
        agents_set = {a["name"] for a in reg_state["agents"].values()}
        staged_world = stage_world(
            template,
            controller.registry.directory,
            config["world"],
            groups=groups_set,
            agent_names=agents_set,
        )
        # Persist the teardown plan before any external resource can be created.
        with controller.registry.transaction() as data:
            data["config"]["world"] = staged_world
        gateway = WorldGateway.from_run(
            controller.registry.directory,
            staged_world,
            runtime=getattr(controller, "runtime", None),
        )
        try:
            gateway.initialize()
        except BaseException:
            gateway.close()
            raise
        controller.world = gateway

    staged_events = stage_events(
        template,
        controller.registry.directory,
        config.get("events", []),
        channels=channels,
        agents=agents,
    )
    if staged_events:
        with controller.registry.transaction() as data:
            data["config"]["events"] = staged_events
            data.setdefault("schedule", {"elapsed_seconds": 0.0, "fired": {}})

    for index, task in enumerate(config.get("tasks", [])):
        request_id = f"scenario-{controller.registry.directory.name}-{index}"
        created = controller.tasks.create(
            channels[task["channel"]],
            task["title"],
            task["instruction"],
            request_id=request_id,
            eligible=task.get("eligible"),
        )
        if task.get("assignee"):
            controller.tasks.assign_created_task(request_id, created, agents[task["assignee"]])

    with controller.registry.transaction() as data:
        data["scenario_initialized"] = True
    controller.current = next(iter(channels.values()), None)
