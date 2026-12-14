"""Per-Agent runtime selection; configuration is separate from scenario semantics."""
from __future__ import annotations

import json
import math
import os
import re
import threading
from pathlib import Path

from trulab.runtime.adapters import ProcessRuntime
from trulab.runtime.harness import DshHarness
from trulab.runtime.catalog import DSH_MODELS
from trulab.runtime.interface import AgentRuntime


def validate_config(value):
    if not isinstance(value, dict) or value.keys() - {'default', 'agents'}:
        raise ValueError('runtime 配置仅支持 default 和 agents')
    agents = value.get('agents', {})
    if not isinstance(agents, dict) or any(not isinstance(k, str) for k in agents):
        raise ValueError('agents 必须按 Agent 名称配置')
    def spec(item):
        if not isinstance(item, dict) or item.keys() - {'kind', 'command', 'provider', 'model', 'credential_env', 'key_env', 'timeout'}:
            raise ValueError('runtime 字段不合法；凭据请使用 credential_env 引用')
        kind = item.get('kind', 'dsh')
        if kind not in ('dsh', 'pi', 'command'):
            raise ValueError('runtime kind 必须是 dsh、pi 或 command')
        result = {**item, 'kind': kind}
        if kind != 'dsh':
            command = item.get('command', ['pi'] if kind == 'pi' else None)
            if not isinstance(command, list) or not command or any(not isinstance(x, str) or not x or '\x00' in x for x in command):
                raise ValueError('command 必须是非空 argv 数组，不经过 shell')
            if any(re.search(r'(?i)(api[-_]?key|token|secret|password)|\bsk-', x) for x in command):
                raise ValueError('command 不可传入凭据；使用 credential_env')
            result['command'] = command
        if kind == 'pi':
            for field in ('provider', 'model', 'key_env'):
                if not isinstance(item.get(field), str) or not item[field].strip():
                    raise ValueError('Pi 需要 provider、model 和 key_env')
        if kind == 'dsh':
            if any(k in item for k in ('command', 'provider', 'key_env')):
                raise ValueError('dsh uses the installed DeepSeek runtime.')
            if 'model' in item and item['model'] not in DSH_MODELS:
                raise ValueError('Unsupported dsh model.')
        for field in ('credential_env', 'key_env'):
            if field in item and (not isinstance(item[field], str) or not re.fullmatch(r'[A-Z][A-Z0-9_]*_API_KEY', item[field])):
                raise ValueError(field + ' 必须是以 _API_KEY 结尾的环境变量名')
        timeout = item.get('timeout', 600)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('timeout 必须是正数')
        return result
    return {'default': spec(value.get('default', {'kind': 'dsh'})),
            'agents': {name: spec(item) for name, item in agents.items()}}


def load_config(path):
    return validate_config(json.loads(Path(path).read_text()))


class RuntimeRouter:
    kind = "router"
    supports_events = True

    def __init__(self, config, *, timeout=None, runtime=None):
        self.config = validate_config(config)
        self.timeout = timeout
        self.runtime = runtime
        self.names = {}
        self.adapters = {}
        self._lock = threading.RLock()
        self._stopped = False

    def bind(self, state):
        self.names = {aid: item['name'] for aid, item in state['agents'].items()}

    def validate_agents(self):
        unknown = self.config['agents'].keys() - set(self.names.values())
        if unknown:
            raise ValueError('runtime 配置引用了不存在的 Agent：' + ', '.join(sorted(unknown)))

    def spec(self, aid):
        return self.config['agents'].get(self.names.get(aid), self.config['default'])

    def kind_for(self, aid):
        return self.spec(aid)['kind']

    def credential(self, aid):
        name = self.spec(aid).get('credential_env')
        return os.environ.get(name, '') if name else ''

    def ready(self, aid, keys):
        spec = self.spec(aid)
        return bool(self.credential(aid) if spec.get('credential_env') else keys.get(aid)) if spec['kind'] in ('dsh', 'pi') or spec.get('credential_env') else True

    def adapter(self, aid) -> AgentRuntime:
        with self._lock:
            if aid not in self.adapters:
                spec = self.spec(aid)
                self.adapters[aid] = DshHarness(timeout=spec.get('timeout', self.timeout), runtime=self.runtime, default_model=spec.get('model')) if spec['kind'] == 'dsh' else ProcessRuntime({**({'timeout': self.timeout} if self.timeout is not None else {}), **spec})
                if self._stopped:
                    self.adapters[aid].cancel_all()
            return self.adapters[aid]

    def set_api_key(self, aid, key):
        self.adapter(aid).set_api_key(aid, key)

    def turn(self, aid, *args, **kwargs):
        return self.adapter(aid).turn(aid, *args, **kwargs)

    def interrupt_agent(self, aid):
        self.adapter(aid).cancel_all()

    def allow_agent(self, aid):
        with self._lock:
            if not self._stopped:
                self.adapter(aid).allow_runs()

    def cancel_all(self):
        with self._lock:
            self._stopped = True
            for adapter in self.adapters.values(): adapter.cancel_all()

    def allow_runs(self):
        with self._lock:
            self._stopped = False
            for adapter in self.adapters.values(): adapter.allow_runs()


def for_run(directory, config_path=None, timeout=None, runtime=None):
    """Persist non-secret binding; never resume sessions under a different runtime."""
    path = Path(directory) / 'runtime-bindings.json'
    if path.is_file():
        saved = load_config(path)
        if config_path and load_config(config_path) != saved:
            raise ValueError('已有 Run 的 runtime 绑定不可改变，请创建新的 Run')
        return RuntimeRouter(saved, timeout=timeout, runtime=runtime)
    if not config_path:
        return RuntimeRouter({}, timeout=timeout, runtime=runtime)
    if (Path(directory) / 'state.json').exists():
        raise ValueError('已有 Run 未记录 runtime 绑定，不能改用其他实现；请新建 Run')
    config = load_config(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2))
    return RuntimeRouter(config, timeout=timeout, runtime=runtime)
