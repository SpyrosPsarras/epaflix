#!/usr/bin/env python3
"""Write Pi startup configuration without exposing credentials."""
import argparse
import base64
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import urllib.request


PACKAGES = ['pi-cliproxyapi-provider',
            '@spences10/pi-redact', '@juicesharp/rpiv-todo',
            '@juicesharp/rpiv-ask-user-question',
            'superpowers', '@dietrichgebert/ponytail', 'not-enough-retry',
            'pi-t3code-sticky-prefix', '@jangmanj/pi-mcp-ext']
ALIASES = {
    'or-glm-5.3-flash': 'openrouter/z-ai/glm-5.3-flash',
    'or-deepseek-v4-flash': 'openrouter/deepseek/deepseek-v4-flash',
    # models.dev lists Qwen4-35B-A3B with image input, so T3 Code accepts pasted photos for the local model.
    'local-qwen4-35b-a3b': 'openrouter/qwen/qwen4-35b-a3b'}
ACCOUNT_CLAUDE_ID = re.compile(r'([a-z0-9][a-z0-9-]*)/(claude-([a-z]+)-(\d+(?:-\d+)*))')
HAIKU_CONTEXT_WINDOW = 100000
# Matches CONTEXT of llama-server in 2-k3s/32.ai/llama-server.yaml, so Pi compacts before it overflows.
LOCAL_MODEL_CONTEXT_WINDOW = 204800
# A cold 90K-token prompt on llama-server reads for about 311 s before the first byte; Pi's default is 300 s.
HTTP_IDLE_TIMEOUT_MS = 600000
# 8 growing delays, then one try every 5 minutes for 7 days. pi-quota-wait.js stops errors other than spent quota after 8.
QUOTA_RETRY = {'maxRetries': 8 + 7 * 24 * 12, 'maxAgentDelayMs': 300000}
PROXY_ERRORS = (HTTPException, OSError, ValueError, RecursionError)
MODELS_DEV_URL = 'https://models.dev/api.json'


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.pi-setup-')
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(content)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def write_json(path, data):
    atomic_write(path, json.dumps(data, indent=2) + '\n')


def proxy_list(base_url, path, key):
    token = os.environ.get('ANTHROPIC_AUTH_TOKEN')
    if not token:
        raise ValueError
    request = urllib.request.Request(base_url + path)
    request.add_unredirected_header('Authorization', f'Bearer {token}')
    with urllib.request.urlopen(request, timeout=5) as response:
        payload = json.load(response)
    if not isinstance(payload, dict) or not isinstance(payload.get(key), list):
        raise ValueError
    return payload[key]


def fetch_account_models(base_url):
    aliases, overrides = {}, {}
    if not base_url:
        return aliases, overrides, []
    try:
        models = proxy_list(base_url, '/v1/models', 'data')
    except PROXY_ERRORS:
        print('pi-setup: proxy model list unavailable; account model entries skipped', file=sys.stderr)
        return aliases, overrides, []

    for model in models:
        model_id = model.get('id') if isinstance(model, dict) else None
        match = ACCOUNT_CLAUDE_ID.fullmatch(model_id) if isinstance(model_id, str) else None
        if not match:
            continue
        prefix, claude_id, family, version = match.groups()
        aliases[model_id] = 'anthropic/' + claude_id
        override = {'name': f"{prefix.capitalize()} {family.capitalize()} {version.replace('-', '.')}"}
        if family == 'haiku':
            override['contextWindow'] = HAIKU_CONTEXT_WINDOW
        overrides[model_id] = override
    return aliases, overrides, models


# The OpenAI-format model list carries no limits; the Gemini-format list has CLIProxyAPI's own registry values.
def fetch_model_limits(base_url):
    if not base_url:
        return {}
    try:
        models = proxy_list(base_url, '/v1beta/models', 'models')
    except PROXY_ERRORS:
        print('pi-setup: proxy model limits unavailable; previous limits kept', file=sys.stderr)
        return {}

    limits = {}
    for model in models:
        name = model.get('name') if isinstance(model, dict) else None
        if not isinstance(name, str) or not name.startswith('models/'):
            continue
        entry = {}
        for source, field in (('inputTokenLimit', 'contextWindow'), ('outputTokenLimit', 'maxTokens')):
            value = model.get(source)
            if type(value) is int and value > 0:
                entry[field] = value
        modalities = model.get('supportedInputModalities')
        if isinstance(modalities, list):
            entry['input'] = ['text', 'image'] if 'image' in modalities else ['text']
        if entry:
            limits[name.removeprefix('models/')] = entry
    return limits


# T3 Code's provider check reads this snapshot without refreshing it, so new models stay hidden until a Pi session runs.
def write_model_list(home, base_url, models):
    # The provider rejects the whole snapshot when an entry has no ID or repeats one.
    unique = {model['id']: model for model in models
              if isinstance(model, dict) and isinstance(model.get('id'), str) and model['id'].strip()}
    if not unique:
        return
    key = base64.urlsafe_b64encode(f'cliproxy\n{base_url}/v1'.encode()).decode().rstrip('=')
    write_json(home / '.cache/pi-cliproxyapi-provider' / key / 'cpa-models.json',
               {'fetchedAt': int(time.time() * 1000), 'data': list(unique.values())})


# pi-cliproxyapi-provider never fetches models.dev at startup, so new models lack thinking support until refreshed.
# Same snapshot as `/cliproxyapi refresh metadata`; the provider parses the raw catalog on load.
def write_models_dev(home):
    try:
        request = urllib.request.Request(MODELS_DEV_URL, headers={'User-Agent': 'pi-setup'})
        with urllib.request.urlopen(request, timeout=20) as response:
            catalog = json.load(response)
        anthropic = catalog.get('anthropic') if isinstance(catalog, dict) else None
        if not isinstance(anthropic, dict) or not isinstance(anthropic.get('models'), dict):
            raise ValueError
    except PROXY_ERRORS:
        print('pi-setup: models.dev unavailable; previous metadata kept', file=sys.stderr)
        return
    atomic_write(home / '.cache/pi-cliproxyapi-provider/models-dev-api.json',
                 json.dumps({'fetchedAt': int(time.time() * 1000), 'data': catalog}))


def write_provider(home, base_url, account_aliases):
    if not base_url:
        print('pi-setup: ANTHROPIC_BASE_URL is empty; previous provider config kept', file=sys.stderr)
        return
    write_json(home / '.pi/agent/pi-cliproxyapi-provider/config.json', {
        'providerName': 'cliproxy', 'baseUrl': base_url + '/v1', 'modelAliases': {**ALIASES, **account_aliases}})


def write_models(home, base_url, account_overrides, model_limits):
    if not base_url:
        print('pi-setup: ANTHROPIC_BASE_URL is empty; previous models.json kept', file=sys.stderr)
        return
    path = home / '.pi/agent/models.json'
    models = json.loads(path.read_text()) if path.exists() else {}
    providers = models.setdefault('providers', {})
    overrides = providers.setdefault('cliproxy', {}).setdefault('modelOverrides', {})
    for model_id in tuple(overrides):
        if ACCOUNT_CLAUDE_ID.fullmatch(model_id):
            del overrides[model_id]
    fixed = {'claude-haiku-5-5': {'contextWindow': HAIKU_CONTEXT_WINDOW},
             'local-qwen4-35b-a3b': {'contextWindow': LOCAL_MODEL_CONTEXT_WINDOW}}
    for source in (model_limits, fixed, account_overrides):
        for model_id, override in source.items():
            overrides.setdefault(model_id, {}).update(override)
    providers.pop('cliproxy-textgen', None)
    # T3 runs text generation with --no-extensions, which hides every model the provider extension adds.
    providers['cliproxy'].update({
        'baseUrl': base_url, 'api': 'anthropic-messages', 'apiKey': '$CLIPROXYAPI_API_KEY',
        'models': [{'id': 'claude-sonnet-5-6', 'name': 'Claude Sonnet 5.6',
                    'reasoning': True, 'input': ['text'], 'contextWindow': 1000000,
                    'maxTokens': 128000, 'compat': {'forceAdaptiveThinking': True}}]})
    write_json(path, models)


def write(home, safety_entry, ssh_path=Path('/scripts/homelab-ssh.md')):
    if not Path(safety_entry).is_absolute():
        raise ValueError('Safety extension entry must be an absolute path')
    agent = home / '.pi/agent'
    settings_path = agent / 'settings.json'
    settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    settings['packages'] = [str(Path('/tools/node_modules') / name) for name in PACKAGES] + [safety_entry]
    settings['extensions'] = [str(Path(__file__).with_name('pi-quota-wait.js'))]
    settings['skills'] = ['!**/.agents/skills/ponytail/**']
    tstack = home / 'tstack/skills'
    if os.environ.get('MCP_HUB_INSTANCE') == 'work':
        # Work skills load from the owner's ai-skills clone; `git pull` there updates them.
        settings['skills'].append(str(home / 'work/ai-skills/plugins'))
        # The other tstack skills open, merge or comment on PRs, which the work organization's PR skills own.
        settings['skills'] += [str(tstack / name) for name in ('council', 'modernize', 'sol-loop')]
    else:
        settings['skills'].append(str(tstack))
    settings.setdefault('pi-cliproxyapi-provider', {})['gpt56ContextWindow'] = 'canonical'
    retry = settings.setdefault('retry', {})
    retry.update(QUOTA_RETRY)
    # Provider retries sleep without showing an error, so T3 shows the thread as working.
    retry.setdefault('provider', {})['maxRetries'] = 0
    settings['httpIdleTimeoutMs'] = HTTP_IDLE_TIMEOUT_MS
    write_json(settings_path, settings)
    base_url = os.environ.get('ANTHROPIC_BASE_URL', '').rstrip('/')
    account_aliases, account_overrides, models = fetch_account_models(base_url)
    write_models(home, base_url, account_overrides, fetch_model_limits(base_url))
    write_provider(home, base_url, account_aliases)
    write_model_list(home, base_url, models)
    write_models_dev(home)
    try:
        instructions = (home / '.claude/AGENTS.md').read_text() + '\n' + ssh_path.read_text()
    except OSError:
        print('pi-setup: instructions unavailable; previous AGENTS.md kept', file=sys.stderr)
    else:
        atomic_write(agent / 'AGENTS.md', instructions)


def check_packages(home, listing):
    packages = json.loads((home / '.pi/agent/settings.json').read_text())['packages']
    listed = {line.strip() for line in listing.splitlines()}
    missing = [package for package in packages if package not in listed or not Path(package).exists()]
    if not packages or missing:
        for package in missing:
            print(package, file=sys.stderr)
        raise ValueError('Registered package missing or unlisted')
    print('pi-setup: all registered packages listed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    setup = commands.add_parser('write')
    setup.add_argument('home', type=Path)
    setup.add_argument('safety_entry')
    check = commands.add_parser('check-packages')
    check.add_argument('home', type=Path)
    args = parser.parse_args()
    try:
        if args.action == 'write':
            write(args.home, args.safety_entry)
        else:
            check_packages(args.home, sys.stdin.read())
    except (OSError, ValueError, TypeError) as error:
        parser.exit(1, f'pi-setup {args.action}: {type(error).__name__}: {error}\n')


if __name__ == '__main__':
    main()
