"""Windows local Telegram launcher. Runtime state and logs stay outside Git."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.request import Request, urlopen
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'data/runtime'
STATE = RUNTIME / 'processes.json'
sys.path.insert(0, str(ROOT))


class AgentExited(RuntimeError):
    pass


def powershell(command):
    result = subprocess.run(['powershell', '-NoProfile', '-Command', command],
                            capture_output=True, text=True, check=True, timeout=15)
    return result.stdout.strip()


def processes():
    raw = powershell("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine,CreationDate | ConvertTo-Json -Compress")
    rows = json.loads(raw)
    return {row['ProcessId']: row for row in rows}


def read_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state):
    temporary = STATE.with_suffix('.tmp')
    temporary.write_text(json.dumps(state, indent=2))
    temporary.replace(STATE)


def matches(record, process):
    return bool(process and record['created'] == process['CreationDate']
                and record['command'] == process['CommandLine'])


def record(process):
    return {'pid': process['ProcessId'], 'created': process['CreationDate'],
            'command': process['CommandLine']}


def stop_component(state, name):
    entry = state.get(name)
    if not entry:
        return
    snapshot = processes()
    if matches(entry, snapshot.get(entry['pid'])):
        # Python's Windows venv launcher has a child interpreter. Verify the
        # child's command as well before terminating either process.
        children = [row for row in snapshot.values()
                    if row['ParentProcessId'] == entry['pid']
                    and row['CommandLine'] == entry['command']]
        targets = children + [snapshot[entry['pid']]]
        for target in targets:
            current = processes().get(target['ProcessId'])
            if matches(record(target), current):
                powershell(f"Stop-Process -Id {target['ProcessId']} -ErrorAction SilentlyContinue")
    state.pop(name, None)
    save_state(state)


def spawn(state, name, arguments, *, cwd=ROOT, environment=None):
    log_name = 'ngrok' if name == 'tunnel' and 'ngrok' in Path(arguments[0]).name.lower() else name
    log = RUNTIME / f'{log_name}.log'
    with log.open('wb') as output:
        child = subprocess.Popen([str(arg) for arg in arguments], cwd=cwd,
                                 env=environment, stdout=output, stderr=output,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        proc = processes().get(child.pid)
        if proc and child.poll() is None:
            state[name] = record(proc)
            save_state(state)
            return
        if child.poll() is not None:
            break
        time.sleep(0.2)
    raise RuntimeError(f'{name} exited during launch. See {log}')


def http(url, *, expected=None, host=None):
    headers = {'Host': host} if host else {}
    with urlopen(Request(url, headers=headers), timeout=5) as response:
        body = response.read().decode('utf-8')
        if response.status != 200:
            raise RuntimeError('HTTP status is not 200')
        if expected is not None and json.loads(body) != expected:
            raise RuntimeError('Unexpected HTTP response')
        return body


def wait_for(label, check, seconds=60):
    deadline = time.monotonic() + seconds
    last_error = None
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                report(f'[OK] {label}')
                return result
        except AgentExited:
            raise
        except Exception as error:
            last_error = type(error).__name__
        time.sleep(2)
    raise RuntimeError(f'{label} timed out ({last_error or "not ready"}). See {RUNTIME}')


def report(message):
    print(message, flush=True)
    with (RUNTIME / 'startup.log').open('a', encoding='utf-8') as output:
        output.write(message + '\n')


def update_env(path, origin):
    # Keep comments, passwords, unrelated values and the original newline style.
    raw = path.read_bytes()
    newline = b'\r\n' if b'\r\n' in raw else b'\n'
    lines = raw.decode('utf-8-sig').splitlines()
    values = {'APP_ORIGIN': origin, 'DEV_AUTH_ENABLED': 'false'}
    result = []
    for line in lines:
        key = line.split('=', 1)[0].strip()
        if key in values:
            if values[key] is not None:
                result.append(f'{key}={values[key]}')
                values[key] = None
        else:
            result.append(line)
    result.extend(f'{key}={value}' for key, value in values.items() if value is not None)
    temporary = path.with_suffix('.env.tmp')
    temporary.write_bytes(newline.join(line.encode('utf-8') for line in result) + newline)
    temporary.replace(path)


def tunnel_details(entry):
    if not matches(entry, processes().get(entry['pid'])):
        return None
    ports = powershell(f"Get-NetTCPConnection -OwningProcess {entry['pid']} -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty LocalPort | ConvertTo-Json -Compress")
    if not ports:
        return None
    ports = json.loads(ports)
    for port in ports if isinstance(ports, list) else [ports]:
        try:
            metrics = http(f'http://127.0.0.1:{port}/metrics')
            origin = re.search(r'userHostname="(https://[a-z0-9-]+\.trycloudflare\.com)"', metrics)
            active = re.search(r'^cloudflared_tunnel_ha_connections ([1-9][0-9]*)$', metrics, re.M)
            if origin and active:
                return origin.group(1)
        except Exception:
            continue
    return None


def new_tunnel_origin(state):
    # spawn truncates this log before launch, so previous URLs cannot win.
    log = (RUNTIME / 'tunnel.log').read_text(encoding='utf-8', errors='replace')
    urls = re.findall(r'https://[a-z0-9-]+\.trycloudflare\.com', log)
    registered = tunnel_details(state['tunnel'])
    if registered and registered in urls:
        return registered
    return None


def ngrok_origin(value):
    if not re.fullmatch(r'https://[a-z0-9-]+\.ngrok-free\.(?:dev|app)', value):
        raise RuntimeError('Set CRATE_NGROK_ORIGIN to your assigned HTTPS ngrok dev domain in .env.')
    return value


def ngrok_endpoint(origin, ports):
    for port in ports:
        try:
            tunnels = json.loads(http(f'http://127.0.0.1:{port}/api/tunnels'))['tunnels']
        except (OSError, ValueError, KeyError):
            continue
        for tunnel in tunnels:
            if tunnel.get('public_url') == origin:
                return tunnel.get('config', {}).get('addr')
    return None


def registered_ngrok(entry, origin):
    if not matches(entry, processes().get(entry['pid'])):
        log = RUNTIME / 'ngrok.log'
        codes = re.findall(r'ERR_NGROK_\d+|failed to fetch CRL', log.read_text(errors='replace')) if log.exists() else []
        raise AgentExited(f'ngrok exited ({codes[-1] if codes else "see agent log"}). See {log}')
    ports = powershell(f"Get-NetTCPConnection -OwningProcess {entry['pid']} -State Listen -ErrorAction SilentlyContinue | Where-Object LocalAddress -eq '127.0.0.1' | Select-Object -ExpandProperty LocalPort | ConvertTo-Json -Compress")
    values = json.loads(ports) if ports else []
    return ngrok_endpoint(origin, values if isinstance(values, list) else [values]) == 'http://127.0.0.1:5173'


def adopt(state):
    """One-time migration of stage 6 processes, with project-specific checks."""
    snapshot = processes()
    signatures = {'backend': '-m uvicorn game.backend.main:app', 'bot': '-m game.bot'}
    for name, signature in signatures.items():
        candidates = [p for p in snapshot.values() if p['CommandLine']
                      and str(ROOT / '.venv/Scripts/python.exe').lower() in p['CommandLine'].lower()
                      and signature in p['CommandLine']]
        parents = [p for p in candidates if p['ParentProcessId'] not in {q['ProcessId'] for q in candidates}]
        if name not in state and len(parents) == 1:
            state[name] = record(parents[0])
    legacy = RUNTIME / 'ui.pid'
    if 'frontend' not in state and legacy.exists():
        proc = snapshot.get(int(legacy.read_text().strip()))
        backend = snapshot.get(state.get('backend', {}).get('pid'))
        if (proc and backend and proc['ParentProcessId'] == backend['ParentProcessId']
                and proc['CommandLine'] and 'node_modules/vite/bin/vite.js preview' in proc['CommandLine']):
            state['frontend'] = record(proc)
    tunnels = [p for p in snapshot.values() if p['CommandLine']
               and str(ROOT / 'data/tools/cloudflared.exe').lower() in p['CommandLine'].lower()
               and '--url http://127.0.0.1:5173' in p['CommandLine']]
    if 'tunnel' not in state and len(tunnels) == 1:
        state['tunnel'] = record(tunnels[0])
    save_state(state)


def run_checked(arguments, label):
    # Child output can contain configuration errors. Keep diagnostics local.
    with (RUNTIME / 'startup-commands.log').open('ab') as log:
        result = subprocess.run([str(a) for a in arguments], cwd=ROOT, stdout=log, stderr=log, timeout=180)
    if result.returncode:
        raise RuntimeError(f'{label} failed. See {RUNTIME / "startup-commands.log"}')
    report(f'[OK] {label}')


async def check_bot():
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    from game.backend.config import AppSettings
    settings = AppSettings()
    session = AiohttpSession(proxy=settings.telegram_proxy.get_secret_value() or None)
    async with Bot(settings.telegram_bot_token.get_secret_value(), session=session) as bot:
        await bot.get_me(request_timeout=15)


def verify_bot_api():
    wait_for('Telegram API getMe', lambda: asyncio.run(check_bot()) or True, 45)


def check_application(origin):
    host = urlsplit(origin).hostname
    wait_for('Backend', lambda: http('http://127.0.0.1:8000/api/health/ready', expected={'status': 'ok'}))
    wait_for('Frontend', lambda: '<div id="root">' in http('http://127.0.0.1:5173', host=host))
    if origin.startswith('https://'):
        wait_for('Public HTTPS endpoint', lambda: '<div id="root">' in http(origin), 90)
        wait_for('Public API', lambda: http(origin + '/api/health/ready', expected={'status': 'ok'}), 90)
        http(origin + '/api/auth/config', expected={'dev_auth_enabled': False})


def start(state, provider):
    report('CRATE startup')
    for dependency in ('uv', 'docker', 'node'):
        if not shutil.which(dependency):
            raise RuntimeError(f'Missing dependency: {dependency}')
    if not (ROOT / '.env').exists():
        raise RuntimeError('Missing .env. See docs/AUTH.md')
    cloudflared = ROOT / 'data/tools/cloudflared.exe'
    if provider == 'cloudflare' and not cloudflared.exists():
        raise RuntimeError(f'Missing {cloudflared}')
    if provider == 'ngrok' and not shutil.which('ngrok'):
        raise RuntimeError('ngrok CLI is missing. Install it and configure the account locally.')
    from dotenv import dotenv_values
    from game.backend.config import AppSettings
    origin = ngrok_origin(os.environ.get('CRATE_NGROK_ORIGIN') or dotenv_values(ROOT / '.env').get('CRATE_NGROK_ORIGIN') or '') if provider == 'ngrok' else 'http://127.0.0.1:5173'
    run_checked(['docker', 'info'], 'Docker')
    run_checked(['docker', 'compose', 'up', '-d', '--wait', '--wait-timeout', '90', 'db'], 'PostgreSQL')
    run_checked([sys.executable, '-m', 'alembic', 'upgrade', 'head'], 'Database migrations')
    adopt(state)
    if provider != state.get('provider', 'cloudflare'):
        stop_component(state, 'tunnel')
    if provider == 'cloudflare':
        origin = tunnel_details(state['tunnel']) if 'tunnel' in state else None
        if not origin:
            stop_component(state, 'tunnel')
            spawn(state, 'tunnel', [cloudflared, 'tunnel', '--protocol', 'http2', '--url', 'http://127.0.0.1:5173'])
            origin = wait_for('Cloudflare Tunnel registration', lambda: new_tunnel_origin(state), 90)
        else:
            report('[OK] Cloudflare Tunnel registration (existing CRATE process)')
    elif provider == 'ngrok':
        entry = state.get('tunnel')
        if not entry or not matches(entry, processes().get(entry['pid'])) or state.get('tunnel_origin') != origin:
            stop_component(state, 'tunnel')
            upstream = ngrok_endpoint(origin, [4040])
            if upstream:
                raise RuntimeError(f'ngrok domain already in use by an unmanaged agent (upstream {upstream}). Stop that agent first.')
            spawn(state, 'tunnel', [shutil.which('ngrok'), 'http', 'http://127.0.0.1:5173',
                                   '--url', origin, '--inspect=false', '--log=stdout'])
            state['provider'] = provider
            state['tunnel_origin'] = origin
            save_state(state)
        wait_for('ngrok agent registration', lambda: registered_ngrok(state['tunnel'], origin), 60)
    else:
        stop_component(state, 'tunnel')
    components = ('backend', 'frontend', 'bot') if provider != 'local' else ('backend', 'frontend')
    configured = AppSettings()
    snapshot = processes()
    reusable = (state.get('provider') == provider and state.get('origin') == origin and configured.app_origin == origin
                and not configured.dev_auth_enabled
                and all(name in state and matches(state[name], snapshot.get(state[name]['pid']))
                        for name in components))
    if reusable:
        try:
            http('http://127.0.0.1:8000/api/health/ready', expected={'status': 'ok'})
            http('http://127.0.0.1:5173', host=urlsplit(origin).hostname)
        except Exception:
            reusable = False
    if reusable:
        check_application(origin)
        if provider != 'local':
            verify_bot_api()
            report('[OK] Existing Telegram bot')
        report_ready(origin, provider)
        return
    update_env(ROOT / '.env', origin)
    os.environ['APP_ORIGIN'] = origin
    os.environ['DEV_AUTH_ENABLED'] = 'false'
    report('[OK] Application configuration')
    # Restart services to apply the newly discovered origin even on repeat runs.
    for name in ('bot', 'frontend', 'backend'):
        stop_component(state, name)
    occupied = powershell("Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object LocalPort -in 8000,5173 | Select-Object LocalPort,OwningProcess | ConvertTo-Json -Compress")
    if occupied:
        raise RuntimeError(f'Port conflict on 8000 or 5173: {occupied}')
    environment = os.environ | {'APP_ORIGIN': origin, 'DEV_AUTH_ENABLED': 'false',
                                'CRATE_TUNNEL_HOST': urlsplit(origin).hostname if provider != 'local' else ''}
    spawn(state, 'backend', [sys.executable, '-m', 'uvicorn', 'game.backend.main:app', '--host', '127.0.0.1', '--port', '8000'], environment=environment)
    frontend = ROOT / 'game/frontend'
    if not (frontend / 'node_modules/vite/bin/vite.js').exists():
        raise RuntimeError('Frontend dependencies are missing. Run npm ci in game/frontend.')
    node = shutil.which('node')
    # Prefer the documented Node 24 installation, including an existing npm cache.
    cached = list((Path(os.environ['LOCALAPPDATA']) / 'npm-cache/_npx').glob('*/node_modules/node/bin/node.exe'))
    for candidate in cached:
        if subprocess.check_output([str(candidate), '--version'], text=True).startswith('v24.'):
            node = str(candidate)
            break
    run_checked([node, frontend / 'node_modules/typescript/bin/tsc', '--noEmit', '-p', frontend], 'TypeScript')
    run_checked([node, frontend / 'node_modules/vite/bin/vite.js', 'build', str(frontend)], 'Frontend build')
    spawn(state, 'frontend', [node, frontend / 'node_modules/vite/bin/vite.js', 'preview'], cwd=frontend, environment=environment)
    check_application(origin)
    if provider != 'local':
        verify_bot_api()
        spawn(state, 'bot', [sys.executable, '-m', 'game.bot'], environment=environment)
        time.sleep(3)
        if not matches(state['bot'], processes().get(state['bot']['pid'])):
            raise RuntimeError(f'Telegram bot exited. See {RUNTIME / "bot.log"}')
        report('[OK] Telegram bot API and polling process')
    state.update(origin=origin, provider=provider)
    save_state(state)
    report_ready(origin, provider)


def report_ready(origin, provider):
    report(f'CRATE is ready. {origin}')
    if provider != 'local':
        report('Open the Telegram bot and send /start.')


def main():
    import msvcrt
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['start', 'stop', 'status'])
    parser.add_argument('--stop-database', action='store_true')
    parser.add_argument('--provider', choices=['ngrok', 'cloudflare', 'local'], default='ngrok')
    args = parser.parse_args()
    os.chdir(ROOT)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with (RUNTIME / 'launcher.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit('Another CRATE launcher is running.')
        state = read_state()
        try:
            if args.action == 'start':
                start(state, args.provider)
            elif args.action == 'stop':
                adopt(state)
                for name in ('bot', 'frontend', 'backend', 'tunnel'):
                    stop_component(state, name)
                if args.stop_database:
                    run_checked(['docker', 'compose', 'stop', 'db'], 'PostgreSQL stopped')
                report('CRATE stopped.')
            else:
                provider = state.get('provider', 'cloudflare')
                required = ('backend', 'frontend') if provider == 'local' else ('backend', 'frontend', 'bot', 'tunnel')
                for name in required:
                    if name not in state or not matches(state[name], processes().get(state[name]['pid'])):
                        raise RuntimeError(f'{name} is not running')
                check_application(state['origin'])
                if provider != 'local':
                    verify_bot_api()
        except Exception as error:
            # Do not log exceptions that might include bot URLs or credentials.
            if isinstance(error, RuntimeError):
                report(f'[ERROR] {error}')
            else:
                report(f'[ERROR] {type(error).__name__}. See component logs in {RUNTIME}')
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
