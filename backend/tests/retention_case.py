"""Isolated subprocess for tests/test_retention.py."""

# ruff: noqa: E402 -- database and storage must be isolated before importing the app.
import atexit
import asyncio
import datetime as dt
import os
import secrets
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import quote
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select, update

if __name__ != '__main__':
    raise RuntimeError('Run tests/test_retention.py in a fresh subprocess')

temp = tempfile.TemporaryDirectory()
root = Path(temp.name)
for name in list(os.environ):
    if name.startswith(('DATABASE_', 'DATA_RETENTION_', 'WEBUI_ADMIN_', 'PG')):
        del os.environ[name]
os.environ.update(
    DATA_DIR=str(root),
    STATIC_DIR=str(root / 'static'),
    STORAGE_PROVIDER='local',
    DATABASE_URL='sqlite:///' + str(root / 'test.db'),
    WEBUI_SECRET_KEY=secrets.token_hex(32),
    USE_SLIM_DOCKER='true',
    OFFLINE_MODE='true',
    ENABLE_DB_MIGRATIONS='true',
)
if os.getenv('TEST_POSTGRES'):
    # Debian installs the native binaries outside PATH. No published ports,
    # external credentials or shared clusters, including on Linux ARM64.
    initdb = shutil.which('initdb') or next(Path('/usr/lib/postgresql').glob('*/bin/initdb'), None)
    if not initdb:
        raise RuntimeError('Install PostgreSQL server tools or use make fork-test')
    cluster = str(root / 'postgres')
    subprocess.run(
        [
            initdb,
            '-D',
            cluster,
            '-U',
            'postgres',
            '-E',
            'UTF8',
            '--no-locale',
            '--no-sync',
            '--auth-local=trust',
            '--auth-host=reject',
        ],
        check=True,
    )
    pg_ctl = [Path(initdb).with_name('pg_ctl'), '-D', cluster, '-w']
    subprocess.run([*pg_ctl, '-l', root / 'postgres.log', '-o', f"-F -h '' -k '{root}'", 'start'], check=True)
    atexit.register(subprocess.run, [*pg_ctl, '-m', 'fast', 'stop'], check=True)
    os.environ['DATABASE_URL'] = 'postgresql://postgres@/postgres?host=' + quote(str(root), safe='')

from open_webui.internal.db import AsyncSessionLocal as Session
from open_webui.internal.db import async_engine
from open_webui.main import app
from open_webui.models.chat_messages import ChatMessage
from open_webui.models.chats import Chat, ChatFile
from open_webui.models.files import File
from open_webui.models.knowledge import Knowledge, KnowledgeFile
from open_webui.models.retention import Policy, RetentionFile, RetentionJob, RetentionState
from open_webui.models.shared_chats import SharedChat
from open_webui.models.users import User
from open_webui.storage import provider
from open_webui.utils import retention as service
from open_webui.utils import retention_resources as resources
from open_webui.utils.auth import get_current_user

API = '/api/v1/admin/data-retention'
DAY = 86400


def uid():
    return str(uuid4())


class Tests(unittest.TestCase):
    def test_retrieval_falls_back_to_user_question(self):
        from open_webui.utils import middleware

        question = 'Where is the known document?'
        body = {
            'model': 'test',
            'messages': [{'role': 'user', 'content': question}],
            'metadata': {'files': [{'type': 'file', 'id': uid()}]},
        }
        source = {'document': ['known document']}
        for content, expected in [
            (None, [question]),
            ('   ', [question]),
            ('{"queries":["", "  ", null]}', [question]),
            ('{"queries":["", "known document"]}', ['known document']),
        ]:
            response = {'choices': [{'message': {'content': content}}]}
            with (
                self.subTest(content=content),
                patch.object(middleware, 'generate_queries', AsyncMock(return_value=response)),
                patch.object(middleware.Config, 'get_many', AsyncMock(return_value={})),
                patch.object(middleware, 'get_app_reranking_function', AsyncMock(return_value=None)),
                patch.object(middleware, 'get_sources_from_items', AsyncMock(return_value=[source])) as search,
            ):
                _, result = asyncio.run(
                    middleware.chat_completion_files_handler(
                        SimpleNamespace(app=app), body, {'__event_emitter__': AsyncMock()}, SimpleNamespace()
                    )
                )
                self.assertEqual(search.await_args.kwargs['queries'], expected)
                self.assertEqual(result['sources'], [source])

    def test_force_dry_run(self):
        stored = Policy(dry_run=False)
        state = SimpleNamespace(policy=stored.model_dump())
        job = SimpleNamespace(started=service.now(), mode='scheduled', policy=state.policy)
        for value in ('true', 'TRUE', 'invalid', ''):
            with self.subTest(value=value), patch.dict(os.environ, DATA_RETENTION_FORCE_DRY_RUN=value):
                self.assertTrue(service.policy_of(state).dry_run)
                self.assertFalse(service.Execution(job).destructive)
                self.assertFalse(state.policy['dry_run'])
                with self.assertRaises(PermissionError):
                    asyncio.run(service.save(stored, confirm=True))

    def test_schedule(self):
        z = ZoneInfo('Europe/Berlin')
        for month, day, hours in [(3, 28, 23), (10, 24, 25)]:
            start = int(dt.datetime(2026, month, day, 3, tzinfo=z).timestamp())
            self.assertEqual(Policy().next_run(start) - start, hours * 3600)
        self.assertIsNone(Policy(enabled=False).next_run(0))
        for invalid in [
            dict(retention_days=0),
            dict(retention_days=True),
            dict(timezone='../x'),
            dict(schedule='60 0 * * *'),
        ]:
            with self.assertRaises(ValueError):
                Policy(**invalid)
        with patch.dict(os.environ, DATA_RETENTION_DAYS='60'):
            self.assertEqual(Policy.defaults().retention_days, 60)

    def test_storage(self):
        import boto3
        from moto import mock_aws

        file_id = uid()
        path = Path(provider.UPLOAD_DIR) / (file_id + '_a')
        path.parent.mkdir(exist_ok=True, parents=True)
        self.assertFalse(resources.safe_path(file_id, str(path.parent / '..' / path.name)))
        path.symlink_to(root / 'test.db')
        self.assertFalse(resources.safe_path(file_id, str(path)))
        path.unlink()
        with patch.dict(os.environ, AWS_PROFILE='default', AWS_DEFAULT_PROFILE='default'), mock_aws():
            os.environ.pop('AWS_PROFILE', None)
            os.environ.pop('AWS_DEFAULT_PROFILE', None)
            s3 = provider.S3StorageProvider.__new__(provider.S3StorageProvider)
            s3.bucket_name = 'retention-test'
            s3.key_prefix = 'prefix'
            s3.s3_client = boto3.client('s3', region_name='us-east-1')
            s3.s3_client.create_bucket(Bucket=s3.bucket_name)
            key = 'prefix/' + path.name
            s3.s3_client.put_object(Bucket=s3.bucket_name, Key=key, Body=b'data')
            with patch.object(provider, 'Storage', s3):
                self.assertFalse(resources.safe_path(file_id, 's3://foreign/' + key))
                asyncio.run(resources.remove_object(SimpleNamespace(id=file_id, path='s3://retention-test/' + key)))
                self.assertEqual(s3.s3_client.list_objects_v2(Bucket=s3.bucket_name)['KeyCount'], 0)

    def test_qdrant_scoped_deletion(self):
        from open_webui.retrieval.vector.async_client import AsyncVectorDBClient
        from open_webui.retrieval.vector.dbs import qdrant

        item = SimpleNamespace(id=uid(), owner='owner', indexed=True)
        client = qdrant.QdrantClient.__new__(qdrant.QdrantClient)
        client.collection_prefix = 'test'
        client.QDRANT_ON_DISK = False
        client.QDRANT_HNSW_M = 16
        client.client = qdrant.Qclient(':memory:')
        self.addCleanup(client.client.close)
        point = {
            'id': uid(),
            'text': 'test',
            'vector': [1.0, 0.0],
            'metadata': {'created_by': item.owner, 'file_id': item.id},
        }
        name = 'file-' + item.id
        client.insert(name, [point])
        client.insert('knowledge', [point])
        with patch.object(resources, 'vectors', AsyncVectorDBClient(client)):
            ids = asyncio.run(resources.vector_ids(item))
            self.assertEqual(ids, [point['id']])
            self.assertEqual(asyncio.run(resources.remove_vectors(item, ids)), 1)
            self.assertEqual(client.get(name).ids, [[]])
            self.assertEqual(client.get('knowledge').ids, [ids])

    def test_vector_ownership(self):
        item = SimpleNamespace(indexed=True, owner='owner', id=uid())
        fake = AsyncMock()
        with patch.object(resources, 'vectors', fake):
            for meta in [{}, {'file_id': item.id, 'created_by': 'other'}, {'file_id': uid(), 'created_by': 'owner'}]:
                fake.get.return_value = SimpleNamespace(ids=[['x']], metadatas=[[meta]])
                with self.assertRaises(resources.UnverifiedVectors):
                    asyncio.run(resources.vector_ids(item))
            fake.get.return_value = None
            with self.assertRaises(resources.UnverifiedVectors):
                asyncio.run(resources.vector_ids(item))
            fake.delete.assert_not_called()
            fake.get.return_value = SimpleNamespace(ids=[[]], metadatas=[[]])
            with patch.object(resources, 'VECTOR_DB', 'pinecone'):
                asyncio.run(resources.remove_vectors(item, ['x']))
                fake.delete.assert_awaited_once_with(
                    collection_name='file-' + item.id, filter={'file_id': item.id, 'created_by': 'owner'}
                )

    def test_retry_backoff(self):
        job = SimpleNamespace(started=service.now(), mode='cleanup', policy=Policy(dry_run=False).model_dump())
        worker = service.Execution(job)
        item = SimpleNamespace(attempts=0)
        with patch.object(service, 'now', return_value=100):
            worker.failure(item, 'storage')
            self.assertEqual(item.retry_at, 220)
            worker.failure(item, 'storage')
            self.assertEqual(item.retry_at, 340)

    def test_scheduler_lifecycle(self):
        async def run():
            app.state.retention_tasks = set()
            with patch.object(service, 'claim', new_callable=AsyncMock) as claim:
                claim.return_value = None
                app.state.retention_scheduler = service.spawn(app, service.scheduler(app))
                await asyncio.sleep(0.2)
                await service.shutdown(app)
                self.assertFalse(app.state.retention_tasks)

        asyncio.run(run())

    def test_database(self):
        asyncio.run(self.workflow())

    async def workflow(self):  # noqa: C901 -- sequential user journey on one isolated database
        app.state.retention_tasks = set()
        actor = SimpleNamespace(role='user', id='owner')
        app.dependency_overrides[get_current_user] = lambda: actor
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            for path in ['config', 'status', 'history', 'jobs/' + uid()]:
                self.assertEqual((await client.get(API + '/' + path)).status_code, 401)
            self.assertEqual((await client.post(API + '/run', json={'mode': 'cleanup'})).status_code, 401)
            self.assertEqual((await client.put(API + '/config', json={})).status_code, 401)
            actor.role = 'admin'
            self.assertEqual((await client.get(API + '/config')).json(), Policy().model_dump())
            self.assertEqual((await client.put(API + '/config', json={'retention_days': -1})).status_code, 422)
            self.assertEqual((await client.put(API + '/config', json={'dry_run': False})).status_code, 409)
            self.assertEqual(
                (await client.post(API + '/run', json={'mode': 'cleanup', 'confirm': True})).status_code, 409
            )
            stamp = service.now()
            old = stamp - 31 * DAY
            files = {k: uid() for k in ('own', 'shared', 'knowledge', 'foreign', 'indirect', 'independent', 'retry')}

            def path(fid):
                return Path(provider.UPLOAD_DIR) / (fid + '_image.png')

            path('x').parent.mkdir(parents=True, exist_ok=True)
            async with Session.begin() as db:
                db.add(
                    User(
                        id='owner',
                        name='Owner',
                        email='owner@example.net',
                        created_at=old,
                        updated_at=old,
                        last_active_at=old,
                        profile_image_url='/user.png',
                    )
                )
                for key, days in [
                    ('expired', 31),
                    ('active', 29),
                    ('pinned', 90),
                    ('archive', 31),
                    ('boundary', 30),
                    ('recent', 40),
                    ('pinlater', 31),
                ]:
                    db.add(
                        Chat(
                            id=key,
                            user_id='owner',
                            created_at=stamp - days * DAY,
                            updated_at=stamp - days * DAY,
                            last_read_at=stamp,
                            pinned=key == 'pinned',
                            archived=key == 'archive',
                            chat={},
                            meta={},
                            share_id='snapshot' if key == 'expired' else None,
                        )
                    )
                for key, fid in files.items():
                    path(fid).write_bytes(b'123')
                    db.add(
                        File(
                            id=fid,
                            user_id='other' if key == 'foreign' else 'owner',
                            path=str(path(fid)),
                            created_at=old,
                            updated_at=old,
                            filename='image.png',
                            data={},
                            meta={'collection_name': 'file-' + fid} if key == 'own' else {},
                        )
                    )
                db.add(Knowledge(id='kb', user_id='owner', name='test', created_at=old, updated_at=old))
                await db.flush()
                db.add(
                    ChatMessage(
                        id='msg',
                        chat_id='recent',
                        role='user',
                        user_id='owner',
                        created_at=stamp,
                        updated_at=stamp,
                        files=[{'url': '/api/v1/files/' + files['indirect'] + '/content'}],
                    )
                )
                db.add(
                    SharedChat(
                        id='snapshot',
                        chat_id='expired',
                        user_id='owner',
                        chat={},
                        created_at=old,
                        updated_at=old,
                        title='test',
                    )
                )
                for key, fid in files.items():
                    if key != 'independent':
                        db.add(
                            ChatFile(
                                id=uid(),
                                chat_id='expired',
                                file_id=fid,
                                user_id='owner',
                                created_at=old,
                                updated_at=old,
                            )
                        )
                db.add(
                    ChatFile(
                        id=uid(),
                        chat_id='active',
                        file_id=files['shared'],
                        user_id='owner',
                        created_at=old,
                        updated_at=old,
                    )
                )
                db.add(
                    KnowledgeFile(
                        id=uid(),
                        knowledge_id='kb',
                        file_id=files['knowledge'],
                        user_id='owner',
                        created_at=old,
                        updated_at=old,
                    )
                )
            vector = AsyncMock()
            vector.get.return_value = SimpleNamespace(
                ids=[['chunk']], metadatas=[[{'created_by': 'owner', 'file_id': files['own']}]]
            )

            async def remove(collection_name, ids):
                self.assertEqual(collection_name, 'file-' + files['own'])
                self.assertEqual(ids, ['chunk'])
                vector.get.return_value = SimpleNamespace(ids=[[]], metadatas=[[]])

            vector.delete.side_effect = remove

            async def finish():
                await asyncio.gather(*app.state.retention_tasks)
                result = (await client.get(API + '/status')).json()['latest']
                self.assertNotEqual(result['status'], 'FAILED', result)
                return result

            with patch.object(resources, 'vectors', vector), patch.object(service, 'now', return_value=stamp) as clock:
                preview = await client.post(API + '/preview', json={'mode': 'cleanup'})
                self.assertEqual(preview.status_code, 202)
                result = await finish()
                self.assertEqual(result['report']['eligible_chats'], 3, result)
                self.assertEqual(result['report']['pinned'], 1)
                self.assertEqual(result['report']['shared'], 2)
                self.assertEqual(result['report']['skipped']['ownership'], 1)
                self.assertEqual(result['report']['eligible_files'], 2, result)
                self.assertEqual(result['report']['knowledge'], 1)
                self.assertTrue(all(path(fid).exists() for fid in files.values()))
                vector.delete.assert_not_called()
                self.assertEqual((await client.get(API + '/jobs/' + result['id'])).json(), result)
                self.assertEqual((await client.post(API + '/run', json={'mode': 'dry_run'})).status_code, 429)
                async with Session.begin() as db:
                    self.assertIsNotNone(await db.get(SharedChat, 'snapshot'))
                    await db.execute(update(Chat).where(Chat.id == 'pinlater').values(pinned=True))
                    await db.execute(update(Chat).where(Chat.id == 'boundary').values(updated_at=stamp))
                clock.return_value += 11
                no_archives = Policy(include_archived=False)
                async with Session() as db:
                    selected = set(
                        await db.scalars(select(Chat.id).where(*service.eligible(no_archives, stamp - 30 * DAY)))
                    )
                    self.assertEqual(selected, {'expired'})
                self.assertEqual(
                    (await client.put(API + '/config', json={'dry_run': False, 'confirm': True})).status_code, 200
                )
                await async_engine.dispose()
                self.assertFalse((await client.get(API + '/config')).json()['dry_run'])
                self.assertEqual((await client.post(API + '/run', json={'mode': 'cleanup'})).status_code, 409)
                self.assertEqual(
                    (await client.post(API + '/run', json={'mode': 'dry_run', 'confirm': True})).status_code, 202
                )
                simulation = await finish()
                self.assertEqual(simulation['report']['deleted_chats'], 0)
                vector.delete.assert_not_called()
                self.assertTrue(all(path(fid).exists() for fid in files.values()))
                clock.return_value += 11
                original = provider.Storage.delete_file

                def flaky(p):
                    if p == str(path(files['retry'])):
                        raise OSError('secret')
                    original(p)

                with patch.object(provider.Storage, 'delete_file', flaky):
                    self.assertEqual(
                        (await client.post(API + '/run', json={'mode': 'cleanup', 'confirm': True})).status_code, 202
                    )
                    result = await finish()
                self.assertEqual(result['status'], 'PARTIALLY_COMPLETED', result)
                self.assertEqual(result['report']['deleted_chats'], 2, result)
                self.assertEqual(result['report']['deleted_vectors'], 1, result)
                self.assertNotIn('secret', str(result))
                async with Session() as db:
                    self.assertEqual(
                        set(await db.scalars(select(Chat.id))), {'active', 'pinned', 'pinlater', 'recent', 'boundary'}
                    )
                    self.assertIsNone(await db.get(SharedChat, 'snapshot'))
                    self.assertIsNotNone(await db.get(Knowledge, 'kb'))
                    self.assertIsNotNone(await db.get(RetentionFile, files['retry']))
                # A new reference must fence a retry even after the initial SQL removal.
                async with Session.begin() as db:
                    await db.execute(
                        update(Chat).where(Chat.id == 'pinned').values(chat={'files': [{'id': files['retry']}]})
                    )
                clock.return_value += 180
                held = await service.claim('cleanup', 'owner', True)
                await service.execute(held)
                self.assertEqual((await finish())['report']['errors']['protected_on_retry'], 1)
                self.assertTrue(path(files['retry']).exists())
                async with Session.begin() as db:
                    await db.execute(update(Chat).where(Chat.id == 'pinned').values(chat={}))
                clock.return_value += 300
                claims = await asyncio.gather(
                    *[service.claim('cleanup', 'owner', True) for _ in range(2)], return_exceptions=True
                )
                jobs = [job for job in claims if isinstance(job, RetentionJob)]
                self.assertEqual(len(jobs), 1, claims)
                await service.execute(jobs[0])
                self.assertEqual((await finish())['status'], 'COMPLETED')
                for k, v in files.items():
                    self.assertEqual(path(v).exists(), k not in ('own', 'retry'), k)
                vector.delete.assert_awaited_once()
                self.assertEqual(len((await client.get(API + '/history?limit=2')).json()), 2)
                await service.save(Policy(enabled=False), False)
                self.assertIsNone(await service.claim('scheduled', 'scheduler'))
                await service.save(Policy(), False)
                async with Session() as db:
                    clock.return_value = (await db.get(RetentionState, 1)).next_run
                scheduled = await service.claim('scheduled', 'scheduler')
                await service.execute(scheduled)
                self.assertIsNone(await service.claim('scheduled', 'scheduler'))
                self.assertEqual((await finish())['report']['deleted_chats'], 0)
                await self.recovery(clock)

    async def recovery(self, clock):
        clock.return_value += 2 * DAY
        self.assertIsNone(await service.claim('scheduled', 'scheduler'))
        await service.save(Policy(catch_up=True), False)
        clock.return_value += 4 * DAY
        missed = await service.claim('scheduled', 'scheduler')
        self.assertIsNotNone(missed)
        clock.return_value += service.LEASE + 1
        self.assertIsNone(await service.claim('scheduled', 'scheduler'))
        async with Session() as db:
            self.assertEqual((await db.get(RetentionJob, missed.id)).status, 'PARTIALLY_COMPLETED')
        with self.assertRaises(service.Busy):
            await service.Execution(missed).plan()
        await service.save(Policy(dry_run=False), True)
        job = await service.claim('cleanup', 'owner', True)
        worker = service.Execution(job)
        planned = await worker.plan()
        self.assertIn('active', planned)
        async with Session.begin() as db:
            await db.execute(update(Chat).where(Chat.id == 'active').values(pinned=True))
            await db.execute(update(Chat).where(Chat.id == 'recent').values(updated_at=clock.return_value))
        await worker.chats(planned)
        async with Session() as db:
            self.assertIsNotNone(await db.get(Chat, 'active'))
            self.assertIsNotNone(await db.get(Chat, 'recent'))
        await async_engine.dispose()

    def test_z_migration_rollback(self):
        from alembic import command
        from alembic.config import Config
        from open_webui.env import OPEN_WEBUI_DIR
        from open_webui.internal.db import engine
        from sqlalchemy import inspect

        cfg = Config(OPEN_WEBUI_DIR / 'alembic.ini')
        cfg.set_main_option('script_location', str(OPEN_WEBUI_DIR / 'migrations'))
        from alembic.script import ScriptDirectory
        from sqlalchemy import text

        def rows(query):
            with engine.connect() as conn:
                return conn.execute(text(query)).all()

        (head,) = ScriptDirectory.from_config(cfg).get_heads()
        self.assertEqual(rows('SELECT version_num FROM alembic_version'), [(head,)])
        chats = rows('SELECT id, updated_at FROM chat ORDER BY id')
        # Exercise the common base, original fork and official v0.14.1 as starting points.
        for start in ('3b7e1c9a5f20', 'ea4b7f019d32', '7d2f4b9c1e60'):
            with self.subTest(start=start):
                command.downgrade(cfg, '3b7e1c9a5f20')
                self.assertNotIn('retention_file', inspect(engine).get_table_names())
                command.upgrade(cfg, start)
                self.assertEqual(rows('SELECT version_num FROM alembic_version'), [(start,)])
                if start == 'ea4b7f019d32':
                    with engine.begin() as conn:
                        conn.execute(text('UPDATE retention_state SET last_attempt=123 WHERE id=1'))
                command.upgrade(cfg, 'head')
                command.upgrade(cfg, 'head')
                self.assertEqual(rows('SELECT version_num FROM alembic_version'), [(head,)])
                self.assertEqual(rows('SELECT id, updated_at FROM chat ORDER BY id'), chats)
                self.assertEqual(
                    rows('SELECT last_attempt FROM retention_state'), [(123 if start == 'ea4b7f019d32' else None,)]
                )
                self.assertTrue(
                    {'resource_pin', 'retention_job', 'retention_file'} <= set(inspect(engine).get_table_names())
                )


if __name__ == '__main__':
    unittest.main()
