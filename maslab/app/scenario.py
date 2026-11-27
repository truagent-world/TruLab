"""Validate trusted local scenario templates before creating external entities."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from maslab.app.registry import RegistryError
from maslab.app.scheduled_events import stage_events, validate_events
from maslab.app.world_tools import WorldGateway, stage_world, validate_world_config


def scenario_path(name, root=Path('scenarios')):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name):
        raise RegistryError('场景名只允许字母、数字、下划线和短横线')
    path = root / name
    if path.is_symlink() or not path.is_dir() or not ((path/'scenario.py').is_file() or (path/'scenario.json').is_file()):
        raise RegistryError(f'找不到场景: {name}')
    if not path.resolve().is_relative_to(root.resolve()):
        raise RegistryError('场景必须位于 scenarios 内')
    return path


def load_scenario(template, *, allow_python=True):
    config, fingerprint, _ = load_template(template, allow_python=allow_python)
    return config, fingerprint


def load_template(template, *, allow_python=True):
    """Load and validate once; also return the manifest for JSON packages."""
    manifest = None
    for entry in [template, *template.rglob('*')]:
        if entry.is_symlink():
            raise RegistryError(f'场景模板不允许符号链接: {entry.name}')
    if (template/'scenario.json').is_file():
        from maslab.app.scenario_package import validate_package
        manifest=validate_package(template)
        config=manifest['config']
    elif allow_python:
        namespace = {'__file__': str(template / 'scenario.py')}
        exec(compile((template / 'scenario.py').read_bytes(), str(template / 'scenario.py'), 'exec'), namespace)
        config = namespace.get('SCENARIO')
    else:
        raise RegistryError('公开上传只接受 JSON 场景包，不执行 scenario.py')
    if not isinstance(config, dict) or set(config) - {'groups', 'agents', 'channels', 'tasks', 'events', 'default_channels', 'briefing', 'world'}:
        raise RegistryError('SCENARIO 字段不合法')
    if 'briefing' in config and not isinstance(config['briefing'], str):
        raise RegistryError('briefing 必须是字符串')
    validate_world_config(config.get('world'), template)
    if config.get('default_channels', []) != []:
        raise RegistryError('Group 已是一种 Channel，不再自动创建默认子频道；请使用 groups 中的名称')
    for key in ('groups', 'agents', 'channels', 'tasks', 'events'):
        if not isinstance(config.get(key, []), list):
            raise RegistryError(f'{key} 必须是列表')
    def names(values, label):
        if any(not isinstance(n, str) or not n.strip() or n in ('.', '..') or '/' in n or '\\' in n or '\0' in n for n in values):
            raise RegistryError(f'{label} 名称不合法')
        if len(set(values)) != len(values):
            raise RegistryError(f'{label} 名称重复')
        return set(values)
    groups = names(config.get('groups', []), 'Group')
    agents = config.get('agents', [])
    channels = config.get('channels', [])
    tasks = config.get('tasks', [])
    for key, items, allowed in [('Agent', agents, {'name', 'role', 'groups'}),
                                 ('Channel', channels, {'name', 'group', 'members'}),
                                 ('Task', tasks, {'channel', 'title', 'instruction'})]:
        if any(not isinstance(i, dict) or set(i) - allowed for i in items):
            raise RegistryError(f'{key} 字段不合法')
    agent_names = names([a.get('name') for a in agents], 'Agent')
    channel_names = names([c.get('name') for c in channels], 'Channel')
    if groups & channel_names:
        raise RegistryError('Group 与普通 Channel 名称冲突')
    for agent in agents:
        memberships = agent.get('groups', [])
        if not isinstance(agent.get('role', ''), str) or not isinstance(memberships, list):
            raise RegistryError('Agent role/groups 类型错误')
        if not names(memberships, 'Agent groups') <= groups:
            raise RegistryError('Agent 引用了不存在的 Group')
    for channel in channels:
        owner = channel.get('group')
        if owner is not None and (not isinstance(owner, str) or owner not in groups):
            raise RegistryError('Channel 引用了不存在的 Group')
        members = channel.get('members', [])
        if not isinstance(members, list) or not names(members, 'Channel members') <= agent_names:
            raise RegistryError('Channel 引用了不存在的 Agent')
        if owner and any(owner not in a.get('groups', []) for a in agents if a['name'] in members):
            raise RegistryError('内部频道成员必须属于对应 Group')
    for task in tasks:
        if not isinstance(task.get('channel'), str) or task['channel'] not in groups | channel_names:
            raise RegistryError('Task 引用了不存在的 Channel/Group')
        if any(not isinstance(task.get(k), str) or not task[k].strip() for k in ('title', 'instruction')):
            raise RegistryError('Task 标题与说明不能为空')
    for bucket, allowed in [('groups', groups), ('channels', channel_names), ('sources', agent_names)]:
        folder = template / bucket
        if folder.exists():
            if not folder.is_dir():
                raise RegistryError(f'{bucket} 必须是目录')
            for entry in folder.iterdir():
                if not entry.is_dir() or entry.name not in allowed:
                    raise RegistryError(f'未知的资料范围目录: {bucket}/{entry.name}')
    if (template / 'public').exists() and not (template / 'public').is_dir():
        raise RegistryError('public 必须是目录')
    if (template / 'events').exists() and not (template / 'events').is_dir():
        raise RegistryError('events 必须是目录')
    validate_events(
        config.get('events', []),
        template,
        groups=groups,
        channel_names=channel_names,
        agent_names=agent_names,
        package_limits=manifest is not None,
        has_world=bool(config.get('world')),
    )
    business_path=template/'business.json'
    business=json.loads(business_path.read_text()) if business_path.exists() else None
    expected=None
    if business:
        task=business.get('business_task_id','')
        if not re.fullmatch(r'[A-Za-z0-9_-]+',task):raise RegistryError('业务任务编号不合法')
        expected=template/'channels/workroom'/task/'database.sqlite'
        if not expected.is_file():raise RegistryError('缺少业务数据库，请先从 Data 准备 database.sqlite，再初始化 Run')
    fingerprint = sha256(json.dumps(config, ensure_ascii=False, sort_keys=True).encode())
    for file in sorted(template.rglob('*')):
        if file.is_file() and '__pycache__' not in file.parts and file.suffix != '.pyc' and file.name != '.DS_Store':
            fingerprint.update(str(file.relative_to(template)).encode())
            database_hash=sha256() if file==expected else None
            with file.open('rb') as reader:
                for block in iter(lambda:reader.read(1024*1024),b''):
                    fingerprint.update(block)
                    if database_hash is not None:database_hash.update(block)
            if database_hash is not None and database_hash.hexdigest()!=business['database_sha256']:
                raise RegistryError('业务数据库校验不一致；拒绝在错误版本上初始化')
    return config, fingerprint.hexdigest(), manifest


def check_binding(state, name):
    if state.get('scenario') not in (None, name):
        raise RegistryError('Run 已绑定其他场景，拒绝恢复或覆盖')


def _copy_tree(source, destination, run_root, *, personal=False):
    if not source.exists():
        return
    run_root = run_root.resolve()
    def check(path):
        if not path.resolve().is_relative_to(run_root):
            raise RegistryError('模板目标越出 Run 目录')
        for part in [path, *path.parents]:
            if part == run_root:
                break
            if part.is_symlink():
                raise RegistryError('模板目标不允许符号链接')
    for file in sorted(source.rglob('*')):
        if file.is_symlink():
            raise RegistryError('模板源不允许符号链接')
        target = destination / file.relative_to(source)
        check(target)
        if file.is_dir():
            if not target.exists():
                target.mkdir(parents=True)
                target.chmod(0o755 if personal else 0o2770)
        elif file.is_file() and not target.exists():
            check(target.parent)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix='.seed-', dir=target.parent)
            try:
                with os.fdopen(fd, 'wb') as output, file.open('rb') as input_file:
                    shutil.copyfileobj(input_file, output)
                    output.flush()
                    os.fsync(output.fileno())
                    os.fchmod(output.fileno(), 0o644 if personal else 0o660)
                # Publish a complete file without replacing an Agent's work.
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    pass
            finally:
                Path(temporary).unlink(missing_ok=True)


def initialize(controller, template: Path, api_key=None, *, prepared=None):
    state = controller.registry.read()
    check_binding(state, template.name)
    if state.get('scenario_initialized'):
        return
    if not state.get('scenario') and (state['agents'] or state['channels'] or state['groups']):
        raise RegistryError('只能给空 Run 初始化场景')
    config, fingerprint = prepared or load_scenario(template)
    if state.get('scenario_fingerprint') not in (None, fingerprint):
        raise RegistryError('未完成初始化的场景模板已改变，拒绝混合配置；请恢复模板或使用新 Run')
    if state.get('scenario') and not state.get('scenario_fingerprint'):
        raise RegistryError('旧的未完成初始化没有配置指纹；请保留它并用新 Run 初始化')
    with controller.registry.transaction() as data:
        data['scenario'] = template.name
        data['scenario_fingerprint'] = fingerprint
        data['config']['default_channels'] = []
        data['config']['briefing'] = config.get('briefing', '')
    agents, groups, channels = {}, {}, {}
    for name in config.get('groups', []):
        groups[name] = controller.create_group(name)
        channels[name] = controller.registry.read()['groups'][groups[name]]['channel_id']
    for item in config.get('agents', []):
        aid = next((aid for aid, a in controller.registry.read()['agents'].items() if a['name'] == item['name']), None)
        agents[item['name']] = aid or controller.create_agent(item['name'], item.get('role', ''), api_key=api_key)
        for group in item.get('groups', []):
            controller.join_group(agents[item['name']], groups[group])
    for item in config.get('channels', []):
        cid = next((cid for cid, c in controller.registry.read()['channels'].items() if c['name'] == item['name']), None)
        channels[item['name']] = cid or controller.create_channel(item['name'], groups.get(item.get('group')))
        for name in item.get('members', []):
            controller.set_member(agents[name], channels[item['name']], True)
    directories = {'public': controller.env.data_root / 'public'}
    directories.update({f'groups/{name}': controller.env.group_path(gid) for name, gid in groups.items()})
    directories.update({f"channels/{item['name']}": controller.env.paths(channels[item['name']]).channel_dir for item in config.get('channels', [])})
    for source, destination in directories.items():
        _copy_tree(template / source, destination, controller.registry.directory)
    resolved_template = template.resolve()
    hidden_roots = [
        path for path in (
            resolved_template / 'events',
            resolved_template / 'world',
            resolved_template / 'reports',
            resolved_template / 'eval',
            resolved_template / 'warehouse_v2_eval',
            resolved_template / 'scripts',
            resolved_template / 'tests',
        )
        if path is not None and path.is_dir()
    ]
    if (template / 'sources').is_dir() or hidden_roots:
        controller.env.check_source_originals(template / 'sources', agents, extra_hidden_roots=hidden_roots)
    for name, aid in agents.items():
        source = template / 'sources' / name
        if source.is_dir():
            destination = controller.env.prepare_sources(aid)
            _copy_tree(source, destination, controller.registry.directory, personal=True)
    staged_world = None
    if config.get('world'):
        staged_world = stage_world(template, controller.registry.directory, config['world'])
        gateway = WorldGateway.from_run(controller.registry.directory, staged_world)
        gateway.initialize()
        controller.world = gateway
    staged_events = stage_events(
        template,
        controller.registry.directory,
        config.get('events', []),
        groups=groups,
        channels=channels,
        agents=agents,
    )
    for index, task in enumerate(config.get('tasks', [])):
        controller.tasks.create(channels[task['channel']], task['title'], task['instruction'],
                                request_id=f'scenario-{controller.registry.directory.name}-{index}')
    with controller.registry.transaction() as data:
        if staged_world is not None:
            data['config']['world'] = staged_world
        if staged_events:
            data['config']['scheduled_events'] = staged_events
            data.setdefault('schedule', {'elapsed_seconds': 0.0, 'fired': {}})
        data['scenario_initialized'] = True
    controller.current = next(iter(channels.values()), None)
