"""Drive a stock Codex client using settings written by the production setup."""
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from route.cli import Session, execute
from route.picker import desktop_clients
from route.relay import Relay
from route.settings import change, config, write
from tests.combined import ASTRA, Client, Fixture, SOL
from tests.fixture import free_port


class InstalledPickerTest(unittest.TestCase):
    def test_native_chat_after_project_quota_and_terminal_disconnect(self):
        cli = Path(shutil.which('codex'))
        for binary in dict.fromkeys([cli, *(app for app in desktop_clients() if app.is_file())]):
            with self.subTest(client=str(binary)), tempfile.TemporaryDirectory(dir=None if os.name == 'nt' else '/tmp') as tmp:
                self.check_native_chat(binary, Path(tmp))

    def check_native_chat(self, binary, root):
        project, home = root / 'project', root / 'codex'
        project.mkdir()
        home.mkdir()
        # Stock Codex reads a file-backed ChatGPT identity. All credentials belong to the loopback fixture.
        claims = {'sub': 'fixture-user', 'https://api.openai.com/auth': {'chatgpt_account_id': 'fixture-workspace'}}
        encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')
        write(home / 'auth.json', json.dumps({'auth_mode': 'chatgpt',
              'tokens': {'id_token': 'eyJhbGciOiJub25lIn0.' + encoded + '.fixture', 'access_token': 'fixture-native',
                         'refresh_token': 'fixture-refresh', 'account_id': 'fixture-workspace'},
              'last_refresh': datetime.now(timezone.utc).isoformat()}))
        write(home / 'config.toml', 'cli_auth_credentials_store = "file"\nmodel = "gpt-6.2-sol"\n')
        bundled = json.loads(subprocess.check_output([binary, 'debug', 'models', '--bundled']))
        row = next(item for item in bundled['models'] if item['slug'] == SOL)
        row.pop('tool_mode', None)
        row['use_responses_lite'] = False
        nonce = secrets.token_hex(16)
        fixture = Fixture(row, nonce)
        port = free_port()
        env = {key: os.environ[key] for key in ('PATH', 'SystemRoot', 'ComSpec', 'PATHEXT', 'TEMP', 'TMP') if key in os.environ}
        env.update(HOME=str(root), USERPROFILE=str(root), CODEX_HOME=str(home), ROUTE_HOME=str(root / 'r'),
                   LOCALAPPDATA=str(root / 'local'), APPDATA=str(root / 'roaming'),
                   HTTPS_PROXY='http://127.0.0.1:1', HTTP_PROXY='http://127.0.0.1:1', NO_PROXY='localhost,127.0.0.1')
        with patch.dict(os.environ, {k: env[k] for k in ('HOME', 'USERPROFILE', 'CODEX_HOME', 'ROUTE_HOME')}), \
                fixture.upstream('native') as native, fixture.upstream('route') as paid, \
                patch('route.picker.NATIVE_URL', native), patch('route.cli.PORT', port), patch('route.cli.vault'), \
                patch('route.cli.Relay', side_effect=lambda p, key, **kw: Relay(p, key, origin=paid.split('/')[2], **kw)), \
                patch('route.cli.discover', return_value={'models': [row]}), patch('route.cli.check'):
            session = Session()
            session.load()
            try:
                execute(session, 'connect', Mock(), initial_key='fixture-route')
                self.assertEqual(config()['model_provider'], 'openai')
                with Client(binary, home, project, env=env) as client:
                    info = client.rpc('thread/start', {'cwd': str(project), 'approvalPolicy': 'never', 'sandbox': 'workspace-write'})
                    thread = info['thread']['id']
                    self.assertEqual(info['modelProvider'], 'openai')
                    fixture.stage_is('remember')
                    client.turn(thread, SOL, 'Remember this value: ' + nonce)
                    fixture.stage_is('funded')
                    client.turn(thread, 'route-' + SOL, 'Confirm you have the value.')
                    fixture.stage_is('exhausted')
                    with self.assertRaisesRegex(RuntimeError, '(?i)quota|billing|credit'):
                        client.turn(thread, 'route-' + SOL, 'Continue.')
                    attempted = [(account, model) for account, model, stage in fixture.calls if stage == 'exhausted']
                    self.assertTrue(attempted)
                    self.assertEqual(set(attempted), {('route', SOL)})
                    self.assertEqual(execute(session, 'status', None), 'Connected.')
                    stopped = subprocess.check_output([sys.executable, '-I', '-m', 'route.cli', 'disconnect'], env=env, text=True)
                    self.assertTrue(stopped.startswith('Disconnected.'))
                    self.assertNotIn('openai_base_url', config())
                    fixture.stage_is('after-quota')
                    self.assertIn(nonce, client.turn(thread, SOL, 'What was the original value?'))
                    self.assertEqual(fixture.calls[-1], ('native', SOL, 'after-quota'))
                    self.assertFalse(fixture.errors)
            finally:
                session.load()
                session.stop()

    def test_upgrade_and_switch_accounts(self):
        codex = shutil.which('codex')
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
            root = Path(tmp)
            project = root / 'project'
            project.mkdir()
            home = root / 'codex'
            home.mkdir()
            (home / 'auth.json').write_text(json.dumps({'OPENAI_API_KEY': 'fixture-native'}))
            (home / 'config.toml').write_text('model = "gpt-6.2-sol"\nmodel_reasoning_effort = "medium"\n'
                                              'cli_auth_credentials_store = "file"\n')
            catalog = json.loads(subprocess.check_output([codex, 'debug', 'models', '--bundled']))
            selected = [row for row in catalog['models'] if row['slug'] in (SOL, ASTRA)]
            for row in selected:
                row.pop('tool_mode', None)
                row['use_responses_lite'] = False
            nonce = secrets.token_hex(16)
            (project / 'value').write_text(nonce)
            (project / 'actual').write_text('wrong')
            fixture = Fixture(next(row for row in selected if row['slug'] == SOL), nonce)
            port = free_port()
            with patch.dict(os.environ, CODEX_HOME=str(home), ROUTE_HOME=str(root/'r')), \
                    fixture.upstream('native') as native, fixture.upstream('route') as api, \
                    patch('route.picker.NATIVE_URL', native), patch('route.cli.PORT', port), \
                    patch('route.picker.native_login', return_value=True), patch('route.cli.check'):
                s = Session()
                s.load()
                s.state.update(model=ASTRA, effort='medium', intended=True)
                write(s.home/'models.json', json.dumps({'models': selected}))
                relay = Relay(port, 'fixture-route', origin=api.split('/')[2], admin=s.admin)
                write(s.credential, relay.token)
                try:
                    s.register()
                    change(s.state, s.file, {'model_provider': 'route', 'model': ASTRA,
                                             'model_catalog_json': str(s.home/'models.json')})
                    prompt = Mock()
                    execute(s, 'onboard', prompt)
                    prompt.yes.assert_not_called()
                    self.assertNotIn('model_catalog_json', config())
                    self.assertEqual(config()['model'], SOL)
                    with Client(codex, home, project) as client:
                        rows = client.rpc('model/list', {})['data']
                        self.assertIn(('route-' + ASTRA, 'Route 6.2 Astra'), [(r['model'], r['displayName']) for r in rows])
                        thread = client.rpc('thread/start', {'cwd': str(project), 'approvalPolicy': 'never',
                                                            'sandbox': 'workspace-write'})['thread']['id']
                        for stage, model in [('read', SOL), ('edit', 'route-' + SOL), ('recall', SOL)]:
                            fixture.stage_is(stage)
                            try:
                                reply = client.turn(thread, model, stage)
                            except RuntimeError as exc:
                                raise AssertionError((fixture.errors, fixture.calls, stage)) from exc
                        self.assertIn(nonce, reply)
                        self.assertEqual((project/'actual').read_text(), nonce)
                    self.assertFalse(fixture.errors)
                finally:
                    s.stop()
                    relay.close()
                self.assertNotIn('model_provider', config())
                self.assertEqual(config()['model'], SOL)
