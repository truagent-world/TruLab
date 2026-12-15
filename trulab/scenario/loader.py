from __future__ import annotations

"""Validate, desugar, and initialize declarative v3 scenario templates."""

from hashlib import sha256
import copy
import json
from pathlib import Path
import re

from trulab.protocol.agents import collect_and_expand_agents, normalize_selectors
from trulab.protocol.errors import RegistryError
from trulab.protocol.ir import ADHOC_CHANNEL_MODES, WAKE_MODES, CoreIR
from trulab.protocol.runtime_config import RuntimeConfig
from trulab.protocol.task_machine import validate_task_machine
from trulab.protocol.task_templates import expand_task, task_ref_key, validate_task, validate_template_definitions
from trulab.scenario.package import (
    ALLOWED_CONFIG_KEYS,
    read_input_json,
    under_operator_home,
    validate_package,
)
from trulab.workflow.events import stage_events, validate_events
from trulab.world.gateway import WorldGateway, stage_world, validate_world_config
from trulab.world.tooling.validator import validate_handler_file


_CHANNEL_INPUT = frozenset({"name", "members", "groups", "agents", "wake_mode"})
_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_WRITE_TABLE_KEYS = ("write_by", "insert_by", "update_by", "delete_by")
_WRITE_FILE_KEYS = ("write_by", "append_by", "create_by")
_SKIP_WAKE = frozenset({"assignee", "eligible"})


_REF_PART_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


def parse_scenario_ref(ref: str) -> tuple[str, str | None]:
    """Split ``<scenario>`` or ``<scenario>/<case>`` into a name pair.

    References are catalog addresses, never filesystem paths: slashes are the
    only separator, nested ``<scenario>/<case>/<case>`` references are rejected,
    and each part is restricted to a conservative identifier alphabet.
    """
    if not isinstance(ref, str):
        raise RegistryError("Scenario reference must be a string")
    parts = ref.split("/")
    if len(parts) > 2:
        raise RegistryError("Scenario reference must be <scenario> or <scenario>/<case>; nested cases are not allowed")
    if not parts or any(not _REF_PART_RE.fullmatch(part) for part in parts):
        raise RegistryError(f"Invalid Scenario reference: {ref!r} (only letters, digits, underscores, and hyphens are allowed)")
    return parts[0], (parts[1] if len(parts) == 2 else None)


def scenario_path(name: str, root: Path | None = None) -> Path:
    """Resolve ``<scenario>`` or ``<scenario>/<case>`` inside ``root``.

    Cases live at ``<root>/<scenario>/cases/<case>``. Every resolved component
    must be a real directory (no symlinks) and must stay inside ``root``.
    """
    from trulab.paths import missing_scenarios_guidance, scenarios_root, validate_external_scenarios_dir

    scenario_name, case_name = parse_scenario_ref(name)
    root = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    scenario = root / scenario_name
    target = scenario / "cases" / case_name if case_name is not None else scenario
    components = [scenario]
    if case_name is not None:
        components.extend([scenario / "cases", target])
    if any(component.is_symlink() for component in components):
        raise RegistryError("Scenario path must not be a symbolic link")
    if not scenario.is_dir() or not (scenario / "scenario.json").is_file():
        raise RegistryError(missing_scenarios_guidance(root, ref=scenario_name))
    if case_name is not None and (not target.is_dir() or not (target / "scenario.json").is_file()):
        raise RegistryError(f"v3 Case not found: {scenario_name}/{case_name}")
    if not target.resolve().is_relative_to(root.resolve()):
        raise RegistryError("Scenario must be located inside scenarios")
    return target


def _with_tasks_file(config: dict, source: Path) -> dict:
    overlay = read_input_json(source, "tasks-file", private_outside_home=True)
    if not isinstance(overlay, dict) or set(overlay) - {"mode", "tasks", "events"}:
        raise RegistryError("tasks-file supports only mode, tasks, and events")
    mode = overlay.get("mode", "append")
    if mode not in ("append", "replace") or not set(overlay) & {"tasks", "events"}:
        raise RegistryError("tasks-file requires tasks or events, and mode supports only append or replace")
    result = dict(config)
    for key in ("tasks", "events"):
        if key in overlay:
            if not isinstance(overlay[key], list):
                raise RegistryError(f"tasks-file {key} must be a list")
            result[key] = overlay[key] if mode == "replace" else list(config.get(key, [])) + overlay[key]
    if len(result.get("tasks", [])) > 256:
        raise RegistryError("Initial tasks for this Run exceed the limit of 256")
    return result


def _agent_matches(agent: dict, selectors) -> bool:
    if not selectors:
        return False
    if "*" in selectors:
        return True
    name = agent.get("name")
    groups = set(agent.get("groups") or [])
    for selector in selectors:
        if not isinstance(selector, str):
            continue
        if selector in ("*", "agent:" + str(name)) or selector == name:
            return True
        if selector.startswith("group:") and selector[len("group:"):] in groups:
            return True
        if selector in groups:
            return True
    return False


def _covers_all(members, expanded: list) -> bool:
    names = {agent["name"] for agent in expanded}
    if not names:
        return False
    if "*" in members:
        return True
    resolved = {agent["name"] for agent in expanded if _agent_matches(agent, members)}
    return resolved == names


def _normalize_author_channels(raw, groups: set, agent_names: set) -> list:
    if not isinstance(raw, list):
        raise RegistryError("channels must be a list")
    channels = []
    seen = []
    for item in raw:
        if not isinstance(item, dict) or set(item) - _CHANNEL_INPUT:
            raise RegistryError("Invalid Channel fields")
        name = item.get("name")
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
            raise RegistryError(f"Invalid Channel name: {name!r}")
        if name in seen:
            raise RegistryError(f"Duplicate Channel name: {name}")
        wake_mode = item.get("wake_mode", "all")
        if wake_mode not in WAKE_MODES:
            raise RegistryError(f"Channel wake_mode supports only {sorted(WAKE_MODES)}")
        raw_members = []
        if "members" in item:
            if not isinstance(item["members"], list):
                raise RegistryError(f"Channel {name} members must be a list")
            raw_members.extend(item["members"])
        if "groups" in item:
            if not isinstance(item["groups"], list):
                raise RegistryError(f"Channel {name} groups must be a list")
            raw_members.extend(item["groups"])
        if "agents" in item:
            if not isinstance(item["agents"], list):
                raise RegistryError(f"Channel {name} agents must be a list")
            raw_members.extend(item["agents"])
        if not raw_members:
            raise RegistryError(f"Channel {name} must declare members, groups, or agents")
        members = normalize_selectors(
            raw_members,
            groups=groups,
            agent_names=agent_names,
            allow_wildcard=True,
            label=f"Channel {name} members",
        )
        channels.append({"name": name, "members": members, "wake_mode": wake_mode})
        seen.append(name)
    return channels


def _with_default_channel(channels: list, expanded: list, enabled: bool) -> list:
    """D3.2: multi-agent scenarios gain #general unless the author already covered everyone."""
    if not enabled or len(expanded) < 2:
        return channels
    if any(channel["name"] == "general" or _covers_all(channel["members"], expanded) for channel in channels):
        return channels
    derived = {"name": "general", "members": ["*"], "wake_mode": "all", "derived": True}
    return list(channels) + [derived]


def _iter_world_guards(guard):
    if not isinstance(guard, dict):
        return
    if "all_of" in guard or "any_of" in guard:
        key = "all_of" if "all_of" in guard else "any_of"
        items = guard.get(key) or []
        if isinstance(items, list):
            for item in items:
                yield from _iter_world_guards(item)
        return
    if guard.get("type") == "world":
        yield guard


def _warning(code: str, message: str, context: dict) -> dict:
    return {"code": code, "severity": "warning", "message": message, "context": context}


def _scope_agents(data: dict) -> tuple:
    agents = [agent for agent in (data.get("agents") or []) if isinstance(agent, dict)]
    world = data.get("world") if isinstance(data.get("world"), dict) else {}
    has_handler = bool(world.get("handler"))
    if not has_handler:
        return agents, False
    tasks = data.get("tasks") or []
    if not tasks:
        return agents, True
    selected = []
    seen = set()
    for task in tasks:
        if not isinstance(task, dict):
            continue
        if task.get("assignee"):
            matched = [agent for agent in agents if agent.get("name") == task["assignee"]]
        elif task.get("eligible"):
            matched = [agent for agent in agents if _agent_matches(agent, task.get("eligible"))]
        else:
            matched = []
        for agent in matched:
            if agent.get("name") not in seen:
                seen.add(agent.get("name"))
                selected.append(agent)
    return (selected or agents), True


def _can_mutate(agents: list, selectors_by_key: dict, keys: tuple) -> bool:
    for agent in agents:
        for key in keys:
            if _agent_matches(agent, selectors_by_key.get(key) or []):
                return True
    return False


def _file_policies(files: dict, file_id, collection) -> list:
    items = files.get("items") if isinstance(files.get("items"), dict) else {}
    collections = files.get("collections") if isinstance(files.get("collections"), dict) else {}
    found = []
    concrete = isinstance(file_id, str) and file_id and "$" not in file_id
    if concrete and file_id in items:
        found.append(items[file_id])
    if concrete:
        for spec in collections.values():
            prefix = spec.get("prefix") if isinstance(spec, dict) else ""
            if isinstance(prefix, str) and prefix and (file_id == prefix.rstrip("/") or file_id.startswith(prefix)):
                found.append(spec)
    if isinstance(collection, str) and collection in collections:
        found.append(collections[collection])
    if not found and not concrete:
        found.extend(items.values())
        found.extend(collections.values())
    return [spec for spec in found if isinstance(spec, dict)]


def _deadlock_warnings(data: dict, agents: list, has_handler: bool) -> list:
    machine = data.get("task_machine") if isinstance(data.get("task_machine"), dict) else {}
    transitions = machine.get("transitions") if isinstance(machine.get("transitions"), dict) else {}
    world = data.get("world") if isinstance(data.get("world"), dict) else {}
    database = world.get("database") if isinstance(world.get("database"), dict) else {}
    tables = database.get("tables") if isinstance(database.get("tables"), dict) else {}
    files = world.get("files") if isinstance(world.get("files"), dict) else {}
    warnings = []
    for action, transition in transitions.items():
        if not isinstance(transition, dict):
            continue
        for guard in _iter_world_guards(transition.get("guard")):
            op = guard.get("op")
            params = guard.get("params") if isinstance(guard.get("params"), dict) else {}
            if not isinstance(op, str) or not op:
                continue
            if not (op.startswith("db.") or op.startswith("file.")):
                if has_handler:
                    continue
                warnings.append(_warning(
                    "WORKFLOW_DEADLOCK_RISK",
                    "Task transition %s has world guard %s with no L2 handler; participants cannot satisfy this predicate" % (action, op),
                    {"transition": action, "op": op, "resource": {"kind": "custom", "name": op}},
                ))
                continue
            if op.startswith("db."):
                table = params.get("table")
                policy = tables.get(table) if isinstance(table, str) else None
                if has_handler and isinstance(policy, dict):
                    continue
                if isinstance(policy, dict) and _can_mutate(agents, policy, _WRITE_TABLE_KEYS):
                    continue
                warnings.append(_warning(
                    "WORKFLOW_DEADLOCK_RISK",
                    "Task transition %s has world guard %s referencing table %s that no participant can write" % (action, op, table),
                    {"transition": action, "op": op, "resource": {"kind": "table", "name": table}},
                ))
                continue
            if op.startswith("file."):
                policies = _file_policies(files, params.get("file_id"), params.get("collection"))
                if policies and any(_can_mutate(agents, policy, _WRITE_FILE_KEYS) for policy in policies):
                    continue
                warnings.append(_warning(
                    "WORKFLOW_DEADLOCK_RISK",
                    "Task transition %s has world guard %s referencing a file that no participant can write or create" % (action, op),
                    {
                        "transition": action,
                        "op": op,
                        "resource": {
                            "kind": "file",
                            "name": params.get("file_id") or params.get("collection"),
                        },
                    },
                ))
    return warnings


def _review_selectors(machine: dict) -> tuple:
    states = machine.get("states") if isinstance(machine.get("states"), dict) else {}
    selectors = []
    state_names = []
    for name, state in states.items():
        if not isinstance(state, dict) or state.get("phase") != "active":
            continue
        wake = state.get("wake") or []
        if not isinstance(wake, list):
            continue
        reviewers = [item for item in wake if isinstance(item, str) and item not in _SKIP_WAKE]
        if not reviewers:
            continue
        state_names.append(name)
        for item in reviewers:
            if item not in selectors:
                selectors.append(item)
    return state_names, selectors


def _submit_targets(world: dict) -> list:
    targets = []
    files = world.get("files") if isinstance(world.get("files"), dict) else {}
    collections = files.get("collections") if isinstance(files.get("collections"), dict) else {}
    for col_id, spec in collections.items():
        if not isinstance(spec, dict) or not spec.get("create_by"):
            continue
        targets.append({
            "kind": "collection",
            "name": col_id,
            "read_by": list(spec.get("read_by") or []),
        })
    return targets


def _selector_can_read(selector: str, read_by, agents: list) -> bool:
    if not read_by:
        return False
    if "*" in read_by or selector in read_by:
        return True
    covered = [agent for agent in agents if _agent_matches(agent, [selector])]
    return any(_agent_matches(agent, read_by) for agent in covered)


def _blind_review_warnings(data: dict, agents: list) -> list:
    machine = data.get("task_machine") if isinstance(data.get("task_machine"), dict) else {}
    state_names, reviewers = _review_selectors(machine)
    world = data.get("world") if isinstance(data.get("world"), dict) else {}
    targets = _submit_targets(world)
    if not reviewers or not targets:
        return []
    if any(
        _selector_can_read(selector, target["read_by"], agents)
        for selector in reviewers
        for target in targets
    ):
        return []
    return [_warning(
        "BLIND_REVIEW_RISK",
        "Review states wake reviewers, but none of them are covered by read_by on any submitted artifact or document collection",
        {"states": state_names, "wake": reviewers, "targets": targets},
    )]


def _shared_channels(channels: list, agents: list) -> list:
    shared = []
    for channel in channels:
        if not isinstance(channel, dict) or channel.get("task_id"):
            continue
        members = channel.get("members") or []
        if "*" in members:
            people = list(agents) if len(agents) >= 2 else []
        else:
            people = [agent for agent in agents if _agent_matches(agent, members)]
        if len(people) >= 2:
            shared.append((channel, people))
    return shared


def _private_file_warnings(data: dict, agents: list) -> list:
    world = data.get("world") if isinstance(data.get("world"), dict) else {}
    files = world.get("files") if isinstance(world.get("files"), dict) else {}
    items = files.get("items") if isinstance(files.get("items"), dict) else {}
    channels = data.get("channels") or []
    shared = _shared_channels(channels, agents)
    if not shared:
        return []
    by_agent = {}
    for file_id, spec in items.items():
        if not isinstance(file_id, str) or not file_id.startswith("private/") or not isinstance(spec, dict):
            continue
        read_by = spec.get("read_by") or []
        if "*" in read_by:
            continue
        owners = [agent for agent in agents if _agent_matches(agent, read_by)]
        for agent in owners:
            name = agent.get("name")
            joined = [
                channel.get("name")
                for channel, people in shared
                if any(person.get("name") == name for person in people)
            ]
            if not joined:
                continue
            bucket = by_agent.setdefault(name, {"files": [], "channels": []})
            if file_id not in bucket["files"]:
                bucket["files"].append(file_id)
            for channel_name in joined:
                if channel_name not in bucket["channels"]:
                    bucket["channels"].append(channel_name)
    warnings = []
    for name in sorted(by_agent):
        bucket = by_agent[name]
        warnings.append(_warning(
            "PRIVATE_DOC_IN_SHARED_CHANNEL",
            "Agent %s owns private documents while participating in multi-agent Collaboration Channels; the platform isolates only WorldGateway and does not audit chat paraphrases" % name,
            {"agent": name, "files": bucket["files"], "channels": bucket["channels"]},
        ))
    return warnings


def check_coherence_warnings(ir_dict) -> list:
    """Return D2.5 cross-plane warnings. Warnings never block and never change permissions."""
    if not isinstance(ir_dict, dict):
        raise RegistryError("Core IR must be an object")
    data = copy.deepcopy({key: value for key, value in ir_dict.items() if key != "ir"})
    agents, has_handler = _scope_agents(data)
    warnings = []
    warnings.extend(_deadlock_warnings(data, agents, has_handler))
    warnings.extend(_blind_review_warnings(data, agents))
    warnings.extend(_private_file_warnings(data, agents))
    return warnings


def _fingerprint(ir: CoreIR, template: Path) -> str:
    digest = sha256(json.dumps(ir.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8"))
    for file in sorted(template.rglob("*")):
        rel = file.relative_to(template)
        # Cases are independent packages: adding or editing one must never
        # change the parent scenario fingerprint (or its run binding).
        if rel.parts and rel.parts[0] == "cases":
            continue
        if not file.is_file() or file.is_symlink():
            continue
        if "__pycache__" in rel.parts or file.suffix == ".pyc" or file.name == ".DS_Store":
            continue
        digest.update(rel.as_posix().encode("utf-8"))
        with file.open("rb") as reader:
            for block in iter(lambda: reader.read(1024 * 1024), b""):
                digest.update(block)
    return digest.hexdigest()


def desugar_scenario(
    template: Path,
    *,
    tasks_file=None,
    handler_report_out=None,
    run_handler_smoke: bool = True,
    allow_cases_dir: bool = True,
) -> tuple:
    """Apply the five v3 desugaring rules and return ``(CoreIR, fingerprint, manifest)``.

    ``allow_cases_dir=True`` marks a top-level Scenario: its ``cases/`` subtree
    is catalog data and is skipped while validating and fingerprinting the
    parent. Cases pass ``False`` so nested ``cases/`` is rejected.
    """
    template = Path(template)
    nested_cases = template / "cases"
    if not allow_cases_dir and (nested_cases.exists() or nested_cases.is_symlink()):
        raise RegistryError("Nested cases/ inside a Case is not allowed.")
    for entry in [template, *template.rglob("*")]:
        rel = entry.relative_to(template)
        if allow_cases_dir and rel.parts and rel.parts[0] == "cases":
            continue
        if entry.is_symlink():
            raise RegistryError(f"Scenario template must not contain symbolic links: {entry.name}")
    manifest = validate_package(template, allow_cases_dir=allow_cases_dir)
    config = copy.deepcopy(manifest["config"])
    if tasks_file is not None:
        tasks_file = Path(tasks_file)
        config = _with_tasks_file(config, tasks_file)
    if "groups" in config:
        raise RegistryError(
            "v3 no longer supports config.groups (D3.1); Groups are derived automatically from agents[].groups and homogeneous pools with count > 1"
        )
    if "workflow" in config:
        raise RegistryError("v3 no longer supports config.workflow (D3.3); declare only task_machine")
    if set(config) - ALLOWED_CONFIG_KEYS:
        raise RegistryError("Invalid SCENARIO fields")
    briefing = config.get("briefing", "")
    if not isinstance(briefing, str):
        raise RegistryError("briefing must be a string")
    for key in ("agents", "channels", "tasks", "events"):
        if not isinstance(config.get(key, []), list):
            raise RegistryError(f"{key} must be a list")

    expanded_agents, agent_names, _pool_names, all_groups = collect_and_expand_agents(config.get("agents", []))
    # Pools are already groups, so private/<pool>/ resolves without a separate pool_names argument.
    world_cfg = config.get("world")
    world_root = template / "world"
    if world_cfg is None and ((world_root / "public").exists() or (world_root / "private").exists()):
        world_cfg = {}
    norm_world = validate_world_config(
        world_cfg,
        template,
        groups=all_groups,
        agent_names=agent_names,
    )

    default_channel = config.get("default_channel", True)
    if not isinstance(default_channel, bool):
        raise RegistryError("default_channel must be a boolean")
    adhoc = config.get("adhoc_channels", "off")
    if not isinstance(adhoc, str) or adhoc not in ADHOC_CHANNEL_MODES:
        raise RegistryError("adhoc_channels supports only off, shared_peers, or any")
    channels = _normalize_author_channels(config.get("channels", []), all_groups, agent_names)
    if len(expanded_agents) == 1 and not channels:
        channels = []
    channels = _with_default_channel(channels, expanded_agents, default_channel)
    ir_channels = [
        {"name": channel["name"], "members": list(channel["members"]), "wake_mode": channel["wake_mode"]}
        for channel in channels
    ]

    norm_tm = validate_task_machine(
        config.get("task_machine"),
        groups=all_groups,
        agent_names=agent_names,
        has_world=bool(norm_world),
    )
    templates = config.get("task_templates", {})
    if not isinstance(templates, dict):
        raise RegistryError("config.task_templates must be an object")
    validate_template_definitions(templates, groups=all_groups, agent_names=agent_names)
    tasks = []
    for declaration in config.get("tasks", []):
        task = expand_task(declaration, templates)
        validate_task(
            task,
            groups=all_groups,
            agent_names=agent_names,
        )
        tasks.append(task)

    events = validate_events(
        config.get("events", []),
        template,
        groups=all_groups,
        tasks=tasks,
        agent_names=agent_names,
        task_states=set(norm_tm["states"]),
        has_world=bool(norm_world),
        task_templates=templates,
        package_limits=True,
        message_max_bytes=RuntimeConfig().message_max_bytes,
    )
    if norm_world is not None and norm_world.get("handler"):
        report = validate_handler_file(
            template / norm_world["handler"],
            template=template,
            world_cfg=norm_world,
            groups=all_groups,
            agent_names=agent_names,
            expanded_agents=expanded_agents,
            task_machine=norm_tm,
            events=events,
            channels=ir_channels,
            run_smoke=run_handler_smoke,
        )
        if handler_report_out is not None:
            handler_report_out.append(report)

    provisional = {
        "schema_version": "3.0",
        "briefing": briefing,
        "groups": sorted(all_groups),
        "agents": expanded_agents,
        "channels": ir_channels,
        "adhoc_channels": adhoc,
        "task_machine": norm_tm,
        "task_templates": templates,
        "tasks": tasks,
        "events": events,
        "world": norm_world,
    }
    warnings = check_coherence_warnings(provisional)
    ir = CoreIR(
        schema_version="3.0",
        briefing=briefing,
        groups=tuple(sorted(all_groups)),
        agents=tuple(expanded_agents),
        channels=tuple(ir_channels),
        adhoc_channels=adhoc,
        task_machine=norm_tm,
        task_templates=templates,
        tasks=tuple(tasks),
        events=tuple(events),
        world=norm_world,
        warnings=tuple(warnings),
    )
    return ir, _fingerprint(ir, template), manifest


def load_ir(
    template: Path,
    *,
    tasks_file=None,
    handler_report_out=None,
    run_handler_smoke: bool = True,
    allow_cases_dir: bool = True,
) -> tuple:
    """Return ``(CoreIR, fingerprint, manifest)`` for ``trulab validate --resolved``."""
    return desugar_scenario(
        template,
        tasks_file=tasks_file,
        handler_report_out=handler_report_out,
        run_handler_smoke=run_handler_smoke,
        allow_cases_dir=allow_cases_dir,
    )


def load_template(
    template: Path,
    *,
    tasks_file=None,
    handler_report_out=None,
    run_handler_smoke: bool = True,
    allow_cases_dir: bool = True,
) -> tuple:
    """Return ``(ir.to_dict() plus ir, fingerprint, manifest)``."""
    ir, fingerprint, manifest = desugar_scenario(
        template,
        tasks_file=tasks_file,
        handler_report_out=handler_report_out,
        run_handler_smoke=run_handler_smoke,
        allow_cases_dir=allow_cases_dir,
    )
    payload = ir.to_dict()
    payload["ir"] = ir
    payload["expanded_agents"] = payload["agents"]
    payload["warnings"] = list(ir.warnings)
    if tasks_file is not None:
        payload["_tasks_file_path"] = str(Path(tasks_file).absolute())
    return payload, fingerprint, manifest


def load_scenario(template: Path, *, tasks_file=None, allow_cases_dir: bool = True) -> tuple:
    config, fingerprint, _manifest = load_template(
        template,
        tasks_file=tasks_file,
        allow_cases_dir=allow_cases_dir,
    )
    return config, fingerprint


def check_binding(state: dict, name: str) -> None:
    if state.get("scenario") not in (None, name):
        raise RegistryError("Run is already bound to another Scenario; refusing to restore or overwrite")


def _hidden_roots(run_root: Path, tasks_file, prepared_config) -> list:
    roots = []
    world_root = run_root / "world"
    events_root = run_root / ".events"
    if world_root.exists():
        roots.append(world_root)
    if events_root.exists():
        roots.append(events_root)
    external = None
    if tasks_file is not None:
        external = Path(tasks_file).absolute()
    elif isinstance(prepared_config, dict) and prepared_config.get("_tasks_file_path"):
        external = Path(prepared_config["_tasks_file_path"])
    if external is not None and (under_operator_home(external) or external.exists()):
        roots.append(external)
    return roots


def initialize(controller, template, api_key=None, *, tasks_file=None, prepared=None) -> None:
    """Stage a v3 scenario: sandboxes, world projections, collaboration channels, and tasks."""
    template = Path(template)
    prepared_config = None
    if prepared is not None:
        prepared_config = prepared[0]
        fingerprint = prepared[1]
        ir = prepared_config.get("ir") if isinstance(prepared_config, dict) else None
        if not isinstance(ir, CoreIR):
            ir, fingerprint, _manifest = load_ir(template, tasks_file=tasks_file, run_handler_smoke=False)
    else:
        ir, fingerprint, _manifest = load_ir(template, tasks_file=tasks_file, run_handler_smoke=False)
        if tasks_file is not None:
            prepared_config = {"_tasks_file_path": str(Path(tasks_file).absolute())}

    state = controller.registry.read()
    check_binding(state, template.name)
    if state.get("scenario_initialized"):
        if prepared is not None and state.get("scenario_fingerprint") != fingerprint:
            raise RegistryError("Task orchestration or Scenario fingerprint does not match the initialized Run")
        return
    if not state.get("scenario") and (state.get("agents") or state.get("channels") or state.get("groups")):
        raise RegistryError("A Scenario can only be initialized on an empty Run")
    if state.get("scenario_fingerprint") not in (None, fingerprint):
        raise RegistryError("The Scenario template changed during incomplete initialization; refusing mixed configuration. Restore the template or use a new Run")
    if state.get("scenario") and not state.get("scenario_fingerprint"):
        raise RegistryError("Legacy incomplete initialization has no config fingerprint; preserve it and initialize a new Run")

    with controller.registry.transaction() as data:
        data["scenario"] = template.name
        data["scenario_fingerprint"] = fingerprint
        data["config"]["briefing"] = ir.briefing
        data["config"]["task_machine"] = copy.deepcopy(ir.task_machine)
        data["config"]["adhoc_channels"] = ir.adhoc_channels
        data["config"]["groups"] = list(ir.groups)

    group_ids = {}
    create_group = getattr(controller, "create_group", None)
    join_group = getattr(controller, "join_group", None)
    if create_group is not None:
        for group_name in ir.groups:
            group_ids[group_name] = create_group(group_name)

    agent_map = {}
    actors = []
    for item in ir.agents:
        kwargs = {"api_key": api_key} if api_key else {}
        aid = controller.create_agent(item["name"], item.get("role", ""), enabled=item.get("enabled", True), **kwargs)
        controller.env.ensure_agent(aid)
        agent_map[item["name"]] = aid
        if join_group is not None:
            for group_name in item.get("groups") or []:
                gid = group_ids.get(group_name)
                if gid is not None:
                    join_group(aid, gid)
        actors.append({
            "name": item["name"],
            "agent_id": aid,
            "group_names": list(item.get("groups") or []),
        })

    gateway = None
    if ir.world:
        staged_world = stage_world(
            template,
            controller.registry.directory,
            copy.deepcopy(ir.world),
            groups=set(ir.groups),
            agent_names=set(agent_map),
        )
        with controller.registry.transaction() as data:
            data["config"]["world"] = staged_world
        gateway = WorldGateway.from_run(
            controller.registry.directory,
            staged_world,
            sandbox_root_resolver=controller.env.sandbox_root,
        )
        try:
            gateway.initialize()
        except BaseException:
            gateway.close()
            raise
        controller.world = gateway
        if gateway.has_workspaces:
            projections = gateway.workspace_projections_for(actors)
            readonly = {}
            shared = {}
            for name, spec in projections.items():
                aid = agent_map.get(name)
                if aid is None:
                    continue
                for ws_id, seed in spec.get("readonly") or []:
                    bucket = readonly.setdefault(ws_id, {"seed": seed, "agents": []})
                    bucket["agents"].append(aid)
                for ws_id, seed in spec.get("shared") or []:
                    bucket = shared.setdefault(ws_id, {"seed": seed, "agents": []})
                    bucket["agents"].append(aid)
                for ws_id, seed in spec.get("isolated") or []:
                    controller.env.stage_workspace_copy(ws_id, seed, aid)
                for ws_id, seed in spec.get("git") or []:
                    controller.env.stage_workspace_copy(ws_id, seed, aid)
            for ws_id, bucket in shared.items():
                controller.env.stage_workspace_shared(ws_id, bucket["seed"], bucket["agents"])
            for ws_id, bucket in readonly.items():
                controller.env.stage_workspace_ro(ws_id, bucket["seed"], bucket["agents"])

    channel_ids = {}
    for channel in ir.channels:
        channel_ids[channel["name"]] = controller.create_channel(
            channel["name"],
            members=list(channel["members"]),
            wake_mode=channel.get("wake_mode", "all"),
        )

    run_root = Path(controller.registry.directory)
    staged_events = stage_events(
        template,
        run_root,
        list(ir.events),
        agents=agent_map,
    )
    if staged_events:
        with controller.registry.transaction() as data:
            data["config"]["events"] = staged_events
            data.setdefault("schedule", {"elapsed_seconds": 0.0, "fired": {}})

    for index, task in enumerate(ir.tasks):
        assignee_agent_id = None
        eligible = None
        if task.get("assignee"):
            assignee_agent_id = agent_map[task["assignee"]]
        elif task.get("eligible"):
            eligible = list(task["eligible"])
        controller.tasks.create(
            task["title"],
            task["instruction"],
            request_id=task_ref_key(task["ref"]) if "ref" in task else f"scenario-{run_root.name}-{index}",
            assignee_agent_id=assignee_agent_id,
            eligible=eligible,
            template=task.get("template"),
            tags=list(task.get("tags") or []),
        )

    controller.env.check_hidden_roots(agent_map, _hidden_roots(run_root, tasks_file, prepared_config))
    with controller.registry.transaction() as data:
        data["scenario_initialized"] = True
    if channel_ids and hasattr(controller, "current"):
        controller.current = next(iter(channel_ids.values()))
