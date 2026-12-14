import json

import pytest

from scripts import local_runtime as runtime


def test_env_update_preserves_passwords_comments_and_newlines(tmp_path):
    path = tmp_path / '.env'
    path.write_bytes(b'# keep\r\nPOSTGRES_APP_PASSWORD=unchanged\r\nAPP_ORIGIN=https://old.test\r\nDEV_AUTH_ENABLED=true\r\n')
    runtime.update_env(path, 'https://new.test')
    expected = b'# keep\r\nPOSTGRES_APP_PASSWORD=unchanged\r\nAPP_ORIGIN=https://new.test\r\nDEV_AUTH_ENABLED=false\r\n'
    assert path.read_bytes() == expected
    runtime.update_env(path, 'https://new.test')
    assert path.read_bytes() == expected


def test_recycled_pid_is_not_owned():
    entry = {'created': 'old', 'command': 'crate'}
    assert not runtime.matches(entry, {'CreationDate': 'new', 'CommandLine': 'crate'})
    assert not runtime.matches(entry, {'CreationDate': 'old', 'CommandLine': 'other'})
    assert not runtime.matches(entry, None)


def test_ngrok_requires_assigned_domain_and_crate_upstream(monkeypatch):
    origin = runtime.ngrok_origin('https://crate.ngrok-free.dev')
    with pytest.raises(RuntimeError, match='assigned HTTPS'):
        runtime.ngrok_origin('https://crate.ngrok-free.dev.attacker.test')
    monkeypatch.setattr(runtime, 'http', lambda url: json.dumps({'tunnels': [
        {'public_url': origin, 'config': {'addr': 'http://127.0.0.1:80'}},
    ]}))
    assert runtime.ngrok_endpoint(origin, [4040]) == 'http://127.0.0.1:80'


def test_old_tunnel_urls_cannot_override_live_registration(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, 'RUNTIME', tmp_path)
    (tmp_path / 'tunnel.log').write_text('https://old.trycloudflare.com\nhttps://new.trycloudflare.com')
    monkeypatch.setattr(runtime, 'tunnel_details', lambda entry: 'https://new.trycloudflare.com')
    assert runtime.new_tunnel_origin({'tunnel': {}}) == 'https://new.trycloudflare.com'
    monkeypatch.setattr(runtime, 'tunnel_details', lambda entry: None)
    assert runtime.new_tunnel_origin({'tunnel': {}}) is None


@pytest.mark.parametrize('component', ['Cloudflare', 'Backend'])
def test_unavailable_component_times_out(component, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, 'RUNTIME', tmp_path)
    clock = iter([0, 0, 100])
    monkeypatch.setattr(runtime.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(runtime.time, 'sleep', lambda seconds: None)
    with pytest.raises(RuntimeError, match=component + ' timed out'):
        runtime.wait_for(component, lambda: False, 2)


def test_stop_does_not_kill_reused_pid(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, 'STATE', tmp_path / 'state.json')
    monkeypatch.setattr(runtime, 'processes', lambda: {10: {'CreationDate': 'new', 'CommandLine': 'other'}})
    monkeypatch.setattr(runtime, 'powershell', lambda cmd: pytest.fail('must not terminate unrelated process'))
    state = {'backend': {'pid': 10, 'created': 'old', 'command': 'crate'}}
    runtime.stop_component(state, 'backend')
    assert json.loads(runtime.STATE.read_text()) == {}
