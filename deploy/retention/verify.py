"""Run by stdin in the dedicated synthetic service only. Requires Python assertions."""

import datetime as dt
import os
import platform
import sqlite3
import sys
import time
from pathlib import Path

import httpx

rollback = sys.argv[1:] == ['rollback']
if not __debug__ or os.getenv('RETENTION_TEST') != 'synthetic' or os.getenv('DATA_RETENTION_FORCE_DRY_RUN') != 'true':
    raise SystemExit('Requires the locked synthetic service')

root = Path('/app/backend/data')
api = '/api/v1/admin/data-retention'
assert platform.machine() in ('aarch64', 'x86_64')
assert (root / '.retention-fixture').read_text() == os.environ['FIXTURE_ID']
assert os.getenv('DATABASE_URL') == 'sqlite:////app/backend/data/webui.db'


def snapshot():
    with sqlite3.connect('file:/app/backend/data/webui.db?mode=ro', uri=True) as db:
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert db.execute('SELECT version_num FROM alembic_version').fetchall() == [(os.environ['EXPECTED_HEAD'],)]
        if rollback:
            assert db.execute("SELECT name FROM sqlite_master WHERE name='retention_file'").fetchone() is None
        else:
            assert db.execute('SELECT count(*) FROM retention_file').fetchone() == (0,)
            assert db.execute("SELECT name FROM sqlite_master WHERE name='ix_chat_file_retention_file'").fetchone()
        tables = ('chat', 'chat_message', 'file', 'chat_file', 'knowledge', 'knowledge_file')
        rows = [db.execute(f'SELECT * FROM {table} ORDER BY id').fetchall() for table in tables]
        assert [len(table) for table in rows] == [5, 1, 3, 4, 1, 1]
    objects = {path.name: path.read_bytes() for path in (root / 'uploads').glob('*.txt')}
    assert len(objects) == 3 and set(objects.values()) == {b'synthetic'}
    return rows, objects


def check(job, mode):
    assert job['mode'] == mode and job['policy']['dry_run'] and job['status'] == 'COMPLETED', job
    report = job['report']
    expected = dict(
        scanned=5,
        expired=3,
        pinned=1,
        eligible_chats=2,
        protected_chats=1,
        eligible_files=1,
        estimated_bytes=9,
        shared=1,
        knowledge=1,
        deleted_chats=0,
        deleted_files=0,
        deleted_vectors=0,
        reclaimed_bytes=0,
        errors={},
    )
    assert all(report[k] == v for k, v in expected.items()), report
    print(mode, report, flush=True)


with httpx.Client(base_url='http://127.0.0.1:8080', trust_env=False, timeout=15) as client:
    before = snapshot()
    assert client.get('/ready').is_success
    if not rollback:
        assert client.get(api + '/config').status_code in (401, 403)
    login = (
        client.post(
            '/api/v1/auths/signin',
            json={'email': 'retention@example.org', 'password': (root / '.test-password').read_text()},
        )
        .raise_for_status()
        .json()
    )
    client.headers['Authorization'] = 'Bearer ' + login['token']
    assert login['role'] == 'admin'
    assert client.get('/api/v1/chats/pinned').raise_for_status().json()[0]['id'] == 'pinned'
    if rollback:
        assert before == snapshot()
        print('Restored the original release, database, authentication and uploads.')
        sys.exit(0)

    def get(path):
        return client.get(api + path).raise_for_status().json()

    original = get('/config')
    assert original['dry_run'] and original['enabled'] and original['retention_days'] == 30
    assert get('/status')['force_dry_run']
    assert client.put(api + '/config', json={**original, 'dry_run': False, 'confirm': True}).status_code == 403
    assert get('/config') == original
    for mode in ('preview', 'dry_run'):
        time.sleep(max(0, (get('/status')['last_attempt'] or 0) + 11 - time.time()))
        if mode == 'preview':
            assert client.post(api + '/run', json={'mode': 'cleanup', 'confirm': True}).status_code == 409
            response = client.post(api + '/preview', json={})
        else:
            response = client.post(api + '/run', json={'mode': mode})
        assert response.status_code == 202, response.status_code
        job_id = response.json()['id']
        for _ in range(60):
            job = get('/jobs/' + job_id)
            if job['finished']:
                break
            time.sleep(0.5)
        check(job, mode)
        assert before == snapshot()

    # Exercise the real scheduler on the next UTC minute, then restore the original settings.
    due = dt.datetime.fromtimestamp(time.time() + 65, dt.UTC)
    policy = dict(original, timezone='UTC', schedule=f'{due.minute} {due.hour} * * *')
    client.put(api + '/config', json=policy).raise_for_status()
    try:
        for _ in range(120):
            status = get('/status')
            if status['latest']['mode'] == 'scheduled' and not status['active']:
                break
            time.sleep(1)
        check(status['latest'], 'scheduled')
        assert [job['mode'] for job in get('/history')[:3]] == ['scheduled', 'dry_run', 'preview']
        assert status['outstanding'] == 0 and not status['errors']
        assert before == snapshot()
    finally:
        client.put(api + '/config', json=original).raise_for_status()
    assert get('/config') == original
    print('Migration, access controls, dry-run lock, scheduler, history and content preservation passed.')
