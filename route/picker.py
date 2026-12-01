"""Start the combined gateway before registering its provider in Codex."""
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
from urllib.parse import urlencode

from . import client_catalog
from .models import branded_rows, codex_path, eligible
from .relay import CADDY, admin_socket
from .settings import change, config, config_path, write

PROVIDER = 'route-combined'
NATIVE_URL = 'https://chatgpt.com/backend-api/codex'


def client_version():
    return subprocess.check_output([codex_path(), '--version'], text=True).split()[-1].split('-')[0]


def native_login():
    codex = codex_path()
    login = subprocess.run([codex, 'login', 'status'], capture_output=True, text=True)
    return login.returncode == 0 and 'chatgpt' in (login.stdout + login.stderr).lower()


def native_auth_file(current):
    if current.get('cli_auth_credentials_store', 'file') not in ('file', 'auto'):
        return None
    path = config_path().with_name('auth.json')
    try:
        if os.name != 'nt':
            info = path.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                return None
        auth = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    tokens = auth.get('tokens') if isinstance(auth, dict) else None
    if (isinstance(tokens, dict) and auth.get('auth_mode', 'chatgpt') == 'chatgpt'
            and tokens.get('access_token') and tokens.get('account_id')):
        return str(path.resolve())
    return None


def desktop_clients():
    if sys.platform == 'darwin':
        return (Path('/Applications/Codex.app/Contents/Resources/codex'),
                Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'))
    if os.name == 'nt':
        programs = Path(os.environ['LOCALAPPDATA']) / 'Programs'
        return (programs / 'Codex/resources/codex.exe', programs / 'ChatGPT/resources/codex.exe')
    return (Path('/opt/Codex/resources/codex'),)


def binary_version(binary):
    return subprocess.check_output([binary, '--version'], text=True, timeout=10).split()[-1].split('-')[0]


def installed_clients(version, service):
    cli = Path(codex_path())
    clients = [('Codex CLI', cli, version)]
    for app in desktop_clients():
        if app.is_file():
            clients.append(('Codex Desktop', app, binary_version(app)))
    if service:
        running = service['appServerVersion'].split('-')[0]
        candidates = [path for _, path, version in clients if version == running]
        if service.get('managedCodexPath'):
            candidates.insert(0, Path(service['managedCodexPath']))
        binary = next((path for path in candidates if path.is_file() and binary_version(path) == running), None)
        if binary is None:
            raise RuntimeError('The running Codex service and its installed package disagree on the version')
        clients.append(('Codex service', binary, running))
    return clients


def provider_settings(base, helper, native):
    return dict(name='Route combined', wire_api='responses', base_url=base, model_catalog_url=base + '/models',
                requires_openai_auth=native, supports_websockets=False, request_max_retries=0, stream_max_retries=0,
                gateway_oauth=dict(delivery=dict(kind='header', name='X-Route-Token'),
                                   credential_export=dict(command=sys.executable, args=helper)))


def compatible_rows(binary, saved):
    accessible = saved.get('accessible_ids', [row['slug'] for row in saved['models']])
    ids = {'data': [{'id': slug} for slug in accessible]}
    bundled = json.loads(subprocess.check_output([binary, 'debug', 'models', '--bundled'], timeout=15))
    return branded_rows(eligible(ids, bundled)['models'])


def refresh_rows(session, requested):
    saved = json.loads((session.home / 'models.json').read_text())
    for _, binary, version in installed_clients(client_version(), client_catalog.daemon_info()):
        if requested == version:
            return compatible_rows(binary, saved)
    raise RuntimeError('Requested Codex version is not installed')


def check_catalog(port, version, token, rows):
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as connection:
        query = urlencode({'client_version': version})
        connection.request('GET', '/v1/models?' + query, headers={'X-Route-Token': 'Bearer ' + token})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f'Combined gateway rejected the catalog check (HTTP {response.status})')
        staged = json.load(response)['models']
    if [row['slug'] for row in staged] != [row['slug'] for row in rows]:
        raise RuntimeError('Combined gateway returned an unexpected model catalog')


def gateway_port_at(sock):
    try:
        port = int(sock.with_suffix('.port').read_text())
    except (OSError, ValueError):
        return None
    return port if 0 < port <= 65535 else None


def gateway_status(state):
    """Probe the recorded loopback listener without sending credentials or contacting an upstream."""
    port, name = state.get('picker_port'), state.get('picker_socket')
    if type(port) is not int or not 0 < port <= 65535:
        return None
    if not isinstance(name, str) or not re.fullmatch(r'g[0-9a-f]{6}', name):
        return None
    try:
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=1)) as connection:
            connection.request('HEAD', '/health')
            response = connection.getresponse()
            if response.getheader('X-Route-Gateway') == name and response.status in (204, 503):
                return response.status
    except (OSError, http.client.HTTPException):
        pass
    return None


def configure_gateway(sock, cfg):
    try:
        with closing(http.client.HTTPConnection('localhost', timeout=5)) as connection:
            connection.sock = admin_socket(sock.with_suffix('.control'))
            connection.request('POST', '/configure', json.dumps(cfg), {'Content-Type': 'application/json'})
            return connection.getresponse().status == 204
    except (OSError, http.client.HTTPException):
        return False


def start_gateway(sock, cfg):
    binary = CADDY.with_name('dispatcher.exe' if os.name == 'nt' else 'dispatcher')
    # The relay can stop without taking the listening address away from native chats.
    child = subprocess.Popen([binary], cwd=binary.parent, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=os.name != 'nt',
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    try:
        child.stdin.write(json.dumps(cfg).encode())
        child.stdin.close()
        for _ in range(300):
            if child.poll() is not None:
                raise RuntimeError('Combined model gateway failed to start')
            if port := gateway_port_at(sock):
                return child, port
            time.sleep(.01)
        raise RuntimeError('Combined model gateway timed out')
    except BaseException:
        child.terminate()
        child.wait()
        raise


def install(session, port, helper):
    current = config()
    if current.get('model_provider', 'openai') not in ('openai', 'route', PROVIDER):
        raise RuntimeError('Combined picker requires the native Codex provider or a previous Route installation')
    journal = session.state.get('journal', {})
    catalog_override = current.get('model_catalog_json')
    provider_key = 'model_providers.' + PROVIDER
    if PROVIDER in current.get('model_providers', {}) and provider_key not in journal:
        raise RuntimeError('An existing route-combined provider controls the Codex picker')
    if journal.get('model_catalog_json', [None])[0]:
        raise RuntimeError('A pre-existing custom catalog must be resolved before combining the native models')
    if catalog_override and journal.get('model_catalog_json', [None, None])[1] != catalog_override:
        raise RuntimeError('An existing model_catalog_json setting controls the Codex picker')
    version = client_version()
    native = native_login()
    auth_file = native_auth_file(current) if native else None
    if auth_file and current.get('openai_base_url') not in (None, journal.get('openai_base_url', [None, None])[1]):
        raise RuntimeError('An existing openai_base_url controls native Codex requests')
    default_provider = 'openai' if auth_file else PROVIDER
    saved = json.loads((session.home / 'models.json').read_text())
    rows = compatible_rows(Path(codex_path()), saved) if 'accessible_ids' in saved else branded_rows(saved['models'])
    token = secrets.token_urlsafe()
    sock = session.home / ('g' + secrets.token_hex(3))
    lease = session.home / 'picker.token'
    legacy_token = session.credential.read_text()
    cfg = dict(Socket=str(sock), Lease=str(lease), GatewayToken=token, RouteKey=legacy_token,
               NativeURL=NATIVE_URL, RouteURL=f'http://127.0.0.1:{port}/v1',
               NativeAuthFile=auth_file or '', RelayAdmin=str(session.admin), Loopback=True, Catalogs={version: rows})
    service = client_catalog.daemon_info()
    clients = installed_clients(version, service)
    cfg['CatalogCommand'] = [sys.executable, *helper[:-1], 'catalog-for-version']
    for _, binary, other in clients:
        if other not in cfg['Catalogs']:
            cfg['Catalogs'][other] = compatible_rows(binary, saved)
    fingerprint = hashlib.sha256(json.dumps([cfg['Catalogs'], native, auth_file, helper, cfg['CatalogCommand']],
                                            sort_keys=True).encode()).hexdigest()
    gateway_port = session.state.get('picker_port')
    previous_socket = session.state.get('picker_socket', '')
    health = gateway_status(session.state)
    if (health == 204 and current.get('model_provider') == default_provider
            and PROVIDER in current.get('model_providers', {})
            and (not auth_file or current.get('openai_base_url') == f'http://127.0.0.1:{gateway_port}/v1')
            and session.state.get('picker_fingerprint') == fingerprint and lease.is_file()):
        try:
            check_catalog(gateway_port, version, lease.read_text(), rows)
        except (OSError, ValueError, RuntimeError, http.client.HTTPException):
            pass
        else:
            client_catalog.verify(clients, cfg['Catalogs'], native, service, default_provider)
            return

    child = None
    try:
        reused = False
        if health is not None:
            previous = session.home / previous_socket
            if gateway_port_at(previous) == gateway_port:
                active_token = lease.read_text() if lease.is_file() else None
                if auth_file or active_token:
                    updated = {**cfg, 'Socket': str(previous), 'GatewayToken': active_token or token}
                    if configure_gateway(previous, updated):
                        sock, token = previous, updated['GatewayToken']
                        reused = True
        if not reused:
            child, gateway_port = start_gateway(sock, cfg)
        write(lease, token)
        base = f'http://127.0.0.1:{gateway_port}/v1'
        check_catalog(gateway_port, version, token, rows)
        settings = {'model_providers.' + PROVIDER: provider_settings(base, helper, native),
                    'model_provider': default_provider}
        if auth_file:
            # Existing chats keep their provider ID, so extend the built-in
            # provider's catalog and inference endpoint together.
            settings['openai_base_url'] = base
        if not native:
            settings['model'] = 'route-' + session.state['model']
        restore = ('model_catalog_json', 'model_reasoning_effort', 'model', 'openai_base_url')
        change(session.state, session.file, settings, restore_defaults=restore)
        session.state['picker_fingerprint'] = fingerprint
        session.state['picker_port'] = gateway_port
        session.state['picker_socket'] = sock.name
        session.state['default'] = False
        session.save()
        client_catalog.verify(clients, cfg['Catalogs'], native, service, default_provider)
    except BaseException:
        session.stop()
        if child is not None:
            child.terminate()
            child.wait()
        raise
    if child is not None:
        threading.Thread(target=child.wait, daemon=True).start()
