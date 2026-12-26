#!/usr/bin/env python3
import base64
import contextlib
import copy
import io
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError


ROOT = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue((ROOT / 'pi-setup.py').exists(), 'Pi setup implementation is missing')
        self.setup = load('pi-setup')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.agent = self.home / '.pi/agent'
        self.agent.mkdir(parents=True)
        (self.home / '.claude').mkdir()
        (self.home / '.claude/AGENTS.md').write_text('Bundle instructions\n')
        self.ssh = self.home / 'ssh.md'
        self.ssh.write_text('SSH instructions\n')
        self.safety = '/opt/safety/dist/pi/index.js'
        environment = patch.dict(os.environ, {'ANTHROPIC_BASE_URL': 'http://proxy.test',
                                             'ANTHROPIC_AUTH_TOKEN': 'fake-key',
                                             'CLIPROXYAPI_API_KEY': 'fake-key'})
        environment.start()
        self.addCleanup(environment.stop)
        fetch = patch('urllib.request.urlopen')
        self.urlopen = fetch.start()
        self.addCleanup(fetch.stop)
        self.model_response = MagicMock(**{'read.return_value': b'{"data": []}'})
        self.limits_response = MagicMock(**{'read.return_value': b'{"models": []}'})
        self.models_dev_response = MagicMock(**{'read.return_value': b'{"anthropic": {"models": {}}}'})
        self.urlopen.side_effect = self.respond

    def respond(self, request, timeout):
        response = MagicMock()
        response.__enter__.return_value = (
            self.models_dev_response if request.full_url == 'https://models.dev/api.json'
            else self.limits_response if request.full_url.endswith('/v1beta/models') else self.model_response)
        return response

    def proxy_requests(self):
        return [call.args[0] for call in self.urlopen.call_args_list
                if call.args[0].full_url != 'https://models.dev/api.json']

    def write(self, base_url='http://proxy.test', instance='homelab'):
        with patch.dict(os.environ, {'ANTHROPIC_BASE_URL': base_url, 'MCP_HUB_INSTANCE': instance,
                                     'ANTHROPIC_AUTH_TOKEN': 'synthetic'}, clear=False):
            self.setup.write(self.home, self.safety, self.ssh)

    def test_provider_config_names_proxy_and_openrouter_aliases(self):
        self.write('http://proxy.test///')
        self.assertEqual(json.loads((self.agent / 'pi-cliproxyapi-provider/config.json').read_text()), {
            'providerName': 'cliproxy', 'baseUrl': 'http://proxy.test/v1', 'modelAliases': {
                'or-glm-5.3-flash': 'openrouter/z-ai/glm-5.3-flash',
                'or-deepseek-v4-flash': 'openrouter/deepseek/deepseek-v4-flash',
                'local-qwen4-35b-a3b': 'openrouter/qwen/qwen4-35b-a3b'}})

    def test_account_claude_models_get_aliases_and_overrides(self):
        self.model_response.read.return_value = b'''{"data": [
            {"id": "acme/claude-opus-5-5", "owned_by": "anthropic"},
            {"id": "team/claude-fable-5-2", "owned_by": "anthropic"},
            {"id": "acme/claude-haiku-5-5", "owned_by": "anthropic"},
            {"id": "acme/claude-opus-4-6-thinking", "owned_by": "anthropic"},
            {"id": "claude-opus-5-5", "owned_by": "anthropic"},
            {"id": "openrouter/deepseek-v4-flash", "owned_by": "openrouter"},
            {"id": "codex/gpt-5-6", "owned_by": "openai"}
        ]}'''
        path = self.agent / 'models.json'
        path.write_text(json.dumps({'userKey': True, 'providers': {'cliproxy': {'modelOverrides': {
            'claude-opus-5-5': {'contextWindow': 512000},
            'old/claude-opus-5-5': {'name': 'Old Opus 5.5'}}}}}))
        self.write()
        config = json.loads((self.agent / 'pi-cliproxyapi-provider/config.json').read_text())
        self.assertEqual(config['modelAliases'], {**self.setup.ALIASES,
            'acme/claude-opus-5-5': 'anthropic/claude-opus-5-5',
            'team/claude-fable-5-2': 'anthropic/claude-fable-5-2',
            'acme/claude-haiku-5-5': 'anthropic/claude-haiku-5-5'})
        models = json.loads(path.read_text())
        self.assertTrue(models['userKey'])
        self.assertEqual(models['providers']['cliproxy']['modelOverrides'], {
            'claude-opus-5-5': {'contextWindow': 512000},
            'claude-haiku-5-5': {'contextWindow': 100000}, 'local-qwen4-35b-a3b': {'contextWindow': 204800},
            'acme/claude-opus-5-5': {'name': 'Acme Opus 5.5'},
            'team/claude-fable-5-2': {'name': 'Team Fable 5.2'},
            'acme/claude-haiku-5-5': {'name': 'Acme Haiku 5.5', 'contextWindow': 100000}})

    def test_proxy_limits_become_overrides_under_local_choices(self):
        self.model_response.read.return_value = b'{"data": [{"id": "acme/claude-haiku-5-5"}]}'
        self.limits_response.read.return_value = json.dumps({'models': [
            {'name': 'models/gpt-6.3-astra', 'inputTokenLimit': 272000, 'outputTokenLimit': 128000,
             'supportedInputModalities': ['text', 'image', 'audio']},
            {'name': 'models/acme/claude-haiku-5-5', 'inputTokenLimit': 1000000, 'outputTokenLimit': 128000,
             'supportedInputModalities': ['text', 'image']},
            {'name': 'models/claude-haiku-5-5', 'inputTokenLimit': 1000000},
            {'name': 'models/text-only', 'supportedInputModalities': ['text']},
            {'name': 'models/gpt-image-2'},
            {'name': 'models/bad', 'inputTokenLimit': '272000', 'outputTokenLimit': True},
            {'name': 'no-prefix', 'inputTokenLimit': 1}, 'junk']}).encode()
        path = self.agent / 'models.json'
        self.write()
        expected = {
            'gpt-6.3-astra': {'contextWindow': 272000, 'maxTokens': 128000, 'input': ['text', 'image']},
            'acme/claude-haiku-5-5': {'name': 'Acme Haiku 5.5', 'contextWindow': 100000, 'maxTokens': 128000,
                                      'input': ['text', 'image']},
            'claude-haiku-5-5': {'contextWindow': 100000},
            'text-only': {'input': ['text']},
            'local-qwen4-35b-a3b': {'contextWindow': 204800}}
        self.assertEqual(json.loads(path.read_text())['providers']['cliproxy']['modelOverrides'], expected)
        self.limits_response.read.return_value = b'{broken'
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.write()
        self.assertEqual(errors.getvalue(), 'pi-setup: proxy model limits unavailable; previous limits kept\n')
        overrides = json.loads(path.read_text())['providers']['cliproxy']['modelOverrides']
        self.assertEqual(overrides['gpt-6.3-astra'], expected['gpt-6.3-astra'])
        self.assertEqual(overrides['acme/claude-haiku-5-5'], {'name': 'Acme Haiku 5.5', 'contextWindow': 100000})

    def test_model_request_uses_proxy_endpoint_and_anthropic_token_once(self):
        token = 'fixture-key'
        with patch.dict(os.environ, {'ANTHROPIC_AUTH_TOKEN': token,
                                     'ANTHROPIC_BASE_URL': 'http://proxy.test///'}):
            self.setup.write(self.home, self.safety, self.ssh)
        requests = self.proxy_requests()
        self.assertEqual([request.full_url for request in requests],
                         ['http://proxy.test/v1/models', 'http://proxy.test/v1beta/models'])
        for request, call in zip(requests, self.urlopen.call_args_list):
            self.assertEqual(request.get_method(), 'GET')
            self.assertEqual(request.get_header('Authorization'), f'Bearer {token}')
            self.assertEqual(call.kwargs['timeout'], 5)

    def test_model_list_snapshot_refreshes_and_survives_bad_answers(self):
        key = base64.urlsafe_b64encode(b'cliproxy\nhttp://proxy.test/v1').decode().rstrip('=')
        cache = self.home / '.cache/pi-cliproxyapi-provider' / key / 'cpa-models.json'
        opus = {'id': 'claude-opus-5-6', 'object': 'model', 'owned_by': 'anthropic', 'created': 1797800000}
        self.model_response.read.return_value = json.dumps(
            {'data': [opus, opus, {'id': ' '}, {'object': 'model'}, 'junk']}).encode()
        self.write('http://proxy.test/')
        snapshot = json.loads(cache.read_text())
        self.assertEqual(snapshot['data'], [opus])
        self.assertIsInstance(snapshot['fetchedAt'], int)

        for answer in [b'{broken', b'{"data": null}', b'{"data": []}']:
            with self.subTest(answer=answer):
                self.model_response.read.return_value = answer
                with contextlib.redirect_stderr(io.StringIO()):
                    self.write()
                self.assertEqual(json.loads(cache.read_text()), snapshot)

    def test_models_dev_snapshot_refreshes_without_proxy_token(self):
        cache = self.home / '.cache/pi-cliproxyapi-provider/models-dev-api.json'
        catalog = {'anthropic': {'models': {'claude-opus-5-6': {'id': 'claude-opus-5-6', 'reasoning': True}}}}
        self.models_dev_response.read.return_value = json.dumps(catalog).encode()
        self.write()
        snapshot = json.loads(cache.read_text())
        self.assertEqual(snapshot['data'], catalog)
        self.assertIsInstance(snapshot['fetchedAt'], int)
        call = next(call for call in self.urlopen.call_args_list
                    if call.args[0].full_url == 'https://models.dev/api.json')
        self.assertIsNone(call.args[0].get_header('Authorization'))
        # models.dev answers 403 to Python's default User-Agent.
        self.assertEqual(call.args[0].get_header('User-agent'), 'pi-setup')

        for failure in [b'{broken', b'{"anthropic": null}', b'[]']:
            with self.subTest(failure=failure):
                self.models_dev_response.read.return_value = failure
                with contextlib.redirect_stderr(io.StringIO()) as errors:
                    self.write()
                self.assertEqual(errors.getvalue(), 'pi-setup: models.dev unavailable; previous metadata kept\n')
                self.assertEqual(json.loads(cache.read_text()), snapshot)

    def test_missing_anthropic_token_skips_model_request(self):
        with patch.dict(os.environ), contextlib.redirect_stderr(io.StringIO()) as errors:
            os.environ.pop('ANTHROPIC_AUTH_TOKEN')
            self.setup.write(self.home, self.safety, self.ssh)
        self.assertEqual(self.proxy_requests(), [])
        self.assertEqual(errors.getvalue(),
                         'pi-setup: proxy model list unavailable; account model entries skipped\n'
                         'pi-setup: proxy model limits unavailable; previous limits kept\n')

    def test_model_fetch_failures_warn_without_secrets_and_keep_static_config(self):
        token = 'fixture-key'
        for failure, error, response in [
            ('network', OSError(token), b''),
            ('HTTP status', HTTPError('http://proxy.test/v1/models', 401, token, None, None), b''),
            ('bad JSON', None, b'{broken'),
            ('invalid model list', None, b'{"data": null}'),
        ]:
            with self.subTest(failure=failure):
                path = self.agent / 'models.json'
                path.write_text(json.dumps({'userKey': True, 'providers': {'cliproxy': {'modelOverrides': {
                    'old/claude-opus-5-5': {'name': 'Old Opus 5.5'},
                    'old/claude-haiku-5-5': {'name': 'Old Haiku 5.5', 'contextWindow': 100000},
                    'old/claude-opus-4-6-thinking': {'name': 'Custom Thinking'},
                    'claude-haiku-5-5': {'contextWindow': 100000}}}}}))
                self.urlopen.side_effect = error or self.respond
                self.model_response.read.return_value = response
                with patch.dict(os.environ, {'ANTHROPIC_AUTH_TOKEN': token}), \
                        contextlib.redirect_stderr(io.StringIO()) as errors:
                    self.setup.write(self.home, self.safety, self.ssh)
                self.assertNotIn(token, errors.getvalue())
                self.assertIn('pi-setup: proxy model list unavailable; account model entries skipped\n',
                              errors.getvalue())
                config = json.loads((self.agent / 'pi-cliproxyapi-provider/config.json').read_text())
                self.assertEqual(config['modelAliases'], self.setup.ALIASES)
                models = json.loads(path.read_text())
                self.assertTrue(models['userKey'])
                self.assertEqual(models['providers']['cliproxy']['modelOverrides'], {
                    'old/claude-opus-4-6-thinking': {'name': 'Custom Thinking'},
                    'claude-haiku-5-5': {'contextWindow': 100000}, 'local-qwen4-35b-a3b': {'contextWindow': 204800}})
                self.assertIn('cliproxy-textgen', models['providers'])

    def test_work_settings_load_skills_from_clone(self):
        self.write(instance='work')
        settings = json.loads((self.agent / 'settings.json').read_text())
        self.assertEqual(settings['skills'], [
            '!**/.agents/skills/ponytail/**', str(self.home / 'work/ai-skills/plugins'),
            *(str(self.home / 'tstack/skills' / name) for name in ('council', 'modernize', 'sol-loop'))])

    def test_quota_wait_extension(self):
        subprocess.run(['node', Path(__file__).with_name('pi-quota-wait.test.mjs')], check=True)

    def test_settings_preserve_user_keys_and_rewrite_owned_resources(self):
        (self.agent / 'settings.json').write_text(json.dumps({
            'theme': 'light', 'packages': ['/tools/node_modules/@gotgenes/pi-permission-system'], 'skills': ['stale'],
            'pi-cliproxyapi-provider': {'userKey': True, 'gpt56ContextWindow': 'stale'},
            'retry': {'baseDelayMs': 1000, 'maxRetries': 3, 'provider': {'timeoutMs': 5000, 'maxRetries': 100}}}))
        self.write()
        settings = json.loads((self.agent / 'settings.json').read_text())
        self.assertEqual(settings['theme'], 'light')
        self.assertEqual(settings['skills'], ['!**/.agents/skills/ponytail/**', str(self.home / 'tstack/skills')])
        self.assertEqual(settings['pi-cliproxyapi-provider'], {'userKey': True, 'gpt56ContextWindow': 'canonical'})
        self.assertEqual(settings['retry'], {'baseDelayMs': 1000, 'maxRetries': 2024, 'maxAgentDelayMs': 300000, 'provider': {
            'timeoutMs': 5000, 'maxRetries': 0}})
        self.assertTrue(Path(settings['extensions'][0]).is_file())
        self.assertEqual(settings['httpIdleTimeoutMs'], 600000)
        self.assertEqual(settings['packages'], [
            '/tools/node_modules/pi-cliproxyapi-provider',
            '/tools/node_modules/@spences10/pi-redact',
            '/tools/node_modules/@juicesharp/rpiv-todo',
            '/tools/node_modules/@juicesharp/rpiv-ask-user-question',
            '/tools/node_modules/superpowers',
            '/tools/node_modules/@dietrichgebert/ponytail',
            '/tools/node_modules/not-enough-retry',
            '/tools/node_modules/pi-t3code-sticky-prefix',
            '/tools/node_modules/@jangmanj/pi-mcp-ext', self.safety])
        before = {p.relative_to(self.agent): p.read_bytes() for p in self.agent.rglob('*') if p.is_file()}
        self.write()
        self.assertEqual(before, {p.relative_to(self.agent): p.read_bytes() for p in self.agent.rglob('*') if p.is_file()})

    def test_textgen_provider_uses_anthropic_root_and_environment_key(self):
        self.write('http://proxy.test///')
        path = self.agent / 'models.json'
        self.assertTrue(path.exists(), 'Text generation provider is missing')
        self.assertEqual(json.loads(path.read_text()), {'providers': {
            'cliproxy': {'modelOverrides': {'claude-haiku-5-5': {'contextWindow': 100000}, 'local-qwen4-35b-a3b': {'contextWindow': 204800}}},
            'cliproxy-textgen': {
            'baseUrl': 'http://proxy.test', 'api': 'anthropic-messages',
            'apiKey': '$CLIPROXYAPI_API_KEY', 'models': [{
                'id': f'claude-{family.lower()}-5-5', 'name': f'Claude {family} 5.5 (text generation)',
                'reasoning': True, 'input': ['text'], 'contextWindow': 1000000,
                'maxTokens': 128000, 'compat': {'forceAdaptiveThinking': True}}
                for family in ('Sonnet', 'Haiku')]}}})
        self.assertNotIn('fake-key', path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_textgen_replaces_only_owned_provider(self):
        path = self.agent / 'models.json'
        other = {'baseUrl': 'http://other.test', 'models': [{'id': 'user-model'}]}
        path.write_text(json.dumps({'userKey': ['keep'], 'providers': {
            'other': other, 'cliproxy-textgen': {'models': [{'id': 'stale'}]}}}))
        self.write()
        data = json.loads(path.read_text())
        self.assertEqual(data['userKey'], ['keep'])
        self.assertEqual(set(data['providers']), {'other', 'cliproxy', 'cliproxy-textgen'})
        self.assertEqual(data['providers']['other'], other)
        self.assertEqual([model['id'] for model in data['providers']['cliproxy-textgen']['models']],
                         ['claude-sonnet-5-5', 'claude-haiku-5-5'])
        before = path.read_bytes()
        self.write()
        self.assertEqual(path.read_bytes(), before)

    def test_haiku_override_preserves_other_cliproxy_settings(self):
        path = self.agent / 'models.json'
        path.write_text(json.dumps({'providers': {'cliproxy': {
            'baseUrl': 'http://custom.test', 'userKey': ['keep'], 'modelOverrides': {
                'claude-opus-5-5': {'contextWindow': 512000},
                'claude-haiku-5-5': {'contextWindow': 1000000}}}}}))
        self.write()
        self.assertEqual(json.loads(path.read_text())['providers']['cliproxy'], {
            'baseUrl': 'http://custom.test', 'userKey': ['keep'], 'modelOverrides': {
                'claude-opus-5-5': {'contextWindow': 512000},
                'claude-haiku-5-5': {'contextWindow': 100000}, 'local-qwen4-35b-a3b': {'contextWindow': 204800}}})
        before = path.read_bytes()
        self.write()
        self.assertEqual(path.read_bytes(), before)

    def test_textgen_atomic_write_replaces_symlink_without_changing_target(self):
        target = self.home / 'user-models.json'
        original = '{"userKey": "keep"}\n'
        target.write_text(original)
        path = self.agent / 'models.json'
        path.symlink_to(target)
        self.write()
        self.assertFalse(path.is_symlink())
        self.assertEqual(target.read_text(), original)
        self.assertIn('cliproxy-textgen', json.loads(path.read_text())['providers'])
        self.assertFalse(list(self.agent.glob('.pi-setup-*')))

    def test_empty_or_unset_base_url_warns_and_does_not_touch_models(self):
        path = self.agent / 'models.json'
        provider = self.agent / 'pi-cliproxyapi-provider/config.json'
        for base_url in ['', None]:
            for existing in [False, True]:
                with self.subTest(base_url=base_url, existing=existing):
                    path.unlink(missing_ok=True)
                    provider.unlink(missing_ok=True)
                    if existing:
                        path.write_text('{"userKey": "keep"}\n')
                        before = path.stat()
                        provider.parent.mkdir(parents=True, exist_ok=True)
                        provider.write_text('{"previous": true}\n')
                    environment = {} if base_url is None else {'ANTHROPIC_BASE_URL': base_url}
                    with patch.dict(os.environ, environment, clear=True):
                        with contextlib.redirect_stderr(io.StringIO()) as errors:
                            self.setup.write(self.home, self.safety, self.ssh)
                    self.assertEqual(self.proxy_requests(), [])
                    self.assertIn('pi-setup: ANTHROPIC_BASE_URL is empty; previous models.json kept', errors.getvalue())
                    self.assertIn('pi-setup: ANTHROPIC_BASE_URL is empty; previous provider config kept', errors.getvalue())
                    self.assertEqual(path.exists(), existing)
                    self.assertEqual(provider.exists(), existing)
                    if existing:
                        self.assertEqual(provider.read_text(), '{"previous": true}\n')
                        self.assertEqual(path.read_text(), '{"userKey": "keep"}\n')
                        after = path.stat()
                        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
                    self.assertTrue((self.agent / 'settings.json').exists())
                    self.assertTrue((self.agent / 'AGENTS.md').exists())

    def test_setup_does_not_create_permission_policy(self):
        self.write()
        self.assertFalse((self.agent / 'extensions/pi-permission-system/config.json').exists())
        self.assertFalse((self.agent / 'pi-permissions.jsonc').exists())

    def test_stale_permission_policies_remain_inert_across_restarts(self):
        paths = [self.agent / 'extensions/pi-permission-system/config.json',
                 self.agent / 'pi-permissions.jsonc']
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"permission": "ask"}')
        for boot in range(3):
            self.write()
            settings = json.loads((self.agent / 'settings.json').read_text())
            self.assertFalse(any('pi-permission-system' in package for package in settings['packages']))
            self.assertIn('/tools/node_modules/@spences10/pi-redact', settings['packages'])
            self.assertIn(self.safety, settings['packages'])
            for path in paths:
                self.assertEqual(path.read_text(), '{"permission": "ask"}')

    def test_instructions_replace_symlink_without_changing_bundle(self):
        source = self.home / '.claude/AGENTS.md'
        (self.agent / 'AGENTS.md').symlink_to(source)
        self.write()
        self.assertEqual(source.read_text(), 'Bundle instructions\n')
        self.assertEqual((self.agent / 'AGENTS.md').read_text(), 'Bundle instructions\n\nSSH instructions\n')
        self.ssh.unlink()
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.write()
        self.assertIn('previous AGENTS.md kept', errors.getvalue())
        self.assertEqual((self.agent / 'AGENTS.md').read_text(), 'Bundle instructions\n\nSSH instructions\n')

    def test_wrapper_transfers_credentials_unsets_direct_auth_and_forwards_args(self):
        binary = self.home / 'fake-pi'
        binary.write_text('''#!/usr/bin/env python3
import json, os, sys
assert 'ANTHROPIC_AUTH_TOKEN' not in os.environ
assert os.environ['CLIPROXYAPI_API_KEY'] == 'fake-key'
assert os.environ['CLIPROXYAPI_BASE_URL'] == 'http://127.0.0.1:9/v1'
assert os.environ['CLIPROXYAPI_PROVIDER_NAME'] == 'cliproxy'
assert sys.argv[1:] == ['--mode', 'rpc', 'argument with spaces']
print('wrapper OK')
''')
        binary.chmod(0o700)
        wrapper = self.home / 'pi.sh'
        wrapper.write_text((ROOT / 'isolated-pi.sh').read_text()
                           .replace('/tools/node_modules/.bin/pi', str(binary)))
        result = subprocess.run(['bash', str(wrapper), '--mode', 'rpc', 'argument with spaces'],
                                env={**os.environ, 'ANTHROPIC_AUTH_TOKEN': 'fake-key',
                                     'ANTHROPIC_BASE_URL': 'http://127.0.0.1:9/', 'HOME': str(self.home)},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'wrapper OK\n')
        environment = {**os.environ, 'ANTHROPIC_AUTH_TOKEN': 'fake-key',
                       'ANTHROPIC_BASE_URL': 'http://127.0.0.1:9/'}
        environment.pop('HOME', None)
        result = subprocess.run(['bash', str(wrapper), '--mode', 'rpc', 'argument with spaces'],
                                env=environment, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'wrapper OK\n')
        for name in ['ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL']:
            environment = {**os.environ, 'ANTHROPIC_AUTH_TOKEN': 'fake-key',
                           'ANTHROPIC_BASE_URL': 'http://127.0.0.1:9/', 'HOME': str(self.home)}
            environment.pop(name)
            result = subprocess.run(['bash', str(wrapper)], env=environment,
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(name, result.stderr)

    def test_setup_errors_identify_action_and_failure(self):
        settings = self.agent / 'settings.json'
        settings.write_text('{broken')
        result = subprocess.run(['python3', str(ROOT / 'pi-setup.py'), 'write',
                                 str(self.home), self.safety], capture_output=True, text=True,
                                env={**os.environ, 'ANTHROPIC_BASE_URL': ''})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pi-setup write: JSONDecodeError:', result.stderr)

    def test_three_boots_converge_with_legacy_pi_instructions(self):
        private = load('private-config')
        payload = json.dumps({'sourceHome': '/fixture', 'files': {
            'instructions.md': {'data': base64.b64encode(b'Fixture instructions').decode(), 'executable': False},
            'skills/test/SKILL.md': {'data': base64.b64encode(b'Fixture skill').decode(), 'executable': False}}})
        for initial in ['fresh', 'symlink', 'file-and-backup', 'backup-only']:
            with self.subTest(initial=initial), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                agent = home / '.pi/agent'
                agent.mkdir(parents=True)
                instructions = agent / 'AGENTS.md'
                backup = agent / 'AGENTS.md.before-git'
                if initial == 'symlink':
                    instructions.symlink_to(home / '.claude/AGENTS.md')
                if initial == 'file-and-backup':
                    instructions.write_text('Stale combined instructions')
                if initial in ['file-and-backup', 'backup-only']:
                    backup.write_text('Previous migration backup')
                for boot in range(3):
                    private.install(payload.encode(), home)
                    self.setup.write(home, self.safety, self.ssh)
                    self.assertFalse(instructions.is_symlink(), (initial, boot))
                    self.assertEqual(instructions.read_text(), 'Fixture instructions\nSSH instructions\n')
                    if initial in ['file-and-backup', 'backup-only']:
                        self.assertEqual(backup.read_text(), 'Previous migration backup')
                    else:
                        self.assertFalse(backup.exists())

    def test_hub_pi_preserves_custom_servers_and_removes_legacy(self):
        hub = load('hub_clients')
        result = hub.pi({'mcpServers': {'mine': {'url': 'https://mine'}, 'keepass': {},
                        'old': {'command': 'keepass-remote.sh'}}, 'user': True},
                        'https://hub/', 'MCP_HUB_TOKEN')
        self.assertEqual(set(result['mcpServers']), set(hub.SERVERS) | {'mine'})
        self.assertEqual(result['mcpServers']['vaultwarden'], {
            'url': 'https://hub/vaultwarden', 'headers': {'Authorization': 'Bearer ${MCP_HUB_TOKEN}'}})
        self.assertTrue(result['user'])
        before = copy.deepcopy(result)
        self.assertEqual(hub.pi(copy.deepcopy(result), 'https://hub', 'MCP_HUB_TOKEN'), before)
        self.assertEqual(result, before)


class PackageTests(unittest.TestCase):
    def test_list_requires_every_registered_package_as_a_complete_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            agent = home / '.pi/agent'
            agent.mkdir(parents=True)
            package = home / 'pkg'
            package.mkdir()
            safety = home / 'index.js'
            safety.touch()
            (agent / 'settings.json').write_text(json.dumps({'packages': [str(package), str(safety)]}))
            command = ['python3', str(ROOT / 'pi-setup.py'), 'check-packages', str(home)]
            for listing, success in [(f'User packages:\n  {package}\n    {package}\n  {safety}\n    {safety}\n', True),
                                     (f'  {package}-extra\n  {safety}\n', False),
                                     (f'  {package}\n', False)]:
                result = subprocess.run(command, input=listing, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, success, result.stderr)
                if not success:
                    missing = package if '-extra' in listing else safety
                    self.assertIn(str(missing), result.stderr)
                    self.assertLess(result.stderr.index(str(missing)),
                                    result.stderr.index('pi-setup check-packages: ValueError:'))

    def test_real_pi_listing_rejects_missing_directory_or_file(self):
        listing = '''User packages:
  /fixture/provider
    /fixture/provider
  /fixture/real
    /fixture/real
  /fixture/missing
'''
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            agent = home / '.pi/agent'
            agent.mkdir(parents=True)
            provider = home / 'provider'
            provider.mkdir()
            real = home / 'real'
            real.mkdir()
            for missing in [home / 'missing', home / 'index.js']:
                with self.subTest(missing=missing.name):
                    fixture = listing.replace('/fixture/provider', str(provider))
                    fixture = fixture.replace('/fixture/real', str(real))
                    fixture = fixture.replace('/fixture/missing', str(missing))
                    (agent / 'settings.json').write_text(json.dumps({
                        'packages': [str(provider), str(real), str(missing)]}))
                    command = ['python3', str(ROOT / 'pi-setup.py'), 'check-packages', str(home)]
                    result = subprocess.run(command, input=fixture, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(str(missing), result.stderr)
                    self.assertLess(result.stderr.index(str(missing)),
                                    result.stderr.index('pi-setup check-packages: ValueError:'))
                    if missing.suffix:
                        missing.touch()
                    else:
                        missing.mkdir()
                    result = subprocess.run(command, input=fixture, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
