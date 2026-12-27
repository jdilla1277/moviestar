"""Tests for exact-version Cloud audio-only inspection CLI commands."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import struct
import threading

from click.testing import CliRunner

from moviestar.cli import cli

PROJECT = '11111111-1111-4111-8111-111111111111'
REVISION = '22222222-2222-4222-8222-222222222222'
JOB = '33333333-3333-4333-8333-333333333333'
KEY = 'mvsk_' + 'a' * 43


def _fake_wav(samples=96):
    pcm = b'\x00\x00\x00\x00' * (samples * 2)
    header = struct.pack(
        '<4sI4s4sIHHIIHH4sI',
        b'RIFF',
        36 + len(pcm),
        b'WAVE',
        b'fmt ',
        16,
        3,  # IEEE float
        2,
        48000,
        48000 * 8,
        8,
        32,
        b'data',
        len(pcm),
    )
    return header + pcm


def _job(state='queued', wav_bytes=None, failure_code=None, solo_layer=None,
         mastering=None, bypass_mastering=False):
    artifact = None
    if state == 'succeeded':
        assert wav_bytes is not None
        artifact = {
            'content_type': 'audio/wav',
            'codec': 'pcm_f32le',
            'sample_rate': 48000,
            'channels': 2,
            'sample_count': 96,
            'duration_ms': 2.0,
            'size_bytes': len(wav_bytes),
            'sha256': hashlib.sha256(wav_bytes).hexdigest(),
        }
    req = {
        'revision_id': REVISION,
        'from_ms': 12000,
        'to_ms': 14000,
        'profile': 'audio-inspection-pcm-v1',
    }
    if solo_layer is not None:
        req['solo_layer'] = solo_layer
    if mastering is not None:
        req['mastering'] = mastering
    if bypass_mastering:
        req['bypass_mastering'] = True
    return {
        'id': JOB,
        'project_id': PROJECT,
        'revision_id': REVISION,
        'profile': 'audio-inspection-pcm-v1',
        'state': state,
        'request': req,
        'created_at': '2026-12-07T00:00:00Z',
        'failure_code': failure_code,
        'artifact': artifact,
    }


def _start_server(handler_fn):
    class Handler(BaseHTTPRequestHandler):
        def _dispatch(self, method):
            length = int(self.headers.get('Content-Length') or 0)
            raw = self.rfile.read(length) if length else b''
            status, headers, body = handler_fn(method, self.path, dict(self.headers), raw)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._dispatch('GET')

        def do_POST(self):
            self._dispatch('POST')

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f'http://127.0.0.1:{server.server_address[1]}'


def _env(tmp_path, base):
    return {
        'HOME': str(tmp_path),
        'MOVIESTAR_API_KEY': KEY,
        'MOVIESTAR_CLOUD_URL': f'{base}/api/v1/account/cloud',
        'MOVIESTAR_ALLOW_LOCALHOST_CLOUD': 'true',
    }


def test_cloud_audio_inspect_dry_run_validates_without_job_or_pending_state(tmp_path):
    calls = []

    def handle(method, path, headers, raw):
        calls.append((method, path, headers, json.loads(raw.decode())))
        body = json.dumps({
            'status': 'would_process',
            'project_id': PROJECT,
            'revision_id': REVISION,
            'request': {'revision_id': REVISION, 'from_ms': 12000, 'to_ms': 14000, 'profile': 'audio-inspection-pcm-v1'},
            'window': {'time_space': 'composition_result', 'from_ms': 12000, 'to_ms': 14000, 'duration_ms': 2000},
            'processing_context': {'strategy': 'full_audio_then_crop', 'processing_bounds_ms': [0, 20000]},
            'measurements': None,
            'estimated_cost': None,
            'effects': {'saved_revisions': 0, 'processing_jobs': 0, 'usage_reservations': 0, 'activity_events': 0},
        }).encode()
        return 200, {'Content-Type': 'application/json'}, body

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        res = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '0:00:14', '--dry-run'],
            env=_env(tmp_path, base),
        )
        assert res.exit_code == 0, res.output
        payload = json.loads(res.output)
        assert payload['status'] == 'would_process'
        assert payload['measurements'] is None
        assert len(calls) == 1
        assert calls[0][0] == 'POST'
        assert calls[0][1] == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/validate'
        assert 'Idempotency-Key' not in calls[0][2]
        assert calls[0][3] == {'revision_id': REVISION, 'from_ms': 12000, 'to_ms': 14000, 'profile': 'audio-inspection-pcm-v1'}
        # Reject --idempotency-key on --dry-run before touching network
        bad = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14', '--dry-run', '--idempotency-key', 'k1'],
            env=_env(tmp_path, base),
        )
        assert bad.exit_code == 1
        assert json.loads(bad.output)['error']['code'] == 'invalid_request'
        assert len(calls) == 1
    finally:
        server.shutdown()


def test_cloud_audio_inspect_range_validation_rejects_bad_inputs(tmp_path):
    runner = CliRunner()
    env = _env(tmp_path, 'http://127.0.0.1:9')
    for args in (
        ['--from', '14', '--to', '12'],
        ['--from', '12', '--to', '12'],
        ['--from', '-1', '--to', '12'],
        ['--from', '12.0001', '--to', '14'],
    ):
        res = runner.invoke(cli, ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, *args], env=env)
        assert res.exit_code == 1
        assert json.loads(res.output)['error']['code'] == 'invalid_request'


def test_cloud_audio_inspect_retains_key_on_uncertain_reply_and_replays(tmp_path):
    keys = []

    def handle(method, path, headers, raw):
        assert path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections'
        key = headers.get('Idempotency-Key')
        keys.append(key)
        if len(keys) == 1:
            return 503, {'Content-Type': 'application/json'}, json.dumps({'error': {'code': 'audio_inspection_unavailable', 'message': 'temp', 'details': {}, 'retryable': True}}).encode()
        body = json.dumps({
            'status': 'accepted',
            'project_id': PROJECT,
            'revision_id': REVISION,
            'job': _job('queued'),
            'idempotency_key': key,
            'replayed': True,
        }).encode()
        return 200, {'Content-Type': 'application/json'}, body

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        first = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14'],
            env=_env(tmp_path, base),
        )
        assert first.exit_code == 1
        err = json.loads(first.output)
        assert err['error']['code'] == 'submission_unconfirmed'
        retained = err['idempotency_key']
        assert f'--idempotency-key {retained}' in err['recovery_command']

        second = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14'],
            env=_env(tmp_path, base),
        )
        assert second.exit_code == 0, second.output
        ok = json.loads(second.output)
        assert ok['status'] == 'accepted'
        assert ok['replayed'] is True
        assert ok['idempotency_key'] == retained
        assert keys == [retained, retained]
    finally:
        server.shutdown()


def test_cloud_audio_inspect_show_downloads_verified_wav_and_report(tmp_path):
    wav = _fake_wav()
    sha = hashlib.sha256(wav).hexdigest()
    storage_auth_seen = []

    def handle(method, path, headers, raw):
        if method == 'GET' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/{JOB}':
            body = json.dumps({
                'job': _job('succeeded', wav),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'current_revision': REVISION,
                'report': {
                    'measurement_status': 'measured',
                    'profile': 'audio-inspection-pcm-v1',
                    'artifact': {'format': 'wav', 'codec': 'pcm_f32le', 'sample_rate': 48000, 'channels': 2, 'sample_count': 96, 'size_bytes': len(wav), 'sha256': sha},
                    'layers': [],
                },
            }).encode()
            return 200, {'Content-Type': 'application/json'}, body
        if method == 'POST' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/{JOB}/download':
            expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace('+00:00', 'Z')
            body = json.dumps({
                'job': _job('succeeded', wav),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'content_type': 'audio/wav',
                'size_bytes': len(wav),
                'sha256': sha,
                'download': {'method': 'GET', 'url': f'{base}/storage/section.wav', 'required_headers': {}, 'expires_at': expires},
            }).encode()
            return 200, {'Content-Type': 'application/json'}, body
        if method == 'GET' and path == '/storage/section.wav':
            storage_auth_seen.append(headers.get('Authorization'))
            return 200, {'Content-Type': 'audio/wav'}, wav
        return 404, {'Content-Type': 'application/json'}, b'{}'

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        out_dir = tmp_path / 'out'
        res = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(out_dir)],
            env=_env(tmp_path, base),
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data['files_saved'] is True
        assert (out_dir / 'section.wav').read_bytes() == wav
        assert json.loads((out_dir / 'report.json').read_text())['artifact']['sha256'] == sha
        # Account bearer token must NEVER be sent to object storage
        assert storage_auth_seen == [None]

        # Re-running against same --out-dir never overwrites
        again = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(out_dir)],
            env=_env(tmp_path, base),
        )
        assert again.exit_code == 1
        assert json.loads(again.output)['error']['code'] == 'destination_exists'
    finally:
        server.shutdown()


def test_cloud_audio_inspect_show_rejects_corrupt_wav_and_pending_states(tmp_path):
    wav = _fake_wav()
    sha = hashlib.sha256(wav).hexdigest()
    state_box = {'state': 'running', 'corrupt': False}

    def handle(method, path, headers, raw):
        if method == 'GET' and path.endswith(f'/audio-inspections/{JOB}'):
            j = _job(state_box['state'], wav if state_box['state'] == 'succeeded' else None)
            payload = {'job': j, 'project_id': PROJECT, 'revision_id': REVISION, 'current_revision': REVISION}
            if state_box['state'] == 'succeeded':
                payload['report'] = {'artifact': {'size_bytes': len(wav), 'sha256': sha}}
            return 200, {'Content-Type': 'application/json'}, json.dumps(payload).encode()
        if method == 'POST' and path.endswith('/download'):
            expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace('+00:00', 'Z')
            return 200, {'Content-Type': 'application/json'}, json.dumps({
                'job': _job('succeeded', wav),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'content_type': 'audio/wav',
                'size_bytes': len(wav),
                'sha256': sha,
                'download': {'method': 'GET', 'url': f'{base}/storage/corrupt.wav', 'required_headers': {}, 'expires_at': expires},
            }).encode()
        if method == 'GET' and path == '/storage/corrupt.wav':
            bad = b'RIFF' + b'\x00' * (len(wav) - 4) if state_box['corrupt'] else wav
            return 200, {'Content-Type': 'audio/wav'}, bad
        return 404, {'Content-Type': 'application/json'}, b'{}'

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        pending = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(tmp_path / 'p')],
            env=_env(tmp_path, base),
        )
        assert pending.exit_code == 1
        assert json.loads(pending.output)['error']['code'] == 'inspection_not_ready'

        state_box['state'] = 'succeeded'
        state_box['corrupt'] = True
        bad_dir = tmp_path / 'bad'
        corrupt = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(bad_dir)],
            env=_env(tmp_path, base),
        )
        assert corrupt.exit_code == 1
        assert json.loads(corrupt.output)['error']['code'] == 'download_failed'
        assert not (bad_dir / 'section.wav').exists()
        assert not (bad_dir / 'report.json').exists()
        assert list(bad_dir.glob('*.part')) == []
    finally:
        server.shutdown()


def test_cloud_audio_inspect_cancel(tmp_path):
    def handle(method, path, headers, raw):
        assert method == 'POST'
        assert path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/{JOB}/cancel'
        assert json.loads(raw.decode()) == {}
        return 200, {'Content-Type': 'application/json'}, json.dumps({'job': _job('cancelled')}).encode()

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        res = runner.invoke(cli, ['cloud', 'audio', 'inspect-cancel', PROJECT, JOB], env=_env(tmp_path, base))
        assert res.exit_code == 0, res.output
        assert json.loads(res.output)['job']['state'] == 'cancelled'
    finally:
        server.shutdown()


def test_cloud_audio_inspect_show_cancelled_and_non_empty_headers(tmp_path):
    wav = _fake_wav()
    sha = hashlib.sha256(wav).hexdigest()
    mode = {'kind': 'cancelled'}

    def handle(method, path, headers, raw):
        if method == 'GET' and path.endswith(f'/audio-inspections/{JOB}'):
            if mode['kind'] == 'cancelled':
                j = _job('cancelled')
                return 200, {'Content-Type': 'application/json'}, json.dumps({
                    'job': j, 'project_id': PROJECT, 'revision_id': REVISION, 'current_revision': REVISION,
                }).encode()
            j = _job('succeeded', wav)
            return 200, {'Content-Type': 'application/json'}, json.dumps({
                'job': j, 'project_id': PROJECT, 'revision_id': REVISION, 'current_revision': REVISION,
                'report': {'artifact': {'size_bytes': len(wav), 'sha256': sha}},
            }).encode()
        if method == 'POST' and path.endswith('/download'):
            expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace('+00:00', 'Z')
            return 200, {'Content-Type': 'application/json'}, json.dumps({
                'job': _job('succeeded', wav),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'content_type': 'audio/wav',
                'size_bytes': len(wav),
                'sha256': sha,
                'download': {
                    'method': 'GET',
                    'url': f'{base}/storage/section.wav',
                    'required_headers': {'X-Injected': 'bad'},
                    'expires_at': expires,
                },
            }).encode()
        return 404, {'Content-Type': 'application/json'}, b'{}'

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        cancelled = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(tmp_path / 'c')],
            env=_env(tmp_path, base),
        )
        assert cancelled.exit_code == 1
        assert json.loads(cancelled.output)['error']['code'] == 'audio_inspection_cancelled'

        mode['kind'] = 'bad_headers'
        bad_headers = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(tmp_path / 'h')],
            env=_env(tmp_path, base),
        )
        assert bad_headers.exit_code == 1
        assert json.loads(bad_headers.output)['error']['code'] == 'invalid_response'
    finally:
        server.shutdown()


def test_cloud_edits_capabilities_preserves_audio_inspection_block(tmp_path):
    def handle(method, path, headers, raw):
        assert method == 'GET' and path == '/api/v1/account/cloud/capabilities'
        return 200, {'Content-Type': 'application/json'}, json.dumps({
            'contract_version': 'm33.3-personal-projects-1',
            'project_access': 'owner_only',
            'operations': ['projects:read'],
            'editing': {'contract_version': 'cloud-editing-v1', 'read_available': True, 'validation_available': True},
            'rendering': {'contract_version': 'personal-preview-1', 'submission_available': True},
            'audio_inspection': {
                'contract_version': 'personal-audio-inspection-1',
                'profile': 'audio-inspection-pcm-v1',
                'submission_available': True,
                'max_processing_ms': 300000,
                'max_output_bytes': 67108864,
            },
        }).encode()

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        res = runner.invoke(cli, ['cloud', 'edits', 'capabilities'], env=_env(tmp_path, base))
        assert res.exit_code == 0, res.output
        payload = json.loads(res.output)
        assert payload['audio_inspection']['profile'] == 'audio-inspection-pcm-v1'
        assert payload['audio_inspection']['max_output_bytes'] == 67108864
    finally:
        server.shutdown()


def test_cloud_audio_inspect_solo_dry_run_validation_and_submit_recovery(tmp_path):
    calls = []
    keys = []
    mode = {'mismatch': False, 'unexpected_dry_solo': False}

    def handle(method, path, headers, raw):
        payload = json.loads(raw.decode())
        calls.append((method, path, headers, payload))
        if path.endswith('/audio-inspections/validate'):
            body = json.dumps({
                'status': 'would_process',
                'project_id': PROJECT,
                'revision_id': REVISION,
                'solo_layer': 'bed' if mode['unexpected_dry_solo'] else payload.get('solo_layer'),
                'selection': 'solo_layer' if payload.get('solo_layer') else 'combined_mix',
                'request': payload,
                'window': {'time_space': 'composition_result', 'from_ms': 12000, 'to_ms': 14000, 'duration_ms': 2000},
                'processing_context': {'strategy': 'full_audio_then_crop', 'processing_bounds_ms': [0, 20000]},
                'measurements': None,
                'estimated_cost': None,
                'effects': {'saved_revisions': 0, 'processing_jobs': 0, 'usage_reservations': 0, 'activity_events': 0},
            }).encode()
            return 200, {'Content-Type': 'application/json'}, body
        key = headers.get('Idempotency-Key')
        keys.append(key)
        if len(keys) == 1:
            return 503, {'Content-Type': 'application/json'}, json.dumps({
                'error': {'code': 'audio_inspection_unavailable', 'message': 'temp', 'details': {}, 'retryable': True},
            }).encode()
        echoed_solo = None if mode['mismatch'] else payload.get('solo_layer')
        body = json.dumps({
            'status': 'accepted',
            'project_id': PROJECT,
            'revision_id': REVISION,
            'job': _job('queued', solo_layer=echoed_solo),
            'idempotency_key': key,
            'replayed': True,
        }).encode()
        return 200, {'Content-Type': 'application/json'}, body

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        env = _env(tmp_path, base)
        # Invalid --solo values fail locally before touching network
        for bad_solo in ('', 'bad id!', '-leading', 'bed\n'):
            bad = runner.invoke(
                cli,
                ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14', '--solo', bad_solo, '--dry-run'],
                env=env,
            )
            assert bad.exit_code == 1
            assert json.loads(bad.output)['error']['code'] == 'invalid_request'
        assert calls == []

        # Dry-run without --solo rejects an unexpected non-null solo_layer in response
        mode['unexpected_dry_solo'] = True
        bad_dry = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14', '--dry-run'],
            env=env,
        )
        assert bad_dry.exit_code == 1
        assert json.loads(bad_dry.output)['error']['code'] == 'invalid_response'
        mode['unexpected_dry_solo'] = False

        # Dry-run with --solo sends solo_layer and checks response match
        dry = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14', '--solo', 'bed', '--dry-run'],
            env=env,
        )
        assert dry.exit_code == 0, dry.output
        assert json.loads(dry.output)['solo_layer'] == 'bed'
        assert calls[-1][3] == {
            'revision_id': REVISION, 'from_ms': 12000, 'to_ms': 14000,
            'profile': 'audio-inspection-pcm-v1', 'solo_layer': 'bed',
        }

        # Submit with --solo retains key & includes --solo in recovery_command
        first = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14', '--solo', 'bed'],
            env=env,
        )
        assert first.exit_code == 1
        err = json.loads(first.output)
        assert err['error']['code'] == 'submission_unconfirmed'
        retained = err['idempotency_key']
        assert '--solo bed' in err['recovery_command']
        assert f'--idempotency-key {retained}' in err['recovery_command']

        # Mismatched solo echo from server is rejected as submission_unconfirmed
        mode['mismatch'] = True
        bad_echo = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14', '--solo', 'bed'],
            env=env,
        )
        assert bad_echo.exit_code == 1
        assert json.loads(bad_echo.output)['error']['code'] == 'submission_unconfirmed'

        # Matching echo succeeds and replays exact retained key
        mode['mismatch'] = False
        second = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14', '--solo', 'bed'],
            env=env,
        )
        assert second.exit_code == 0, second.output
        ok = json.loads(second.output)
        assert ok['job']['request']['solo_layer'] == 'bed'
        assert ok['idempotency_key'] == retained
        assert keys == [retained, retained, retained]
    finally:
        server.shutdown()


def test_cloud_audio_inspect_show_supports_solo_jobs(tmp_path):
    wav = _fake_wav()
    sha = hashlib.sha256(wav).hexdigest()
    mismatch_box = {'bad_report_solo': False}

    def handle(method, path, headers, raw):
        if method == 'GET' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/{JOB}':
            body = json.dumps({
                'job': _job('succeeded', wav, solo_layer='bed'),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'current_revision': REVISION,
                'report': {
                    'measurement_status': 'measured',
                    'profile': 'audio-inspection-pcm-v1',
                    'solo_layer': None if mismatch_box['bad_report_solo'] else 'bed',
                    'solo_stage': 'post_layer_processing_pre_sum',
                    'artifact': {
                        'format': 'wav', 'codec': 'pcm_f32le', 'sample_rate': 48000, 'channels': 2,
                        'sample_count': 96, 'size_bytes': len(wav), 'sha256': sha, 'selection': 'solo_layer',
                    },
                    'layers': [],
                },
            }).encode()
            return 200, {'Content-Type': 'application/json'}, body
        if method == 'POST' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/{JOB}/download':
            expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace('+00:00', 'Z')
            body = json.dumps({
                'job': _job('succeeded', wav, solo_layer='bed'),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'content_type': 'audio/wav',
                'size_bytes': len(wav),
                'sha256': sha,
                'download': {'method': 'GET', 'url': f'{base}/storage/solo.wav', 'required_headers': {}, 'expires_at': expires},
            }).encode()
            return 200, {'Content-Type': 'application/json'}, body
        if method == 'GET' and path == '/storage/solo.wav':
            return 200, {'Content-Type': 'audio/wav'}, wav
        return 404, {'Content-Type': 'application/json'}, b'{}'

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        out_dir = tmp_path / 'solo-out'
        res = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(out_dir)],
            env=_env(tmp_path, base),
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data['files_saved'] is True
        assert data['job']['request']['solo_layer'] == 'bed'
        assert json.loads((out_dir / 'report.json').read_text())['solo_layer'] == 'bed'

        # Mismatched report solo_layer is rejected before writing files
        mismatch_box['bad_report_solo'] = True
        bad_dir = tmp_path / 'solo-mismatch'
        bad = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(bad_dir)],
            env=_env(tmp_path, base),
        )
        assert bad.exit_code == 1
        assert json.loads(bad.output)['error']['code'] == 'invalid_response'
        assert not (bad_dir / 'section.wav').exists()
        assert not (bad_dir / 'report.json').exists()
    finally:
        server.shutdown()


def test_cloud_audio_inspect_mastering_validation_submit_recovery_and_show(tmp_path):
    wav = _fake_wav()
    sha = hashlib.sha256(wav).hexdigest()
    runner = CliRunner()
    bad_env = _env(tmp_path, 'http://127.0.0.1:9')

    # Client-side conflict and bounds validation before touching network
    for args in (
        ['--no-mastering', '--loudness-target', '-14'],
        ['--no-mastering', '--loudness-mode', 'dynamic'],
        ['--solo', 'source', '--loudness-target', '-14'],
        ['--solo', 'source', '--loudness-mode', 'dynamic'],
        ['--loudness-target', '-80'],
        ['--loudness-target', '-2'],
        ['--loudness-true-peak', '-10'],
        ['--loudness-true-peak', '0.5'],
    ):
        bad = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14', *args],
            env=bad_env,
        )
        assert bad.exit_code == 1, (args, bad.output)
        assert json.loads(bad.output)['error']['code'] == 'invalid_request'

    calls = []
    state = {'fail_first_submit': True, 'mismatch_mode': False, 'bad_report_mastering': False}
    req_mastering = {'target_lufs': -14.0, 'true_peak_dbtp': -1.5, 'mode': 'dynamic'}

    def handle(method, path, headers, raw):
        payload = json.loads(raw.decode()) if raw else {}
        calls.append((method, path, headers, payload))
        if method == 'POST' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/validate':
            bypass = payload.get('bypass_mastering', False)
            body = {
                'status': 'would_process',
                'project_id': PROJECT,
                'revision_id': REVISION,
                'solo_layer': None,
                'selection': 'combined_mix' if bypass else 'mastered_mix',
                'request': payload,
                'measurements': None,
                'estimated_cost': None,
                'effects': {'saved_revisions': 0, 'processing_jobs': 0, 'usage_reservations': 0, 'activity_events': 0},
            }
            if not bypass:
                body['mastering'] = {**req_mastering, 'method': 'oversampled_true_peak_limiter', 'status': 'would_apply'}
            return 200, {'Content-Type': 'application/json'}, json.dumps(body).encode()
        if method == 'POST' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections':
            if state['fail_first_submit']:
                state['fail_first_submit'] = False
                return 503, {'Content-Type': 'application/json'}, json.dumps({
                    'error': {'code': 'audio_inspection_unavailable', 'message': 'temp', 'details': {}, 'retryable': True}
                }).encode()
            echo_mastering = {**req_mastering, 'mode': 'linear'} if state['mismatch_mode'] else req_mastering
            return 200, {'Content-Type': 'application/json'}, json.dumps({
                'status': 'accepted',
                'project_id': PROJECT,
                'revision_id': REVISION,
                'job': _job('queued', mastering=echo_mastering),
                'idempotency_key': headers.get('Idempotency-Key'),
                'replayed': True,
            }).encode()
        if method == 'GET' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/{JOB}':
            report_mastering = {
                'target_lufs': -14.0,
                'true_peak_limit_dbtp': -1.5,
                'mode': 'linear' if state['bad_report_mastering'] else 'dynamic',
                'method': 'oversampled_true_peak_limiter',
                'stage': 'full_mix_pcm_post_mastering_pre_aac',
                'final_encoded_acceptance': None,
            }
            return 200, {'Content-Type': 'application/json'}, json.dumps({
                'job': _job('succeeded', wav, mastering=req_mastering),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'current_revision': REVISION,
                'report': {
                    'measurement_status': 'measured',
                    'profile': 'audio-inspection-pcm-v1',
                    'solo_layer': None,
                    'artifact': {
                        'format': 'wav', 'codec': 'pcm_f32le', 'sample_rate': 48000, 'channels': 2,
                        'sample_count': 96, 'size_bytes': len(wav), 'sha256': sha, 'selection': 'mastered_mix',
                    },
                    'mastering': report_mastering,
                    'layers': [],
                },
            }).encode()
        if method == 'POST' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/{JOB}/download':
            expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace('+00:00', 'Z')
            return 200, {'Content-Type': 'application/json'}, json.dumps({
                'job': _job('succeeded', wav, mastering=req_mastering),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'content_type': 'audio/wav',
                'size_bytes': len(wav),
                'sha256': sha,
                'download': {'method': 'GET', 'url': f'{base}/storage/mastered.wav', 'required_headers': {}, 'expires_at': expires},
            }).encode()
        if method == 'GET' and path == '/storage/mastered.wav':
            return 200, {'Content-Type': 'audio/wav'}, wav
        return 404, {'Content-Type': 'application/json'}, b'{}'

    server, base = _start_server(handle)
    try:
        env = _env(tmp_path, base)
        # Dry-run with mastering
        dry = runner.invoke(
            cli,
            [
                'cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION,
                '--from', '12', '--to', '14',
                '--loudness-target', '-14', '--loudness-true-peak', '-1.5', '--loudness-mode', 'dynamic',
                '--dry-run',
            ],
            env=env,
        )
        assert dry.exit_code == 0, dry.output
        assert json.loads(dry.output)['mastering']['mode'] == 'dynamic'
        assert calls[-1][3]['mastering'] == req_mastering

        # Dry-run with --no-mastering
        dry_bypass = runner.invoke(
            cli,
            [
                'cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION,
                '--from', '12', '--to', '14', '--no-mastering', '--dry-run',
            ],
            env=env,
        )
        assert dry_bypass.exit_code == 0, dry_bypass.output
        assert calls[-1][3].get('bypass_mastering') is True

        # Uncertain reply preserves mastering flags in recovery command and retains key
        first = runner.invoke(
            cli,
            [
                'cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION,
                '--from', '12', '--to', '14',
                '--loudness-target', '-14', '--loudness-true-peak', '-1.5', '--loudness-mode', 'dynamic',
            ],
            env=env,
        )
        assert first.exit_code == 1
        err = json.loads(first.output)
        assert err['error']['code'] == 'submission_unconfirmed'
        assert '--loudness-target -14' in err['recovery_command']
        assert '--loudness-true-peak -1.5' in err['recovery_command']
        assert '--loudness-mode dynamic' in err['recovery_command']
        retained = err['idempotency_key']

        # Mismatched echoed mastering mode fails loudly
        state['mismatch_mode'] = True
        bad_echo = runner.invoke(
            cli,
            [
                'cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION,
                '--from', '12', '--to', '14',
                '--loudness-target', '-14', '--loudness-true-peak', '-1.5', '--loudness-mode', 'dynamic',
            ],
            env=env,
        )
        assert bad_echo.exit_code == 1
        assert json.loads(bad_echo.output)['error']['code'] == 'submission_unconfirmed'

        # Matching echo succeeds with exact retained key
        state['mismatch_mode'] = False
        ok = runner.invoke(
            cli,
            [
                'cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION,
                '--from', '12', '--to', '14',
                '--loudness-target', '-14', '--loudness-true-peak', '-1.5', '--loudness-mode', 'dynamic',
            ],
            env=env,
        )
        assert ok.exit_code == 0, ok.output
        ok_data = json.loads(ok.output)
        assert ok_data['idempotency_key'] == retained
        assert ok_data['job']['request']['mastering'] == req_mastering

        # inspect-show downloads mastered WAV and verifies mastering report
        out_dir = tmp_path / 'mastered-out'
        shown = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(out_dir)],
            env=env,
        )
        assert shown.exit_code == 0, shown.output
        assert json.loads(shown.output)['files_saved'] is True
        assert json.loads((out_dir / 'report.json').read_text())['mastering']['mode'] == 'dynamic'

        # Mismatched report mastering mode is rejected before writing files
        state['bad_report_mastering'] = True
        bad_dir = tmp_path / 'mastered-bad'
        bad_show = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(bad_dir)],
            env=env,
        )
        assert bad_show.exit_code == 1
        assert json.loads(bad_show.output)['error']['code'] == 'invalid_response'
        assert not (bad_dir / 'section.wav').exists()
    finally:
        server.shutdown()


def test_cloud_audio_inspect_mastering_inherited_dry_run_and_float_precision(tmp_path):
    wav = _fake_wav()
    sha = hashlib.sha256(wav).hexdigest()
    runner = CliRunner()

    # Help text documents that --loudness-true-peak and --loudness-mode require
    # --loudness-target unless the saved revision defines audio_mix.mastering.
    help_res = runner.invoke(cli, ['cloud', 'audio', 'inspect', '--help'])
    assert help_res.exit_code == 0, help_res.output
    assert 'saved audio_mix.mastering' in help_res.output

    case = {
        'dry_selection': 'mastered_mix',
        'dry_mastering': {'target_lufs': -14.0, 'true_peak_dbtp': -1.5, 'mode': 'dynamic', 'status': 'would_apply'},
        'show_solo': None,
        'show_selection': 'mastered_mix',
        'show_mode': 'dynamic',
    }

    def handle(method, path, headers, raw):
        payload = json.loads(raw.decode()) if raw else {}
        if method == 'POST' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/validate':
            body = {
                'status': 'would_process',
                'project_id': PROJECT,
                'revision_id': REVISION,
                'solo_layer': payload.get('solo_layer'),
                'selection': case['dry_selection'],
                'request': payload,
                'measurements': None,
                'estimated_cost': None,
                'effects': {'saved_revisions': 0, 'processing_jobs': 0, 'usage_reservations': 0, 'activity_events': 0},
                'mastering': case['dry_mastering'],
            }
            return 200, {'Content-Type': 'application/json'}, json.dumps(body).encode()
        if method == 'POST' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections':
            return 503, {'Content-Type': 'application/json'}, json.dumps({
                'error': {'code': 'audio_inspection_unavailable', 'message': 'temp', 'details': {}, 'retryable': True}
            }).encode()
        if method == 'GET' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/{JOB}':
            return 200, {'Content-Type': 'application/json'}, json.dumps({
                'job': _job('succeeded', wav, solo_layer=case['show_solo']),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'current_revision': REVISION,
                'report': {
                    'measurement_status': 'measured',
                    'profile': 'audio-inspection-pcm-v1',
                    'solo_layer': case['show_solo'],
                    'artifact': {
                        'format': 'wav', 'codec': 'pcm_f32le', 'sample_rate': 48000, 'channels': 2,
                        'sample_count': 96, 'size_bytes': len(wav), 'sha256': sha, 'selection': case['show_selection'],
                    },
                    'mastering': {
                        'target_lufs': -14.0,
                        'true_peak_limit_dbtp': -1.5,
                        'mode': case['show_mode'],
                        'method': 'oversampled_true_peak_limiter',
                        'stage': 'full_mix_pcm_post_mastering_pre_aac',
                        'final_encoded_acceptance': None,
                    },
                    'layers': [],
                },
            }).encode()
        if method == 'POST' and path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections/{JOB}/download':
            expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace('+00:00', 'Z')
            return 200, {'Content-Type': 'application/json'}, json.dumps({
                'job': _job('succeeded', wav, solo_layer=case['show_solo']),
                'project_id': PROJECT,
                'revision_id': REVISION,
                'content_type': 'audio/wav',
                'size_bytes': len(wav),
                'sha256': sha,
                'download': {'method': 'GET', 'url': f'{base}/storage/inherited.wav', 'required_headers': {}, 'expires_at': expires},
            }).encode()
        if method == 'GET' and path == '/storage/inherited.wav':
            return 200, {'Content-Type': 'audio/wav'}, wav
        return 404, {'Content-Type': 'application/json'}, b'{}'

    server, base = _start_server(handle)
    try:
        env = _env(tmp_path, base)

        # --dry-run rejects wrong selection or mismatched echoed mastering fields
        for mut in (
            {'dry_selection': 'combined_mix'},
            {'dry_selection': 'mastered_mix', 'dry_mastering': {'target_lufs': -16.0, 'true_peak_dbtp': -1.5, 'mode': 'dynamic'}},
            {'dry_selection': 'mastered_mix', 'dry_mastering': {'target_lufs': -14.0, 'true_peak_dbtp': -2.0, 'mode': 'dynamic'}},
            {'dry_selection': 'mastered_mix', 'dry_mastering': {'target_lufs': -14.0, 'true_peak_dbtp': -1.5, 'mode': 'linear'}},
        ):
            case.update(mut)
            bad_dry = runner.invoke(
                cli,
                [
                    'cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION,
                    '--from', '12', '--to', '14',
                    '--loudness-target', '-14', '--loudness-true-peak', '-1.5', '--loudness-mode', 'dynamic',
                    '--dry-run',
                ],
                env=env,
            )
            assert bad_dry.exit_code == 1, (mut, bad_dry.output)
            assert json.loads(bad_dry.output)['error']['code'] == 'invalid_response'

        # recovery_command preserves >6-significant-digit floats without rounding
        prec = runner.invoke(
            cli,
            [
                'cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION,
                '--from', '12', '--to', '14',
                '--loudness-target', '-14.123456', '--loudness-true-peak', '-1.2345678',
                '--loudness-mode', 'dynamic',
            ],
            env=env,
        )
        assert prec.exit_code == 1
        prec_err = json.loads(prec.output)
        assert prec_err['error']['code'] == 'submission_unconfirmed'
        assert '--loudness-target -14.123456' in prec_err['recovery_command']
        assert '--loudness-true-peak -1.2345678' in prec_err['recovery_command']

        # Inherited-mastering inspect-show rejects mismatched selection or invalid mode
        for mut in (
            {'show_solo': None, 'show_selection': 'combined_mix', 'show_mode': 'dynamic'},
            {'show_solo': 'source', 'show_selection': 'mastered_mix', 'show_mode': 'dynamic'},
            {'show_solo': None, 'show_selection': 'mastered_mix', 'show_mode': 'loudnorm'},
        ):
            case.update(mut)
            bad_inh = runner.invoke(
                cli,
                ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(tmp_path / f"bad-{mut['show_selection']}-{mut['show_mode']}")],
                env=env,
            )
            assert bad_inh.exit_code == 1, (mut, bad_inh.output)
            assert json.loads(bad_inh.output)['error']['code'] == 'invalid_response'

        # Inherited-mastering + solo_layer succeeds when artifact.selection == 'solo_layer'
        case.update({'show_solo': 'source', 'show_selection': 'solo_layer', 'show_mode': 'dynamic'})
        ok_solo_inh = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect-show', PROJECT, JOB, '--out-dir', str(tmp_path / 'ok-solo-inh')],
            env=env,
        )
        assert ok_solo_inh.exit_code == 0, ok_solo_inh.output
        assert json.loads(ok_solo_inh.output)['files_saved'] is True
    finally:
        server.shutdown()


def test_cloud_audio_inspect_preview_access_required_clears_fresh_pending_and_preserves_recovery(tmp_path):
    preview_error = {
        'code': 'preview_access_required',
        'message': 'Cloud audio inspection is in private preview. Email hello@jdilla.xyz with subject "moviestar agentic preview access".',
        'details': {'state': 'preview', 'operation': 'audio_inspection', 'roadmap_url': '/docs/cloud/roadmap'},
        'retryable': False,
    }
    keys = []
    responses = [
        (403, {'error': preview_error, 'request_id': 'req-audio-fresh'}),
        (503, {'error': {'code': 'audio_inspection_unavailable', 'message': 'temp', 'details': {}, 'retryable': True}}),
        (403, {'error': preview_error, 'request_id': 'req-audio-recover'}),
    ]

    def handle(method, path, headers, raw):
        assert path == f'/api/v1/account/cloud/projects/{PROJECT}/audio-inspections'
        keys.append(headers.get('Idempotency-Key'))
        status, payload = responses.pop(0)
        return status, {'Content-Type': 'application/json'}, json.dumps(payload).encode()

    server, base = _start_server(handle)
    try:
        runner = CliRunner()
        env = {**_env(tmp_path, base), 'MOVIESTAR_ACCOUNT_STATE': str(tmp_path / 'account.json')}

        # Help text documents self-serve availability under plan allowances without preview enrollment copy.
        help_text = ' '.join(runner.invoke(cli, ['cloud', 'audio', 'inspect', '--help']).output.split())
        assert 'self-serve' in help_text.lower() and '/docs/cloud/roadmap' in help_text
        assert 'private preview' not in help_text.lower()
        assert 'hello@jdilla.xyz' not in help_text and 'moviestar agentic preview access' not in help_text
        assert 'enrollment' not in help_text.lower()

        # Fresh call: 403 preview_access_required resolves local pending state and omits retry fields.
        first = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14'],
            env=env,
        )
        assert first.exit_code == 1
        first_body = json.loads(first.output)
        assert first_body['error'] == preview_error and first_body['request_id'] == 'req-audio-fresh'
        assert 'recovery_command' not in first_body and 'recovery' not in first_body and 'idempotency_key' not in first_body
        record_file = next((tmp_path / 'cloud-project-requests').rglob('*.json'))
        assert json.loads(record_file.read_text())['state'] == 'resolved'

        # Subsequent call gets a fresh key; 503 leaves it pending.
        second = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14'],
            env=env,
        )
        assert second.exit_code == 1
        assert json.loads(second.output)['error']['code'] == 'submission_unconfirmed'
        assert keys[1] != keys[0]
        assert json.loads(record_file.read_text())['state'] == 'pending'

        # Recovering call receiving 403 preview_access_required preserves pending state and recovery_command.
        third = runner.invoke(
            cli,
            ['cloud', 'audio', 'inspect', PROJECT, '--revision', REVISION, '--from', '12', '--to', '14'],
            env=env,
        )
        assert third.exit_code == 1
        third_body = json.loads(third.output)
        assert third_body['error'] == preview_error and third_body['request_id'] == 'req-audio-recover'
        assert keys[2] == keys[1]
        assert third_body['idempotency_key'] == keys[1]
        assert f'--idempotency-key {keys[1]}' in third_body['recovery_command']
        assert json.loads(record_file.read_text())['state'] == 'pending'
    finally:
        server.shutdown()
