"""Allowlisted browser choices; executable commands are owned by the server."""

from maslab.runtime.secrets import normalize_api_key, CredentialError

# Curated IDs from the pinned Pi 1.8.0 catalog. Keep browser and validation in sync.
PROVIDERS = {
    'deepseek': {'label': 'DeepSeek', 'model': 'deepseek-flash', 'key_env': 'DEEPSEEK_API_KEY',
                 'models': ['deepseek-flash', 'deepseek-v4-pro']},
    'moonshotai-cn': {'label': 'Kimi', 'model': 'kimi-k3.1-pro', 'key_env': 'MOONSHOT_API_KEY',
                     'models': ['kimi-k3.1-pro', 'kimi-k3.1-pro-highspeed', 'kimi-k3', 'kimi-k2.7-code', 'kimi-k2.6'],
                     'note': 'Use a Kimi API key from the China platform.'},
    'google': {'label': 'Google Gemini', 'model': 'gemini-4-hydrogen', 'key_env': 'GEMINI_API_KEY',
               'models': ['gemini-4-hydrogen', 'gemini-4-neon', 'gemini-4-carbon', 'gemini-3.5-flash',
                          'gemini-2.5-flash', 'gemini-2.5-pro']},
    'openai': {'label': 'OpenAI', 'model': 'gpt-6.2-sol', 'key_env': 'OPENAI_API_KEY',
               'models': ['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-5.4', 'gpt-4.1-mini', 'gpt-4.1']},
}


DSH_MODELS = ('deepseek-flash', 'deepseek-v4-pro')


def options():
    return {
        'harnesses': [{'id': 'pi', 'label': 'Pi', 'providers': list(PROVIDERS)},
                      {'id': 'dsh', 'label': 'dsh', 'providers': ['deepseek'], 'models': list(DSH_MODELS)}],
        'providers': {name: {'label': p['label'], 'model': p['model'], 'models': p['models'], 'note': p.get('note', '')} for name, p in PROVIDERS.items()},
    }


def selection(value=None):
    value = {} if value is None else value
    if not isinstance(value, dict) or value.keys() - {'harness', 'provider', 'model'}:
        raise ValueError('仅支持选择 harness、模型服务商和模型名称')
    kind = value.get('harness', 'dsh')
    provider = value.get('provider', 'deepseek')
    if not isinstance(kind, str) or kind not in ('dsh', 'pi'):
        raise ValueError('请选择 Pi 或 dsh')
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise ValueError('请选择支持的模型服务商')
    model = value.get('model', '' if kind == 'dsh' else PROVIDERS[provider]['model'])
    if kind == 'dsh':
        if provider != 'deepseek' or model not in ('', None, *DSH_MODELS):
            raise ValueError('Choose a supported DeepSeek model for dsh.')
        model = model or ''
    elif not isinstance(model, str) or model not in PROVIDERS[provider]['models']:
        raise ValueError('请选择该服务商支持的模型')
    return {'harness': kind, 'provider': provider, 'model': model}


def bindings(value):
    chosen = selection(value)
    spec = {'kind': chosen['harness']}
    if chosen['harness'] == 'pi':
        spec.update(command=['pi'], provider=chosen['provider'], model=chosen['model'],
                    key_env=PROVIDERS[chosen['provider']]['key_env'])
    elif chosen['model']:
        spec['model'] = chosen['model']
    return {'default': spec, 'agents': {}}


def normalize_key(value, provider):
    if not isinstance(value, str):
        raise ValueError('请输入模型 API Key')
    if provider == 'deepseek':
        try:
            return normalize_api_key(value)
        except CredentialError:
            raise ValueError('请输入有效的 DeepSeek API Key') from None
    key = value.strip()
    if not 10 <= len(key) <= 4096 or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in key):
        raise ValueError('请输入有效的模型 API Key')
    return key
