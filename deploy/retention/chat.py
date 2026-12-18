"""Authenticated smoke test on a synthetic, locked container across a restart."""

import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx

root = Path('/app/backend/data')
if not __debug__ or os.getenv('RETENTION_TEST') != 'synthetic' or os.getenv('DATA_RETENTION_FORCE_DRY_RUN') != 'true':
    raise SystemExit('Requires the locked synthetic service')
assert (root / '.retention-fixture').read_text() == os.environ['FIXTURE_ID']
assert os.environ['OPENAI_API_BASE_URL'] == 'http://fixture:8000/v1'
assert os.environ['VECTOR_DB'] == 'chroma' and not os.environ['CHROMA_HTTP_HOST']
state = root / '.smoke'
model = 'offline-test-model'
text = 'The synthetic blue notebook is on the desk.'
chat_api = '/api/v1/chats/'
files_api = '/api/v1/files/'
with httpx.Client(base_url='http://127.0.0.1:8080', trust_env=False, timeout=60) as client:
    login = (
        client.post(
            '/api/v1/auths/signin',
            json={'email': 'retention@example.org', 'password': (root / '.test-password').read_text()},
        )
        .raise_for_status()
        .json()
    )
    client.headers['Authorization'] = 'Bearer ' + login['token']
    assert client.get('/api/v1/admin/data-retention/status').raise_for_status().json()['force_dry_run']
    assert model in [entry['id'] for entry in client.get('/api/models').raise_for_status().json()['data']]
    memory_url = '/api/v1/memories/?folder_id=team'
    if sys.argv[1:] == ['create']:
        note = (
            client.post(
                '/api/v1/notes/create',
                json={'folder_id': 'team', 'title': 'Shared test note', 'data': {'content': {'md': 'Synthetic note'}}},
            )
            .raise_for_status()
            .json()
        )
        (root / '.test-note').write_text(note['id'])
    note_url = '/api/v1/notes/' + (root / '.test-note').read_text()
    accounts = json.loads((root / '.test-accounts').read_text())
    for name, credentials in accounts.items():
        with httpx.Client(base_url=str(client.base_url), trust_env=False, timeout=30) as viewer:
            token = viewer.post('/api/v1/auths/signin', json=credentials).raise_for_status().json()['token']
            viewer.headers['Authorization'] = 'Bearer ' + token
            assert viewer.get('/api/v1/admin/data-retention/status').status_code in (401, 403)
            protection = chat_api + 'expired/retention-protection'
            assert viewer.get(protection).status_code == 404
            assert viewer.put(protection, json={'protected': True}).status_code == 404
            if name == 'member':
                assert viewer.get(memory_url).raise_for_status().json()[0]['content'] == 'Shared fixture memory'
                assert viewer.get(note_url).raise_for_status().json()['title'] == 'Shared test note'
                assert (
                    viewer.post(
                        '/api/v1/memories/add',
                        json={'folder_id': 'team', 'content': 'Read-only users cannot add memories'},
                    ).status_code
                    == 403
                )
            else:
                assert viewer.get(memory_url).status_code in (401, 403, 404)
                assert viewer.get(note_url).status_code in (401, 403, 404)
    print('Shared folder access passed for a read-only member and a nonmember.')
    if sys.argv[1:] == ['create']:
        assert not state.exists()
        body = {'model': model, 'messages': [{'role': 'user', 'content': 'Fixture prompt'}], 'stream': True}
        result = client.post('/api/chat/completions', json=body).raise_for_status()
        parts = [json.loads(line[6:]) for line in result.iter_lines() if line.startswith('data: {')]
        answer = ''.join(
            choice.get('delta', {}).get('content') or '' for part in parts for choice in part.get('choices', [])
        )
        assert answer == 'Synthetic reply. No inference service was contacted.'
        user, assistant = str(uuid4()), str(uuid4())
        history = {
            user: {
                'id': user,
                'parentId': None,
                'childrenIds': [assistant],
                'role': 'user',
                'content': 'Fixture prompt',
            },
            assistant: {
                'id': assistant,
                'parentId': user,
                'childrenIds': [],
                'role': 'assistant',
                'model': model,
                'content': answer,
                'done': True,
                'timestamp': int(time.time()),
            },
        }
        chat = {'title': 'Restart test', 'models': [model], 'history': {'messages': history, 'currentId': assistant}}
        key = client.post(chat_api + 'new', json={'chat': chat}).raise_for_status().json()['id']
        locked = client.put(chat_api + key + '/retention-protection', json={'protected': True}).raise_for_status()
        assert locked.json() == {'protected': True, 'pinned': False}
        assert client.post(chat_api + key + '/pin').raise_for_status().json()['pinned']
        share = client.post(chat_api + key + '/share').raise_for_status().json()['share_id']
        assert share
        upload = (
            client.post(
                files_api,
                params={'process_in_background': 'false'},
                files={'file': ('notebook.txt', text.encode(), 'text/plain')},
            )
            .raise_for_status()
            .json()
        )
        file_id = upload['id']
        state.write_text(json.dumps([key, assistant, share, file_id]))
    else:
        assert sys.argv[1:] == ['reload']
        key, assistant, share, file_id = json.loads(state.read_text())
    stored = client.get(chat_api + key).raise_for_status().json()
    assert stored['retention_protected'] and stored['pinned'] and stored['share_id'] == share
    assert stored['chat']['history']['messages'][assistant]['content'].startswith('Synthetic reply.')
    assert client.get(files_api + file_id + '/content').raise_for_status().content == text.encode()
    query = {'collection_name': 'file-' + file_id, 'query': 'Where is the notebook?', 'k': 1}
    matches = client.post('/api/v1/retrieval/query/doc', json=query).raise_for_status().json()
    assert text in matches['documents'][0][0]
    if sys.argv[1:] == ['reload']:
        assert client.delete(chat_api + key + '/share').raise_for_status().json()
        assert client.get(chat_api + 'share/' + share).status_code in (401, 403, 404)
        client.delete(chat_api + key).raise_for_status()
        client.delete(files_api + file_id).raise_for_status()
        assert client.get(files_api + file_id).status_code == 404
        state.unlink()
    print('Chat', sys.argv[1], 'passed with model listing, history, pin, lock, share, file and retrieval.')
