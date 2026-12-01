from contextlib import closing
import json
import http.client
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from route.check import check
from route.cli import Session, execute
from route.models import eligible, selection
from route.relay import control
from route.settings import config
from tests.combined import Fixture
from tests.fixture import free_port, provider


class SetupTest(unittest.TestCase):
    def setUp(self):
        # Unit profiles never inherit the developer's real account or client version.
        self.enterContext(patch('route.picker.installed_clients', return_value=[]))
        self.enterContext(patch('route.picker.client_catalog.verify'))
        self.enterContext(patch('route.picker.desktop_clients', return_value=()))
        self.enterContext(patch('route.picker.client_version', return_value='0.171.0'))
        self.enterContext(patch('route.picker.native_login', return_value=False))

    def test_model_subsets(self):
        catalog = json.loads(subprocess.check_output(['codex', 'debug', 'models', '--bundled']))
        sample = catalog['models'][0]
        catalog['models'] += [dict(sample, slug='gpt-7-test'), dict(sample, slug='gpt-8-test', shell_type='disabled')]
        ids = ['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6-luna', 'gpt-6.1-terra', 'gpt-7-test', 'gpt-8-test', 'gpt-5.5', 'gpt-7-absent']
        result = eligible({'data': [{'id': m} for m in ids]}, catalog)
        self.assertEqual({m['slug'] for m in result['models']}, set(ids[:5]))
        self.assertEqual(selection(result, None, None), ('gpt-6.2-sol', 'medium'))
        self.assertEqual(selection(result, 'gpt-6.2-astra', 'high'), ('gpt-6.2-astra', 'high'))
        other = eligible({'data': [{'id': 'gpt-6-luna'}]}, catalog)
        self.assertIsNone(selection(other, None, None))
        self.assertFalse(eligible({'data': []}, catalog)['models'])

    def test_connection_challenge(self):
        calls = []

        def upstream(h, raw):
            req = json.loads(raw)
            calls.append(req)
            if len(calls) == 1:
                output = [{'type': 'function_call', 'name': 'route_setup', 'call_id': 'challenge', 'arguments': '{}'}]
            else:
                result = req['input'][-1]
                output = [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': result['output']}]}]
            h.start()
            h.event('response.completed', response={'output': output})

        with provider(upstream) as port:
            check(port, 'dummy', 'gpt-6.2-sol', 'medium')
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]['input'][-1]['call_id'], 'challenge')
        self.assertEqual(len(calls[1]['input'][-1]['output']), 48)

    def test_first_run_key_and_default_selection(self):
        for native, file_auth in ((False, False), (True, False), (True, True)):
            with self.subTest(native=native, file_auth=file_auth), tempfile.TemporaryDirectory() as d, \
                    patch.dict(os.environ, ROUTE_HOME=d, CODEX_HOME=d), patch('route.cli.PORT', free_port()), \
                    patch('route.cli.discover') as discover, patch('route.cli.vault') as store, patch('route.cli.check') as probe:
                discover.return_value = {'models': [{'slug': 'gpt-6.2-sol',
                        'supported_reasoning_levels': [{'effort': 'medium'}], 'default_reasoning_level': 'medium'}]}
                session = Session()
                session.load()
                prompt = Mock()
                try:
                    (Path(d) / 'config.toml').write_text('model = "gpt-6.2-astra"\n')
                    if file_auth:
                        auth_file = Path(d) / 'auth.json'
                        auth_file.write_text(json.dumps({'tokens': {
                            'access_token': 'fixture-native', 'account_id': 'fixture-workspace'}}))
                        auth_file.chmod(0o600)
                    with patch('route.picker.native_login', return_value=native):
                        execute(session, 'connect', prompt, initial_key='fixture-key')
                    settings = config()
                    self.assertEqual(settings['model_provider'], 'openai' if file_auth else 'route-combined')
                    self.assertEqual('openai_base_url' in settings, file_auth)
                    if file_auth:
                        self.assertEqual(settings['openai_base_url'], settings['model_providers']['route-combined']['base_url'])
                    self.assertEqual(config()['model'], 'gpt-6.2-astra' if native else 'route-gpt-6.2-sol')
                    self.assertIn('route_images', config()['mcp_servers'])
                    self.assertEqual(store.return_value.set_password.call_args.args[-1], 'fixture-key')
                    probe.assert_called_once()
                    prompt.text.assert_not_called()
                    prompt.yes.assert_not_called()
                finally:
                    session.stop()
                self.assertNotIn('openai_base_url', config())

    def test_lifecycle(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as d, patch.dict(os.environ, ROUTE_HOME=d, CODEX_HOME=d), \
                patch('route.cli.PORT', free_port()), patch('route.cli.discover') as discover, \
                patch('route.cli.vault') as store, patch('route.cli.check') as probe:
            discover.return_value = {'models': [{'slug': 'gpt-6.2-sol', 'supported_reasoning_levels': [{'effort': 'medium'}], 'default_reasoning_level': 'medium'}]}
            store.return_value.get_password.return_value = 'saved'
            p = Mock()
            p.text.return_value = 'dummy-secret'
            p.yes.return_value = True
            s = Session()
            s.load()
            try:
                execute(s, 'connect', p)
                first = s.credential.read_text()
                self.assertEqual(config()['model_provider'], 'route-combined')
                for name in ('state.json', 'config.toml', 'models.json'):
                    data = (Path(d) / name).read_text()
                    self.assertNotIn(first, data)
                    self.assertNotIn('dummy-secret', data)
                path = Path(d) / 'config.toml'
                path.write_text(path.read_text().replace('model = "route-gpt-6.2-sol"', 'model = "user-edit"'))
                execute(s, 'disconnect', p)
                self.assertNotIn('model_provider', config())
                self.assertEqual(config()['model'], 'user-edit')
                self.assertFalse(s.active())
                self.assertFalse(s.credential.exists())
                execute(s, 'login', p)
                self.assertFalse(s.active())
                execute(s, 'reconnect', p)
                self.assertNotEqual(s.credential.read_text(), first)
                from route.cli import PORT
                conn = http.client.HTTPConnection('127.0.0.1', PORT, timeout=2)
                try:
                    conn.request('POST', '/v1/responses', b'{}', {'Authorization': 'Bearer ' + first})
                    self.assertEqual(conn.getresponse().status, 401)
                finally:
                    conn.close()
                self.assertEqual(probe.call_count, 1)
                execute(s, 'forget', p)
                store.return_value.delete_password.assert_called_once()
                self.assertFalse(s.active())
            finally:
                s.stop()

    def test_native_endpoint_survives_relay_loss_and_disconnect(self):
        version = '0.171.0'
        model = 'gpt-6.2-sol'
        row = {'slug': model, 'supported_reasoning_levels': [{'effort': 'medium'}]}
        native = Fixture(row, '')
        native.reply = Mock(return_value={'type': 'message', 'role': 'assistant', 'content': []})
        headers = {'Authorization': 'Bearer fixture-native', 'ChatGPT-Account-ID': 'fixture-workspace',
                   'Content-Type': 'application/json', 'Version': version}

        with tempfile.TemporaryDirectory() as d, native.upstream('native') as upstream, \
                patch.dict(os.environ, ROUTE_HOME=d, CODEX_HOME=d), patch('route.cli.PORT', free_port()), \
                patch('route.picker.NATIVE_URL', upstream), patch('route.picker.native_login', return_value=True), \
                patch('route.cli.discover', return_value={'models': [row]}), patch('route.cli.check'), \
                patch('route.cli.vault') as store:
            store.return_value.get_password.return_value = 'fixture-route'
            auth = Path(d) / 'auth.json'
            auth.write_text(json.dumps({'tokens': {'access_token': 'fixture-native', 'account_id': 'fixture-workspace'}}))
            auth.chmod(0o600)
            session = Session()
            session.load()
            prompt = Mock()

            def request(method, path, slug=None, request_headers=headers):
                with closing(http.client.HTTPConnection('127.0.0.1', cached_port, timeout=3)) as connection:
                    connection.request(method, path, json.dumps({'model': slug}) if slug else None,
                                       request_headers)
                    response = connection.getresponse()
                    return response.status, response.read()

            try:
                execute(session, 'connect', prompt, initial_key='fixture-route')
                cached_port = session.state['picker_port']
                old_lease = (session.home / 'picker.token').read_text()
                self.assertEqual(execute(session, 'status', prompt), 'Connected.')
                self.assertEqual(request('POST', '/v1/responses', model)[0], 200)

                control(session.admin, '/stop')
                for _ in range(100):
                    if not session.active():
                        break
                    time.sleep(.02)
                self.assertFalse(session.active())
                self.assertIn('Project relay is unavailable', execute(session, 'status', prompt))
                self.assertEqual(request('POST', '/v1/responses', model)[0], 200)
                self.assertEqual(request('POST', '/v1/responses', 'route-' + model)[0], 502)

                execute(session, 'disconnect', prompt)
                self.assertTrue(execute(session, 'status', prompt).startswith('Disconnected.'))
                self.assertNotIn('openai_base_url', config())
                self.assertEqual(request('POST', '/v1/responses', model)[0], 200)
                status, body = request('GET', f'/v1/models?client_version={version}')
                self.assertEqual(status, 200)
                self.assertEqual([m['slug'] for m in json.loads(body)['models']], [model])
                self.assertEqual(request('POST', '/v1/responses', 'route-' + model)[0], 503)
                self.assertEqual(request('GET', f'/v1/models?client_version={version}',
                                         request_headers={'X-Route-Token': 'Bearer ' + old_lease})[0], 401)
                self.assertEqual(native.reply.call_count, 3)
                self.assertFalse(native.errors)

                execute(session, 'reconnect', prompt)
                self.assertEqual(session.state['picker_port'], cached_port)
                self.assertNotEqual((session.home / 'picker.token').read_text(), old_lease)
                status, body = request('GET', f'/v1/models?client_version={version}')
                self.assertEqual(status, 200)
                self.assertEqual([m['slug'] for m in json.loads(body)['models']], [model, 'route-' + model])

                def stop_relay(admin, path):
                    self.assertNotIn('openai_base_url', config())
                    self.assertFalse((session.home / 'picker.token').exists())
                    return control(admin, path)

                with patch('route.cli.control', side_effect=stop_relay):
                    execute(session, 'disconnect', prompt)
                self.assertFalse(session.active())
                self.assertEqual(request('POST', '/v1/responses', model)[0], 200)
            finally:
                session.stop()

    def test_status_and_reconnect_when_only_the_gateway_has_stopped(self):
        from route.picker import start_gateway

        row = {'slug': 'gpt-6.2-sol', 'supported_reasoning_levels': [{'effort': 'medium'}]}
        with tempfile.TemporaryDirectory(dir=None if os.name == 'nt' else '/tmp') as root, patch.dict(os.environ, ROUTE_HOME=root, CODEX_HOME=root), \
                patch('route.cli.PORT', free_port()), patch('route.cli.vault'), \
                patch('route.cli.discover', return_value={'models': [row]}), patch('route.cli.check') as check:
            session = Session()
            session.load()
            children = []

            def start(sock, cfg):
                child, port = start_gateway(sock, cfg)
                children.append(child)
                return child, port

            with patch('route.picker.start_gateway', side_effect=start):
                try:
                    execute(session, 'connect', Mock(), initial_key='fixture-route')
                    self.assertEqual(execute(session, 'status', None), 'Connected.')
                    children[0].terminate()
                    children[0].wait(timeout=5)
                    self.assertTrue(session.active())
                    self.assertIn('model gateway is unavailable', execute(session, 'status', None))
                    execute(session, 'reconnect', Mock())
                    self.assertEqual(execute(session, 'status', None), 'Connected.')
                    self.assertEqual(len(children), 2)
                    check.assert_called_once()
                finally:
                    session.stop()
                    for child in children:
                        if child.poll() is None:
                            child.terminate()
                        child.wait(timeout=5)

    def test_rejected_replacement_and_session_only(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as d, patch.dict(os.environ, ROUTE_HOME=d, CODEX_HOME=d), \
                patch('route.cli.PORT', free_port()), patch('route.cli.discover') as discover, \
                patch('route.cli.vault') as store, patch('route.cli.check') as probe:
            discover.return_value = {'models': [{'slug': 'gpt-6.2-sol', 'supported_reasoning_levels': [{'effort': 'medium'}], 'default_reasoning_level': 'medium'}]}
            p = Mock()
            p.text.side_effect = ['initial', 'rejected', 'temporary', 'fresh']
            p.yes.return_value = True
            s = Session()
            s.load()
            try:
                execute(s, 'connect', p)
                discover.side_effect = RuntimeError('Rejected')
                with self.assertRaisesRegex(RuntimeError, 'Rejected'):
                    execute(s, 'replace', p)
                self.assertEqual(discover.call_args.args, ('rejected',))
                self.assertEqual(store.return_value.set_password.call_args.args[-1], 'rejected')
                self.assertEqual(probe.call_count, 1)
                self.assertEqual(json.loads((s.home / 'models.json').read_text()), {'models': []})
                discover.side_effect = None
                store.return_value.set_password.side_effect = RuntimeError('Store unavailable')
                execute(s, 'replace', p)
                execute(s, 'disconnect', p)
                execute(s, 'login', p)
                self.assertFalse(s.active())
                execute(s, 'reconnect', p)
                self.assertEqual(discover.call_args.args, ('fresh',))
                store.return_value.get_password.assert_not_called()
            finally:
                s.stop()
