"""Verify the synthetic stack without changing the saved retention policy or chat history."""

import json
import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

root = Path('/app/backend/data')
if not __debug__ or os.getenv('RETENTION_TEST') != 'synthetic':
    raise SystemExit('Requires a synthetic test container')
assert (root / '.retention-fixture').read_text() == os.environ['FIXTURE_ID']
assert os.getenv('DATA_RETENTION_FORCE_DRY_RUN') == 'true'
assert os.getenv('DATABASE_URL') == 'sqlite:////app/backend/data/webui.db'
assert os.getenv('OPENAI_API_BASE_URL') == 'http://fixture:8000/v1'
external = os.getenv('RETENTION_EXTERNAL_MODEL') == 'true'
model = sys.argv[1]
if external and not model:
    raise SystemExit('Choose FORK_MODEL_ID explicitly to send one test prompt to the selected provider')
if not external:
    if model and model != 'offline-test-model':
        raise SystemExit('Start the provider with make fork-model or make fork-lan-model first')
    model = 'offline-test-model'

with sqlite3.connect('file:/app/backend/data/webui.db?mode=ro', uri=True) as db:
    assert db.execute('select version_num from alembic_version').fetchall() == [(os.environ['EXPECTED_HEAD'],)]

with httpx.Client(base_url='http://127.0.0.1:8080', trust_env=False, timeout=120) as client:
    client.get('/ready').raise_for_status()
    url = '/api/v1/admin/data-retention'
    assert client.get(url + '/status').status_code in (401, 403)
    if sys.argv[2] == 'browser':
        # Check each proxy's Host/Origin pair without any credentials.
        refresh = '/api/v1/auths/sessions/refresh/browser'
        for origin in os.environ['CORS_ALLOW_ORIGIN'].split(';'):
            assert origin.startswith('http://') and '*' not in origin
            response = client.post(
                refresh,
                headers={'Origin': origin, 'Host': urlsplit(origin).netloc},
                json={'request_id': str(uuid4())},
            )
            assert response.raise_for_status().json() is None
        denied = client.post(refresh, headers={'Origin': 'http://other.invalid'}, json={'request_id': str(uuid4())})
        assert denied.status_code == 403
        print('Local browser origins accepted and foreign origin rejected.')
    auth = {'email': 'retention@example.org', 'password': (root / '.test-password').read_text()}
    login = client.post('/api/v1/auths/signin', json=auth).raise_for_status().json()
    client.headers['Authorization'] = 'Bearer ' + login['token']
    assert login['role'] == 'admin'
    assert client.get(url + '/config').raise_for_status().json()['dry_run']
    status = client.get(url + '/status').raise_for_status().json()
    assert status['force_dry_run']
    print('Database head, admin access and enforced dry-run passed.')
    print('Pending files', status['outstanding'], 'exhausted retries', status['exhausted'])
    models = client.get('/api/models').raise_for_status().json()['data']
    assert any(m['id'] == model for m in models), 'Selected model is missing from /api/models'
    body = {
        'model': model,
        'messages': [{'role': 'user', 'content': 'This is a test. Please reply with OK.'}],
        'stream': True,
        'max_tokens': 128,
    }
    with client.stream('POST', '/api/chat/completions', json=body) as response:
        response.raise_for_status()
        answer = ''
        for line in response.iter_lines():
            if line.startswith('data: {'):
                data = json.loads(line[6:])
                assert not data.get('error'), 'Model returned an error'
                for choice in data.get('choices', []):
                    answer += choice.get('delta', {}).get('content') or ''
    assert answer.strip(), 'No streamed answer'
    if not external:
        assert answer == 'Synthetic reply. No inference service was contacted.'
    print('Model listing and streaming passed using', 'the selected provider.' if external else 'the offline fixture.')
