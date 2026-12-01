"""Validate and initialize declarative v2 scenario templates."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile

from maslab.app.events import stage_events, validate_events
from maslab.protocol.errors import RegistryError
from maslab.app.runtime_config import RuntimeConfig
from maslab.app.scenario_package import load_manifest, read_input_json, under_operator_home, validate_package
from maslab.protocol.task_machine import TaskStateMachine, validate_selectors, validate_task_machine
from maslab.protocol.task_templates import assignment_action, expand_task, validate_task
from maslab.app.world import WorldGateway, stage_world, validate_world_config


ALLOWED_CONFIG_KEYS = {
    "briefing",
    "groups",
    "agents",
    "channels",
    "tasks",
    "task_templates",
    "task_machine",
    "events",
    "world",
}
WAKE_MODES = {"all", "mention_only", "none"}


def scenario_path(name: str, root: Path = Path("scenarios")) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        raise RegistryError("场景名只允许字母、数字、下划线和短横线")
    path = root / name
    if path.is_symlink() or not path.is_dir() or not (path / "scenario.json").is_file():
        raise RegistryError(f"找不到 v2 场景: {name}")
    if not path.resolve().is_relative_to(root.resolve()):
        raise RegistryError("场景必须位于 scenarios 内")
    return path


def _validate_names(values: list, label: str) -> set[str]:
    if any(not isinstance(n, str) or not n.strip() or n in (".", "..") or "/" in n or "\\" in n or "\0" in n for n in values):
        raise RegistryError(f"{label} 名称不合法")
    if len(set(values)) != len(values):
        raise RegistryError(f"{label} 名称重复")
    return set(values)


def _expand_agents(raw_agents: list[dict], groups: set[str]) -> tuple[list[dict], set[str], set[str]]:
    expanded: list[dict] = []
    raw_names: set[str] = set()
    for item in raw_agents:
        if not isinstance(item, dict) or set(item) - {"name", "role", "groups", "count"}:
            raise RegistryError("Agent 字段不合法")
        base_name = item.get("name")
        if not isinstance(base_name, str) or not base_name.strip():
            raise RegistryError("Agent 名称不能为空")
        if base_name in raw_names:
            raise RegistryError(f"Agent 名称重复: {base_name}")
        raw_names.add(base_name)
        memberships = item.get("groups", [])
        role = item.get("role", "")
        if not isinstance(role, str) or not isinstance(memberships, list):
            raise RegistryError("Agent role/groups 类型错误")
        if not _validate_names(memberships, "Agent groups") <= groups:
            raise RegistryError("Agent 引用了不存在的 Group")
        count = item.get("count")
        if count is None:
            expanded.append(
                {
                    "name": base_name,
                    "base_name": base_name,
                    "role": role,
                    "groups": list(memberships),
                }
            )
        else:
            if type(count) is not int or count < 1 or count > 50:
                raise RegistryError("Agent count 必须是 1–50 的正整数")
            for idx in range(1, count + 1):
                inst = f"{base_name}_{idx}"
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", inst):
                    raise RegistryError(f"展开后的 Agent 名称过长或不合法: {inst}")
                expanded.append(
                    {
                        "name": inst,
                        "base_name": base_name,
                        "role": role,
                        "groups": list(memberships),
                    }
                )
    if len(expanded) > 50:
        raise RegistryError("展开后的 Agent 总数不能超过 50")
    agent_names = _validate_names([a["name"] for a in expanded], "Agent")
    return expanded, agent_names, raw_names


def _with_tasks_file(config: dict, source: Path) -> dict:
    overlay = read_input_json(source, "tasks-file", private_outside_home=True)
    if not isinstance(overlay, dict) or overlay.keys() - {"mode", "tasks", "events"}:
        raise RegistryError("tasks-file 仅支持 mode、tasks、events")
    mode = overlay.get("mode", "append")
    if mode not in ("append", "replace") or not overlay.keys() & {"tasks", "events"}:
        raise RegistryError("tasks-file 需要 tasks 或 events，mode 仅支持 append 或 replace")
    result = dict(config)
    for key in ("tasks", "events"):
        if key in overlay:
            if not isinstance(overlay[key], list):
                raise RegistryError(f"tasks-file {key} 必须是列表")
            result[key] = overlay[key] if mode == "replace" else config.get(key, []) + overlay[key]
    if len(result.get("tasks", [])) > 256:
        raise RegistryError("本次 Run 的初始任务超过 256 项")
    return result


def load_scenario(template: Path, *, tasks_file: Path | None = None) -> tuple[dict, str]:
    config, fingerprint, _ = load_template(template, tasks_file=tasks_file)
    return config, fingerprint


def load_template(template: Path, *, tasks_file: Path | None = None) -> tuple[dict, str, dict]:
    """Load and validate a v2 declarative scenario package."""
    template = Path(template)
    for entry in [template, *template.rglob("*")]:
        if entry.is_symlink():
            raise RegistryError(f"场景模板不允许符号链接: {entry.name}")
    manifest = validate_package(template)
    config = manifest["config"]
    if tasks_file is not None:
        tasks_file = Path(tasks_file)
        config = _with_tasks_file(config, tasks_file)
    if not isinstance(config, dict) or set(config) - ALLOWED_CONFIG_KEYS:
        raise RegistryError("SCENARIO 字段不合法")
    if "briefing" in config and not isinstance(config["briefing"], str):
        raise RegistryError("briefing 必须是字符串")
    for key in ("groups", "agents", "channels", "tasks", "events"):
        if not isinstance(config.get(key, []), list):
            raise RegistryError(f"{key} 必须是列表")

    groups = _validate_names(config.get("groups", []), "Group")
    expanded_agents, agent_names, raw_agent_names = _expand_agents(config.get("agents", []), groups)
    norm_world = validate_world_config(config.get("world"), template, groups=groups, agent_names=agent_names)

    channels = config.get("channels", [])
    for ch in channels:
        if not isinstance(ch, dict) or set(ch) - {"name", "groups", "agents", "wake_mode"}:
            raise RegistryError("Channel 字段不合法")
    channel_names = _validate_names([c.get("name") for c in channels], "Channel")
    for ch in channels:
        ch_groups = ch.get("groups", [])
        ch_agents = ch.get("agents", [])
        wake_mode = ch.get("wake_mode", "all")
        if not isinstance(ch_groups, list) or not _validate_names(ch_groups, "Channel groups") <= groups:
            raise RegistryError("Channel 引用了不存在的 Group")
        if not isinstance(ch_agents, list) or not _validate_names(ch_agents, "Channel agents") <= agent_names:
            raise RegistryError("Channel 引用了不存在的 Agent")
        if wake_mode not in WAKE_MODES:
            raise RegistryError(f"Channel wake_mode 仅支持 {sorted(WAKE_MODES)}")

    norm_tm = validate_task_machine(
        config.get("task_machine"),
        groups=groups,
        agent_names=agent_names,
        has_world=bool(config.get("world")),
    )

    templates = config.get("task_templates", {})
    for name, definition in templates.items():
        if "channel" in definition:
            channel = definition["channel"]
            if not isinstance(channel, str) or channel not in channel_names:
                raise RegistryError(f"Task 模板 {name} 引用了未知 Channel")
        validate_selectors(definition.get("eligible"), groups=groups,
                           agent_names=agent_names, label=f"Task 模板 {name} eligible")
    tasks = [expand_task(task, templates) for task in config.get("tasks", [])]
    for task in tasks:
        validate_task(task, groups=groups, channel_names=channel_names, agent_names=agent_names)

    if (template / "groups").exists():
        raise RegistryError("v2 场景已移除 groups/ 目录，请将共享文件放入 channels/<name>/")
    for bucket, allowed in [("channels", channel_names), ("sources", agent_names | raw_agent_names)]:
        folder = template / bucket
        if folder.exists():
            if not folder.is_dir():
                raise RegistryError(f"{bucket} 必须是目录")
            for entry in folder.iterdir():
                if not entry.is_dir() or entry.name not in allowed:
                    raise RegistryError(f"未知的资料范围目录: {bucket}/{entry.name}")
    if (template / "public").exists() and not (template / "public").is_dir():
        raise RegistryError("public 必须是目录")
    if (template / "events").exists() and not (template / "events").is_dir():
        raise RegistryError("events 必须是目录")

    events = validate_events(
        config.get("events", []),
        template,
        groups=groups,
        channel_names=channel_names,
        agent_names=agent_names,
        task_states=set(norm_tm["states"]),
        package_limits=True,
        has_world=bool(config.get("world")),
        message_max_bytes=RuntimeConfig().message_max_bytes,
        task_templates=templates,
    )
    channel_specs = {channel["name"]: channel for channel in channels}
    actors = {agent["name"]: {"name": agent["name"], "group_names": agent["groups"]} for agent in expanded_agents}
    fsm = TaskStateMachine(norm_tm)
    event_tasks = [a for event in events for a in event["actions"] if a["type"] == "task_create"]
    for task in [*tasks, *event_tasks]:
        if task.get("assignee") is not None:
            actor = actors[task["assignee"]]
            channel = channel_specs[task["channel"]]
            via_group = set(actor["group_names"]).intersection(channel.get("groups", []))
            if actor["name"] not in channel.get("agents", []) and not via_group:
                raise RegistryError("Task assignee 必须是目标 Channel 的成员")
            assignment_action(fsm, actor, {**task, "status": fsm.initial})

    fingerprint = sha256(json.dumps(config, ensure_ascii=False, sort_keys=True).encode())
    for file in sorted(template.rglob("*")):
        if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc" and file.name != ".DS_Store":
            fingerprint.update(str(file.relative_to(template)).encode())
            with file.open("rb") as reader:
                for block in iter(lambda: reader.read(1024 * 1024), b""):
                    fingerprint.update(block)

    normalized_config = {
        **config,
        "tasks": tasks,
        "events": events,
        "expanded_agents": expanded_agents,
        "task_machine": norm_tm,
    }
    if norm_world is not None:
        normalized_config["world"] = norm_world
    if tasks_file is not None:
        # Protect the external original under the same OS-UID check as hidden package files.
        normalized_config["_tasks_file_path"] = str(tasks_file.absolute())
    return normalized_config, fingerprint.hexdigest(), manifest


def check_binding(state: dict, name: str) -> None:
    if state.get("scenario") not in (None, name):
        raise RegistryError("Run 已绑定其他场景，拒绝恢复或覆盖")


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


def _ensure_output_dirs(outputs: list[dict], env, channels: dict[str, str], run_root: Path) -> None:
    """Create declared scenario ``outputs`` directories under ``public/`` or ``channels/<cid>/``."""
    run_root = run_root.resolve()

    def check(path: Path) -> None:
        if not path.resolve().is_relative_to(run_root):
            raise RegistryError("模板目标越出 Run 目录")
        for part in [path, *path.parents]:
            if part == run_root:
                break
            if part.is_symlink():
                raise RegistryError("模板目标不允许符号链接")

    for item in outputs:
        parts = PurePosixPath(item["path"]).parts
        if parts[0] == "public":
            current = env.data_root / "public"
            rel_parts = parts[1:]
        elif parts[0] == "channels":
            current = env.paths(channels[parts[1]]).channel_dir
            rel_parts = parts[2:]
        else:
            continue
        check(current)
        if not current.exists():
            current.mkdir(parents=True, exist_ok=True)
            current.chmod(0o2770)
        for seg in rel_parts:
            current = current / seg
            check(current)
            if not current.exists():
                current.mkdir()
                current.chmod(0o2770)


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
    _ensure_output_dirs(load_manifest(template)["outputs"], controller.env, channels, controller.registry.directory)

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
