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
from sqlalchemy import delete, select, text, update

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
from open_webui.internal.db import async_engine, get_async_session
from open_webui.main import app
from open_webui.models.auths import Auths
from open_webui.models.automations import Automation, AutomationData, AutomationModel
from open_webui.models.chat_messages import ChatMessage
from open_webui.models.chats import Chat, ChatFile
from open_webui.models.files import File
from open_webui.models.knowledge import Knowledge, KnowledgeFile
from open_webui.models.retention import Policy, RetentionFile, RetentionJob, RetentionState
from open_webui.models.shared_chats import SharedChat
from open_webui.models.users import User
from open_webui.storage import provider
from open_webui.utils import automations as runs
from open_webui.utils import context_compaction as compaction
from open_webui.utils import retention as service
from open_webui.utils import retention_resources as resources
from open_webui.utils.auth import get_current_user

API = '/api/v1/admin/data-retention'
DAY = 86400


def uid():
    return str(uuid4())


class ContextWindowTests(unittest.IsolatedAsyncioTestCase):
    def test_generation_rate_uses_recent_output_counts(self):
        from open_webui.utils.response import GenerationRate

        rate = GenerationRate()
        text = {'type': 'response.output_text.delta', 'delta': 'text'}
        self.assertIsNone(rate.sample(text, 4, 10))
        self.assertIsNone(rate.sample(text, 7, 10.1))
        self.assertEqual(rate.sample(text, 14, 10.5), {'tokens_per_second': 20, 'estimated': False})
        for i in range(1, 5):
            reading = rate.sample(text, 14 + i * 5, 10.5 + i * 0.5)
        self.assertEqual(reading['tokens_per_second'], 10)
        self.assertIsNone(rate.sample(text, 34, 13))
        self.assertIsNone(rate.sample(text, 1, 13.1))
        self.assertIsNone(rate.sample(text, 8, 20))

    def test_estimate_counts_streamed_text_once(self):
        from open_webui.utils.response import GenerationRate

        rate = GenerationRate()
        text = {'type': 'response.output_text.delta', 'delta': 'a'}
        self.assertIsNone(rate.sample({'type': 'response.output_item.done', 'delta': 'ignore'}, None, 1))
        self.assertIsNone(rate.sample({'type': 'response.reasoning_text.delta', 'delta': 'reason'}, 0, 2))
        for i in range(1, 4):
            self.assertIsNone(rate.sample(text, None, 2 + i * 0.1))
        self.assertEqual(rate.sample(text, None, 2.5), {'tokens_per_second': 2, 'estimated': True})
        self.assertIsNone(rate.sample(text, 100, 3))

    @patch.object(compaction, 'CONTEXT_COMPACTION_MANUAL_ONLY', False)
    def test_compaction_thresholds(self):
        config = {'token_threshold': 80000, 'threshold_percentage': 80, 'token_cap': 100000}

        def threshold(model, override=None, **params):
            return compaction._resolve_token_threshold(
                config, {'model': model, 'params': {'compact_token_threshold': override, **params}}
            )

        model = {'max_model_len': '131072', 'context_length': 262144}
        self.assertEqual(threshold(model), 100000)
        self.assertEqual(threshold(model, '50%'), 65536)
        self.assertEqual(threshold(model, 49000), 49000)
        self.assertEqual(threshold(model, '120000'), 100000)
        self.assertEqual(threshold({'max_tokens': 1000}, '50%', num_ctx=500), 80000)
        self.assertEqual(threshold({'owned_by': 'ollama', 'ollama': model}, num_ctx=1024), 819)
        self.assertEqual(threshold({'info': {'meta': {'context_window': 1}}}, '1%'), 1)
        small = {'openai': {'context_length': 16384, 'top_provider': {'context_length': 8192}}}
        for invalid in [False, '0%', '101%', '0.5%', -1, None]:
            self.assertEqual(threshold(small, invalid), 6553)
        config['threshold_percentage'] = None
        self.assertEqual(threshold(small), 80000)
        self.assertEqual(threshold(small, '100%'), 8192)

    @patch.object(compaction, 'CONTEXT_COMPACTION_MANUAL_ONLY', False)
    async def test_percentage_uses_selected_model_for_chat_splits_and_usage(self):
        from open_webui.utils.payload import apply_chat_model_params, apply_params_to_form_data

        options = {'enable': True, 'token_threshold': 80000, 'token_cap': 80000, 'retention_percentage': 40}
        preset = {'compact_token_threshold': '75%'}
        model = {'max_model_len': 1000, 'info': {'params': preset}}
        form = {'params': {'compact_token_threshold': 123}}
        metadata = {'model': model, 'params': apply_chat_model_params(form, preset, {}, {})}
        self.assertNotIn('compact_token_threshold', apply_params_to_form_data(form, model))
        chat = SimpleNamespace(id=uid(), chat={'models': ['selected'], 'params': {'compact_token_threshold': 123}})
        messages = [{'role': role, 'content': 'sample'} for role in ['user', 'assistant', 'user']]
        with (
            patch.object(compaction, '_load_config', AsyncMock(return_value=options)),
            patch.object(compaction.Chats, 'get_messages_map_by_chat_id', AsyncMock(return_value={})),
            patch.object(compaction, '_estimate_request_tokens', return_value=750) as estimate,
        ):
            usage = await compaction.get_chat_context_usage(chat, models={'selected': model})
            self.assertEqual(usage['threshold'], 750)
            self.assertFalse((await compaction.split_messages(messages, metadata)).compacted)
            estimate.return_value = 751
            self.assertTrue((await compaction.split_messages(messages, metadata)).compacted)
            model['max_model_len'] = 2000
            self.assertFalse((await compaction.split_messages(messages, metadata)).compacted)

    async def test_manual_mode_disables_automatic_splits_and_preserves_a_summary(self):
        messages = [
            {'id': str(i), 'role': 'user' if i % 2 == 0 else 'assistant', 'content': 'sample words'} for i in range(6)
        ]
        options = {'enable': True, 'token_threshold': 2, 'token_cap': 20, 'retention_percentage': 40}
        metadata = {'params': {'compact_token_threshold': 1}}
        with patch.object(compaction, '_load_config', AsyncMock(return_value=options)):
            with patch.object(compaction, 'CONTEXT_COMPACTION_MANUAL_ONLY', False):
                self.assertTrue((await compaction.split_messages(messages, metadata)).compacted)
            with patch.object(compaction, 'CONTEXT_COMPACTION_MANUAL_ONLY', True):
                self.assertEqual(compaction._resolve_token_threshold(options, metadata), 0)
                split = await compaction.split_messages(messages, metadata)
                self.assertEqual(split.compacted, [])
                self.assertEqual(split.messages, messages)
                messages[3].update(contextSummary='saved summary', usage={'prompt_tokens': 100})
                split = await compaction.split_messages(messages, metadata)
                self.assertEqual(split.compacted, [])
                self.assertEqual(split.summary, 'saved summary')
                self.assertEqual([m['id'] for m in split.messages], ['3', '4', '5'])
                self.assertNotIn('usage', split.messages[0])
                self.assertIn('usage', messages[3])

    async def test_disabled_compaction_does_not_invoke_a_model(self):
        with patch.object(compaction, '_load_config', AsyncMock(return_value={'enable': False})):
            result = await compaction.compact_chat_branch(None, None, None, 'model', {})
            self.assertFalse(result['compacted'])
            self.assertEqual(result['reason'], 'disabled')


class AutomationModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner = SimpleNamespace(id='owner', role='admin')
        self.request = SimpleNamespace()
        self.app = SimpleNamespace(state=SimpleNamespace(MODELS={'old': {}}))
        self.automation = AutomationModel(
            id='task',
            name='Test',
            user_id='owner',
            is_active=True,
            created_at=1,
            updated_at=1,
            data=AutomationData(
                action={
                    'type': 'prompt',
                    'prompt': 'Hello',
                    'model_id': None,
                    'target': {'type': 'channel', 'channel_id': 'room'},
                }
            ).model_dump(),
        )
        self.discover = self.enterContext(patch.object(runs, 'get_all_models', new_callable=AsyncMock))
        self.filtered = self.enterContext(patch.object(runs, 'get_filtered_models', new_callable=AsyncMock))
        self.filtered.side_effect = lambda models, user: [m for m in models if m['id'] != 'private']
        settings = {'ui.default_models': 'missing, default', 'ui.model_order_list': ['second']}
        self.enterContext(patch.object(runs.Config, 'get', AsyncMock(side_effect=settings.get)))
        self.enterContext(patch.object(runs, '_build_request', AsyncMock(return_value=self.request)))
        self.enterContext(patch.object(runs.Users, 'get_user_by_id', AsyncMock(return_value=self.owner)))
        self.enterContext(patch.object(runs, 'is_verified_user', return_value=True))
        self.enterContext(
            patch.object(Auths, 'get_auth_by_id', AsyncMock(return_value=SimpleNamespace(session_stamp=1)))
        )
        self.enterContext(patch.object(runs, 'create_token', return_value='test'))
        self.enterContext(patch.object(runs, 'prompt_template', AsyncMock(return_value='Hello')))
        self.channel = self.enterContext(patch.object(runs, '_execute_channel_automation', AsyncMock()))
        self.record = self.enterContext(patch.object(runs, '_record_run', AsyncMock()))
        self.enterContext(patch('open_webui.socket.main.sio.emit', AsyncMock()))

    async def test_each_run_uses_live_owner_catalog_without_pinning(self):
        self.discover.side_effect = [
            [{'id': 'default'}, {'id': 'live', 'loaded': True}],
            [{'id': 'second'}, {'id': 'default'}],
            [{'id': 'aaa'}, {'id': 'second'}],
        ]
        for trigger, expected in [('schedule', 'live'), ('manual', 'default'), ('webhook', 'second')]:
            await runs._execute_automation(self.app, self.automation, trigger=trigger)
            self.discover.assert_awaited_with(self.request, refresh=True, user=self.owner)
            self.assertIs(self.filtered.await_args.args[1], self.owner)
            self.assertEqual(self.channel.await_args.args[4], expected)
            self.assertIsNone(self.automation.data['action']['model_id'])

    async def test_no_eligible_model_records_error_before_delivery(self):
        self.discover.return_value = [
            {'id': 'private'},
            {'id': 'hidden', 'info': {'meta': {'hidden': True}}},
            {'id': 'filter', 'pipeline': {'type': 'filter'}},
            {'id': 'agent:local'},
            {'id': 'orphan', 'preset': True, 'info': {'base_model_id': 'gone'}},
        ]
        await runs._execute_automation(self.app, self.automation)
        self.channel.assert_not_awaited()
        self.assertEqual(self.record.await_args.args[2], 'error')
        self.assertIn('No available chat model', self.record.await_args.kwargs['error'])

    async def test_fixed_model_keeps_original_behavior(self):
        self.automation.data['action']['model_id'] = 'old'
        await runs._execute_automation(self.app, self.automation)
        self.discover.assert_not_awaited()
        self.assertEqual(self.channel.await_args.args[4], 'old')

    async def test_code_prompt_resolves_after_code_runs(self):
        action = self.automation.data['action']
        action.update(type='code', code='pass')
        action.pop('prompt')
        self.enterContext(patch.object(runs.AutomationRuns, 'get_latest', AsyncMock(return_value=None)))
        self.enterContext(patch.object(runs.Automations, 'update_state_by_id', AsyncMock()))
        result = runs.AutomationCodeResult(prompt='Send this')
        self.enterContext(patch.object(runs, 'execute_automation_code', AsyncMock(return_value=result)))
        self.discover.return_value = [{'id': 'live'}]
        await runs._execute_automation(self.app, self.automation)
        self.assertEqual(self.channel.await_args.args[3:5], ('Send this', 'live'))
        self.assertIsNone(action['model_id'])

    async def test_machine_access_uses_resolved_id(self):
        self.automation.data['action']['machine'] = {'server_id': 'template:work'}
        self.discover.return_value = [{'id': 'live'}]
        template = AsyncMock(return_value=(None, {'data': {'scope': 'model'}}))
        self.enterContext(patch('open_webui.utils.machines.template_connection', template))
        access = self.enterContext(patch('open_webui.utils.machines.require_model_access', AsyncMock()))
        await runs._execute_automation(self.app, self.automation)
        access.assert_awaited_once_with(self.owner, 'live', 'template:work', self.request)
        self.assertEqual(self.channel.await_args.args[1].data['action']['model_id'], 'live')
        self.assertIsNone(self.automation.data['action']['model_id'])

    async def test_code_only_run_needs_no_provider(self):
        self.automation.data['action'] = {'type': 'code', 'code': 'pass', 'model_id': None}
        self.enterContext(patch.object(runs.AutomationRuns, 'get_latest', AsyncMock(return_value=None)))
        self.enterContext(patch.object(runs.Automations, 'update_state_by_id', AsyncMock()))
        self.enterContext(patch.object(runs, 'execute_automation_code', AsyncMock(return_value=None)))
        await runs._execute_automation(self.app, self.automation)
        self.discover.assert_not_awaited()
        self.assertEqual(self.record.await_args.args[2], 'success')


class AutomationChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_before_paging_and_expand_only_visible_chats(self):
        user = SimpleNamespace(role='user', id=uid(), archived_at=None)
        source, other = uid(), uid()

        def chat(created, automation=source, **kwargs):
            meta = {'automation_id': automation} if automation else {}
            return Chat(
                id=uid(),
                user_id=kwargs.pop('user_id', user.id),
                title=kwargs.pop('title', 'Report'),
                chat={},
                meta={**meta, **kwargs.pop('meta', {})},
                created_at=created,
                updated_at=kwargs.pop('updated_at', created),
                **kwargs,
            )

        first = chat(1, updated_at=6, title='Renamed', last_read_at=6)
        second = chat(4, retention_protected=True)
        manual = chat(3, None)
        single = chat(2, other)
        archived = chat(5, archived=True)
        self.addAsyncCleanup(async_engine.dispose)
        async with (
            Session() as db,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client,
        ):
            db.add_all(
                [
                    Automation(id=source, user_id=user.id, name='Report', data={}, created_at=1, updated_at=1),
                    first,
                    second,
                    manual,
                    single,
                    archived,
                    chat(7, pinned=True),
                    chat(8, folder_id=uid()),
                    chat(9, meta={'internal': True}),
                    chat(10, user_id=uid()),
                ]
            )
            await db.flush()

            async def listing(**params):
                result = await client.get('/api/v1/chats/', params=params)
                self.assertEqual(result.status_code, 200, result.text)
                return result.json()

            with patch.dict(app.dependency_overrides, {get_current_user: lambda: user, get_async_session: lambda: db}):
                flat = await listing()
                self.assertEqual([row['id'] for row in flat], [first.id, second.id, manual.id, single.id])
                self.assertTrue(all('automation_group' not in row for row in flat))

                grouped = await listing(group_automations=True, page=1, limit=2)
                self.assertEqual([row['id'] for row in grouped], [first.id, manual.id])
                self.assertEqual(
                    grouped[0]['automation_group'], {'id': source, 'name': 'Report', 'count': 2, 'unread_count': 1}
                )
                self.assertEqual(await listing(group_automations=True, page=2, limit=2), [flat[-1]])
                self.assertEqual(await listing(automation_id=source, page=2, limit=1), [flat[1]])
                self.assertTrue(flat[1]['retention_protected'])

                created = await listing(group_automations=True, sort_by='created_at', status='all')
                self.assertEqual(created[0]['id'], archived.id)
                self.assertEqual(created[0]['automation_group']['count'], 3)
                children = await listing(automation_id=source, sort_by='created_at', status='all')
                self.assertEqual([row['id'] for row in children], [archived.id, second.id, first.id])
                self.assertEqual(await listing(group_automations=True, status='archived'), [children[0]])

                # Imported metadata can point to an automation the owner cannot see.
                # Fall back to the chat title and keep same-named groups distinct.
                db.add(Automation(id=other, user_id=uid(), name='Private', data={}, created_at=1, updated_at=1))
                tied = chat(2, other)
                db.add(tied)
                await db.flush()
                rows = await listing(group_automations=True)
                self.assertEqual([row['id'] for row in rows], [first.id, manual.id, min(single.id, tied.id)])
                self.assertEqual(
                    rows[-1]['automation_group'], {'id': other, 'name': 'Report', 'count': 2, 'unread_count': 2}
                )


class BatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = uid()
        self.chat = uid()
        self.old = service.now() - 60 * DAY
        self.files = []
        async with Session.begin() as db:
            state = await db.get(RetentionState, 1)
            self.original = {c.name: getattr(state, c.name) for c in RetentionState.__table__.columns}
            db.add(
                User(
                    id=self.owner,
                    name='Batch',
                    email=self.owner + '@example.org',
                    created_at=self.old,
                    updated_at=self.old,
                    last_active_at=self.old,
                    profile_image_url='/user.png',
                )
            )
            db.add(
                Chat(
                    id=self.chat,
                    user_id=self.owner,
                    title='Fixture',
                    created_at=self.old,
                    updated_at=self.old,
                    chat={},
                    meta={},
                )
            )
        await service.save(Policy(dry_run=False), True)

    async def asyncTearDown(self):
        async with Session.begin() as db:
            for table, column in (
                (ChatFile, ChatFile.user_id),
                (ChatMessage, ChatMessage.user_id),
                (SharedChat, SharedChat.user_id),
                (Chat, Chat.user_id),
                (File, File.user_id),
                (RetentionFile, RetentionFile.owner),
                (RetentionJob, RetentionJob.actor),
                (User, User.id),
            ):
                await db.execute(delete(table).where(column == self.owner))
            await db.execute(update(RetentionState).where(RetentionState.id == 1).values(**self.original))
        await async_engine.dispose()

    async def attach(self, count=1, indexed=False):
        self.files = sorted((uid() for _ in range(count)), reverse=True)
        async with Session.begin() as db:
            for key in self.files:
                meta = {'size': 42}
                if indexed:
                    meta['collection_name'] = 'file-' + key
                db.add(
                    File(
                        id=key,
                        user_id=self.owner,
                        filename='fixture',
                        path=str(Path(provider.UPLOAD_DIR) / key),
                        created_at=self.old,
                        updated_at=self.old,
                        meta=meta,
                        data={},
                    )
                )
            await db.flush()
            for key in self.files:
                db.add(
                    ChatFile(
                        id=uid(),
                        user_id=self.owner,
                        chat_id=self.chat,
                        file_id=key,
                        created_at=self.old,
                        updated_at=self.old,
                    )
                )

    async def test_chat_protection_belongs_to_the_owner_and_is_independent_of_pinning(self):
        actor = SimpleNamespace(role='user', id=self.owner, archived_at=None)
        path = f'/api/v1/chats/{self.chat}/retention-protection'
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            with patch.dict(app.dependency_overrides, {get_current_user: lambda: actor}):
                self.assertEqual((await client.get(path)).json(), {'protected': False, 'pinned': False})
                actor.archived_at = self.old
                self.assertEqual((await client.put(path, json={'protected': True})).status_code, 401)
                actor.archived_at = None
                for bad in [{}, {'protected': 'false'}, {'protected': 0}, {'protected': True, 'pinned': True}]:
                    self.assertEqual((await client.put(path, json=bad)).status_code, 422)
                cross_site = await client.put(path, json={'protected': True}, headers={'Sec-Fetch-Site': 'cross-site'})
                self.assertEqual(cross_site.status_code, 403)
                for _ in range(2):
                    response = await client.put(path, json={'protected': True})
                    self.assertEqual(response.json(), {'protected': True, 'pinned': False})
                self.assertTrue(
                    (await service.Chats.get_chat_title_id_list_by_user_id(self.owner))[0].retention_protected
                )
                edited = await service.Chats.update_chat_by_id(
                    self.chat, {'title': 'Edited', 'retention_protected': False}, touch=False
                )
                self.assertTrue(edited.retention_protected)
                actor.id = uid()
                for role in ('user', 'admin'):
                    actor.role = role
                    self.assertEqual((await client.get(path)).status_code, 404)
                    self.assertEqual((await client.put(path, json={'protected': False})).status_code, 404)
                actor.id = self.owner
                actor.role = 'user'
                for pinned in (True, False, True):
                    row = await service.Chats.toggle_chat_pinned_by_id(self.chat)
                    self.assertEqual(row.updated_at, self.old)
                    self.assertEqual((await client.get(path)).json(), {'protected': True, 'pinned': pinned})
                self.assertTrue((await service.Chats.get_pinned_chats_by_user_id(self.owner))[0].retention_protected)
                response = await client.put(path, json={'protected': False})
                self.assertEqual(response.json(), {'protected': False, 'pinned': True})
                async with Session() as db:
                    self.assertEqual((await db.get(Chat, self.chat)).updated_at, self.old)
                    cutoff = service.now() - 30 * DAY
                    self.assertIsNone(await db.scalar(select(Chat.id).where(*service.eligible(Policy(), cutoff))))
                    pins_off = Policy(protect_pinned=False)
                    self.assertEqual(
                        await db.scalar(select(Chat.id).where(*service.eligible(pins_off, cutoff))), self.chat
                    )

    async def test_pin_and_lock_protect_later_attachments_without_double_counting(self):
        async with Session.begin() as db:
            await db.execute(update(Chat).where(Chat.id == self.chat).values(pinned=True, retention_protected=True))
        await self.attach()
        job = await service.claim('cleanup', self.owner, True)
        worker = service.Execution(job)
        self.assertEqual(await worker.plan(), [])
        self.assertEqual((worker.report.locked, worker.report.pinned, worker.report.protected_chats), (1, 0, 1))
        async with Session.begin() as db:
            await db.execute(update(Chat).where(Chat.id == self.chat).values(retention_protected=False))
        await service.execute(job)
        async with Session() as db:
            report = (await db.get(RetentionJob, job.id)).report
            self.assertEqual((report['locked'], report['pinned'], report['protected_chats']), (0, 1, 1))
            self.assertEqual((report['deleted_chats'], report['eligible_files']), (0, 0))
            self.assertEqual(await db.scalar(select(ChatFile.file_id)), self.files[0])
            self.assertIsNotNone(await db.get(File, self.files[0]))

    async def test_protection_is_visible_in_folder_and_archived_lists(self):
        folder = uid()
        async with Session.begin() as db:
            await db.execute(
                update(Chat).where(Chat.id == self.chat).values(folder_id=folder, retention_protected=True)
            )
        sidebar = await service.Chats.get_chats_by_folder_id_and_user_id(folder, self.owner)
        self.assertTrue(sidebar[0].retention_protected)
        shared = await service.Chats.get_all_chats_by_folder_id(folder, unread_for_user_id=self.owner)
        self.assertTrue(shared[0]['retention_protected'])
        workspace, count = await service.Chats.get_folder_chat_page(folder, self.owner)
        self.assertEqual(count, 1)
        self.assertTrue(workspace[0]['retention_protected'])
        await service.Chats.toggle_chat_archive_by_id(self.chat)
        archived = await service.Chats.get_archived_chat_list_by_user_id(self.owner)
        self.assertTrue(archived[0].retention_protected)

    async def test_lock_preserves_archived_chat_and_files_even_when_pin_protection_is_off(self):
        await self.attach(3, indexed=True)
        paths = [Path(provider.UPLOAD_DIR) / key for key in self.files]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'attachment')
        # Cover an exclusive upload, one shared with an eligible chat and a due retry.
        other = uid()
        async with Session.begin() as db:
            await db.execute(update(Chat).where(Chat.id == self.chat).values(retention_protected=True, archived=True))
            db.add(Chat(id=other, user_id=self.owner, pinned=True, created_at=self.old, updated_at=self.old, chat={}))
            await db.flush()
            db.add(
                ChatFile(
                    id=uid(),
                    user_id=self.owner,
                    chat_id=other,
                    file_id=self.files[1],
                    created_at=self.old,
                    updated_at=self.old,
                )
            )
            db.add(
                RetentionFile(
                    id=self.files[2],
                    owner=self.owner,
                    path=str(paths[2]),
                    updated=self.old,
                    indexed=1,
                    stage='verify',
                    attempts=1,
                    retry_at=0,
                )
            )
        await service.save(Policy(dry_run=False, protect_pinned=False), True)

        async def run(mode):
            async with Session.begin() as db:
                await db.execute(update(RetentionState).values(last_attempt=None, next_run=service.now()))
            job = await service.claim(mode, self.owner, True)
            await service.execute(job)
            async with Session() as db:
                record = await db.get(RetentionJob, job.id)
                self.assertEqual(record.status, 'COMPLETED', record.report)
                return record.report

        with (
            patch.object(resources, 'vector_ids', AsyncMock(return_value=['chunk'])) as read,
            patch.object(resources, 'remove_vectors', AsyncMock(return_value=1)) as remove,
        ):
            for mode in ('preview', 'dry_run', 'scheduled'):
                report = await run(mode)
                self.assertEqual((report['locked'], report['pinned'], report['protected_chats']), (1, 0, 1))
                self.assertEqual(report['eligible_chats'], 1)
                self.assertEqual(report['deleted_chats'], int(mode == 'scheduled'))
                self.assertEqual(report['shared'], 2)
                self.assertEqual(report['eligible_files'], 0)
                self.assertTrue(all(path.read_bytes() == b'attachment' for path in paths))
            read.assert_not_called()
            remove.assert_not_called()
            async with Session.begin() as db:
                self.assertIsNone(await db.get(Chat, other))
                self.assertTrue((await db.get(Chat, self.chat)).retention_protected)
                self.assertEqual(set(await db.scalars(select(ChatFile.file_id))), set(self.files))
                self.assertEqual(set(await db.scalars(select(File.id))), set(self.files))
                self.assertIsNone(await db.scalar(select(RetentionFile.id)))
                await db.execute(update(Chat).where(Chat.id == self.chat).values(retention_protected=False))
            report = await run('cleanup')
            self.assertEqual((report['locked'], report['deleted_chats'], report['deleted_files']), (0, 1, 3))
            self.assertEqual(remove.await_count, 3)
            self.assertFalse(any(path.exists() for path in paths))

    async def test_protection_saved_after_planning_prevents_deletion(self):
        from open_webui.routers.retention import ChatProtection, set_chat_protection

        await self.attach()
        worker = service.Execution(await service.claim('cleanup', self.owner, True))
        ids = await worker.plan()
        self.assertIn(self.chat, ids)
        await set_chat_protection(self.chat, ChatProtection(protected=True), user=SimpleNamespace(id=self.owner))
        await worker.chats(ids)
        self.assertEqual(worker.report.protected_chats, 1)
        self.assertEqual(worker.report.deleted_chats, 0)
        async with Session() as db:
            self.assertTrue((await db.get(Chat, self.chat)).retention_protected)
            self.assertEqual(await db.scalar(select(ChatFile.file_id)), self.files[0])
            self.assertIsNone(await db.get(RetentionFile, self.files[0]))

    async def test_preview_selects_same_files_as_cleanup_at_limit(self):
        await self.attach(service.MAX_FILES + 4)
        now = service.now()
        # One older retry must be first. The other two are still deferred or exhausted.
        async with Session.begin() as db:
            for key, due, attempts in [
                (self.files[0], now - 60, 1),
                (self.files[-1], now + 600, 1),
                (self.files[-2], now - 60, service.MAX_ATTEMPTS),
            ]:
                db.add(
                    RetentionFile(
                        id=key,
                        owner=self.owner,
                        path=str(Path(provider.UPLOAD_DIR) / key),
                        updated=self.old,
                        indexed=0,
                        stage='verify',
                        attempts=attempts,
                        retry_at=due,
                    )
                )
        selected = {}
        for mode in ('preview', 'cleanup'):
            job = await service.claim(mode, self.owner, True)
            with patch.object(service.Execution, 'process_file', new_callable=AsyncMock) as process:
                await service.execute(job)
                selected[mode] = [call.args[0] for call in process.await_args_list]
            async with Session.begin() as db:
                record = await db.get(RetentionJob, job.id)
                self.assertEqual(record.report['errors'], {'retry_pending': 1, 'retry_exhausted': 1, 'file_limit': 1})
                await db.execute(update(RetentionState).values(last_attempt=None))
        self.assertEqual(selected['cleanup'], selected['preview'])
        self.assertEqual(selected['preview'], [self.files[0], *sorted(self.files[1:-2])[: service.MAX_FILES - 1]])

    async def test_full_preview_batch_with_concurrent_writes(self):
        import math
        import time

        from sqlalchemy import func, insert

        await self.attach(service.MAX_FILES + 1)
        async with Session.begin() as db:
            rows = [
                dict(
                    id=uid(),
                    user_id=self.owner,
                    created_at=self.old + 1,
                    updated_at=self.old + 1,
                    chat={'content': 'sample' * 680},
                    meta={},
                )
                for _ in range(service.MAX_CHATS)
            ]
            await db.execute(insert(Chat), rows)
        job = await service.claim('preview', self.owner)
        samples = []
        done = asyncio.Event()

        async def writer():
            while not done.is_set():
                started = time.monotonic()
                async with Session.begin() as db:
                    await db.execute(update(User).where(User.id == self.owner).values(last_active_at=service.now()))
                samples.append(1000 * (time.monotonic() - started))
                await asyncio.sleep(0.025)

        task = asyncio.create_task(writer())
        try:
            await service.execute(job)
        finally:
            done.set()
            await task
        self.assertTrue(samples)
        async with Session() as db:
            report = (await db.get(RetentionJob, job.id)).report
            self.assertEqual(report['errors'], {'chat_limit': 1, 'file_limit': 1}, report)
            self.assertEqual(report['eligible_chats'], service.MAX_CHATS)
            self.assertEqual(report['eligible_files'], service.MAX_FILES)
            self.assertEqual(report['estimated_bytes'], 42 * service.MAX_FILES)
            self.assertEqual(
                await db.scalar(select(func.count()).select_from(Chat).where(Chat.user_id == self.owner)),
                service.MAX_CHATS + 1,
            )
            self.assertEqual(
                await db.scalar(select(func.count()).select_from(File).where(File.user_id == self.owner)),
                service.MAX_FILES + 1,
            )
            p95 = sorted(samples)[math.ceil(len(samples) * 0.95) - 1]
            print(
                f'{db.bind.dialect.name} preview {report["duration_ms"]} ms, {len(samples)} concurrent writes, '
                f'p95 {p95:.1f} ms, max {max(samples):.1f} ms',
                flush=True,
            )

    async def test_providers_allow_other_writers(self):
        await self.attach(indexed=True)
        key = self.files[0]
        calls = []

        async def probe(label, result):
            # A separate writer should be able to commit while a provider is awaited.
            async with Session.begin() as db:
                if db.bind.dialect.name == 'sqlite':
                    await db.execute(text('PRAGMA busy_timeout=250'))
                await db.execute(update(User).where(User.id == self.owner).values(name=label))
            calls.append(label)
            return result

        async def active(*args):
            return await probe('active', False)

        async def read(item):
            return await probe('read', ['chunk'])

        async def remove(item, ids):
            return await probe('vectors', len(ids))

        async def unlink(item):
            return await probe('storage', 42)

        job = await service.claim('cleanup', self.owner, True)
        with (
            patch.object(service, 'has_active_runs', active),
            patch.object(resources, 'vector_ids', read),
            patch.object(resources, 'remove_vectors', remove),
            patch.object(resources, 'remove_object', unlink),
        ):
            await service.Execution(job).run()
        self.assertEqual(set(calls), {'active', 'read', 'vectors', 'storage'})
        async with Session() as db:
            self.assertIsNone(await db.get(RetentionFile, key))
            self.assertIsNone(await db.get(File, key))

    async def test_lost_lease_does_not_advance_external_cleanup(self):
        await self.attach(indexed=True)
        key = self.files[0]

        async def lose_lease(item, ids):
            async with Session.begin() as db:
                await db.execute(update(RetentionState).values(active=uid()))
            return len(ids)

        job = await service.claim('cleanup', self.owner, True)
        with (
            patch.object(resources, 'vector_ids', AsyncMock(return_value=['chunk'])),
            patch.object(resources, 'remove_vectors', lose_lease),
            patch.object(resources, 'remove_object', AsyncMock()) as unlink,
            self.assertRaises(service.Busy),
        ):
            await service.Execution(job).run()
        unlink.assert_not_called()
        async with Session() as db:
            self.assertEqual((await db.get(RetentionFile, key)).stage, 'vectors')

    async def test_failed_vector_validation_preserves_file_and_records_retry(self):
        await self.attach(indexed=True)
        job = await service.claim('cleanup', self.owner, True)
        with patch.object(resources, 'vector_ids', AsyncMock(side_effect=resources.UnverifiedVectors)):
            worker = service.Execution(job)
            await worker.run()
        self.assertEqual(worker.report.errors, {'vector_validation': 1})
        async with Session() as db:
            self.assertIsNotNone(await db.get(File, self.files[0]))
            item = await db.get(RetentionFile, self.files[0])
            self.assertEqual((item.attempts, item.stage), (1, 'verify'))
            self.assertGreater(item.retry_at, job.started)

    async def test_reference_created_during_vector_read_protects_upload(self):
        await self.attach(indexed=True)
        key = self.files[0]

        async def read(item):
            async with Session.begin() as db:
                await db.execute(update(User).where(User.id == self.owner).values(profile_image_url='/files/' + key))
            return ['chunk']

        job = await service.claim('cleanup', self.owner, True)
        with (
            patch.object(resources, 'vector_ids', read),
            patch.object(resources, 'remove_vectors', AsyncMock()) as remove,
        ):
            worker = service.Execution(job)
            await worker.run()
        remove.assert_not_called()
        self.assertEqual(worker.report.shared, 1)
        async with Session() as db:
            self.assertIsNotNone(await db.get(File, key))

    async def test_unshare_all_revokes_links_without_snapshot_rows(self):
        from open_webui.models.access_grants import AccessGrant
        from open_webui.routers import chats

        grant_id = uid()
        try:
            async with Session.begin() as db:
                await db.execute(update(Chat).where(Chat.id == self.chat).values(share_id=uid()))
                db.add(
                    AccessGrant(
                        id=grant_id,
                        resource_type='shared_chat',
                        resource_id=self.chat,
                        principal_type='user',
                        principal_id=uid(),
                        permission='read',
                        created_at=self.old,
                    )
                )
            async with Session() as db:
                with patch.object(chats, 'publish_event', new_callable=AsyncMock):
                    self.assertTrue(await chats.unshare_all_chats(None, user=SimpleNamespace(id=self.owner), db=db))
            async with Session() as db:
                self.assertIsNone((await db.get(Chat, self.chat)).share_id)
                self.assertIsNone(await db.get(AccessGrant, grant_id))
        finally:
            async with Session.begin() as db:
                await db.execute(delete(AccessGrant).where(AccessGrant.id == grant_id))

    async def test_shared_folder_chat_pin_and_recent_completion(self):
        async with Session.begin() as db:
            await db.execute(update(Chat).where(Chat.id == self.chat).values(pinned=True, folder_id=uid()))
        query = select(Chat.id).where(Chat.id == self.chat, *service.eligible(Policy(), service.now() - 30 * DAY))
        async with Session.begin() as db:
            self.assertIsNone(await db.scalar(query))
            await db.execute(update(Chat).where(Chat.id == self.chat).values(pinned=False))
            self.assertEqual(await db.scalar(query), self.chat)
            db.add(
                ChatMessage(
                    id=uid(),
                    chat_id=self.chat,
                    user_id=self.owner,
                    role='assistant',
                    created_at=self.old,
                    updated_at=service.now(),
                    done=True,
                )
            )
            await db.flush()
            self.assertIsNone(await db.scalar(query))

    async def test_resource_references_and_ordinary_chat_deletion(self):
        from open_webui.models.artifacts import Artifact
        from open_webui.models.canvases import Canvas
        from open_webui.models.notes import Note

        await self.attach()
        key = self.files[0]
        async with Session.begin() as db:
            item = SimpleNamespace(id=key)
            for model in (Note, Canvas, Artifact):
                row = model(
                    id=uid(),
                    user_id=self.owner,
                    title='Fixture',
                    data={'reference': '/files/' + key},
                    created_at=self.old,
                    updated_at=self.old,
                )
                db.add(row)
                await db.flush()
                self.assertEqual(await resources.protected(db, item, {self.chat}), 'shared')
                await db.delete(row)
                await db.flush()
            self.assertIsNone(await resources.protected(db, item, {self.chat}))
            db.add(
                SharedChat(
                    id=uid(),
                    chat_id=self.chat,
                    user_id=self.owner,
                    chat={},
                    title='Fixture',
                    created_at=self.old,
                    updated_at=self.old,
                )
            )
        self.assertTrue(await service.Chats.delete_chat_by_id(self.chat))
        async with Session() as db:
            self.assertIsNone(await db.get(Chat, self.chat))
            self.assertIsNone(await db.scalar(select(SharedChat.id).where(SharedChat.chat_id == self.chat)))
            self.assertIsNone(await db.scalar(select(ChatFile.id).where(ChatFile.chat_id == self.chat)))
            self.assertIsNotNone(await db.get(File, key))
            self.assertIsNone(await db.get(RetentionFile, key))


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_cookie_on_plain_http_polling(self):
        from open_webui.utils.sessions import socket_token
        from starlette.requests import HTTPConnection

        def connection(*extra, scope='http', method='GET', transport='polling', client=True):
            headers = [(b'cookie', b'token=synthetic'), *extra]
            if client:
                headers.append((b'x-webui-client', b'browser'))
            return HTTPConnection(
                {
                    'type': scope,
                    'method': method,
                    'headers': headers,
                    'query_string': f'transport={transport}'.encode(),
                    'scheme': 'http',
                    'server': ('test.local', 80),
                    'path': '/ws/socket.io/',
                }
            )

        self.assertEqual(await socket_token(connection(), None), 'synthetic')
        self.assertEqual(await socket_token(connection(client=False), 'native'), 'native')
        self.assertEqual(
            await socket_token(connection((b'sec-fetch-site', b'same-origin'), client=False), None), 'synthetic'
        )
        for request in (
            connection(client=False),
            connection((b'origin', b'null')),
            connection((b'origin', b'https://other.invalid')),
            connection((b'sec-fetch-site', b'cross-site')),
            connection((b'sec-fetch-site', b'same-site')),
            connection(transport='websocket'),
            connection(scope='websocket'),
            connection(method='POST'),
        ):
            self.assertIsNone(await socket_token(request, None))
        await async_engine.dispose()


class CollaborationTests(unittest.IsolatedAsyncioTestCase):
    async def test_subfolder_writer_cannot_set_the_owners_sharing_mode(self):
        from fastapi import HTTPException
        from open_webui.routers import folders

        parent = SimpleNamespace(id=uid(), user_id=uid())
        actor = SimpleNamespace(id=uid(), role='user')
        folder = SimpleNamespace(id=uid(), name='Child', parent_id=parent.id, user_id=parent.user_id)
        with (
            patch.object(folders, 'check_folders_permission', new_callable=AsyncMock),
            patch.object(folders.Folders, 'get_folder_by_parent_id_and_user_id_and_name', return_value=None),
            patch.object(folders.Folders, 'get_folder_by_id', return_value=parent),
            patch.object(folders, '_has_folder_access', return_value=True),
            patch.object(folders.Folders, 'insert_new_folder', return_value=folder) as insert,
            patch.object(folders, 'publish_event', new_callable=AsyncMock),
        ):
            form = folders.FolderForm(name=folder.name, parent_id=parent.id)
            self.assertEqual(await folders.create_folder(None, form, actor, None), folder)
            form.data = {'share_mode': 'public'}
            with self.assertRaises(HTTPException) as denied:
                await folders.create_folder(None, form, actor, None)
            self.assertEqual(denied.exception.status_code, 403)
            self.assertEqual(insert.await_count, 1)

    async def test_canvas_save_persists_both_edits(self):
        import pycrdt
        from open_webui.socket import main as socket

        canvas = SimpleNamespace(id=uid(), data={})
        nodes = {'first': {'text': 'first edit'}, 'second': {'text': 'second edit'}}
        updates = [pycrdt.Doc({'nodes': pycrdt.Map({key: value})}).get_update() for key, value in nodes.items()]
        with (
            patch.object(socket, 'get_canvas_for_document', return_value=canvas),
            patch.object(socket.YDOC_MANAGER, 'document_exists', return_value=True),
            patch.object(socket.YDOC_MANAGER, 'get_updates', return_value=updates),
            patch.object(socket.Canvases, 'update_canvas_by_id', new_callable=AsyncMock) as save,
        ):
            event = {'content': {'nodes': {'second': nodes['second']}}}
            await socket.document_save_handler('canvas:' + canvas.id, event, {'id': uid()})
            save.assert_awaited_once()
            self.assertEqual(save.await_args.kwargs['data']['nodes'], nodes)


class Tests(unittest.TestCase):
    def test_literal_reasoning_tags_in_streamed_markdown(self):
        from open_webui.utils.reasoning_tags import MarkdownCode

        code = MarkdownCode()
        tag = '<think>'
        for sample, expected in [
            ('<think>', [False]),
            ('Use ``<think>`` here.', [True]),
            ('> ```python\n> <think>\n> ```\n<think>', [True, False]),
            ('Use `<think>` here. <think>', [True, False]),
            ('``Nested ` <think>`` then <think>', [True, False]),
            ('```<think>``` then <think>', [True, False]),
            ('```python\nvalue = "<think>"\n```\n<think>', [True, False]),
            ('  ~~~~\r\n~~~\r\n<think>\r\n~~~~~  \r\n<think>', [True, False]),
            ('```\n```not a closing fence\n<think>\n```\n<think>', [True, False]),
            (r'escaped \` <think>', [False]),
            ('unclosed `\n\n<think>', [False]),
        ]:
            with self.subTest(sample=sample):
                item = {}
                found = []
                for i in range(len(sample)):
                    if sample.startswith(tag, i):
                        found.append(code.contains(item, sample[: i + len(tag)], i))
                self.assertEqual(found, expected)

    def test_quoted_and_genuine_reasoning_in_one_delta(self):
        import re

        from open_webui.utils.middleware import _start_tag_pattern
        from open_webui.utils.reasoning_tags import MarkdownCode

        text = 'Quote ``<think>`` then <think>Real.</think>'
        pattern = re.compile(_start_tag_pattern('<think>'))
        for split in range(len(text) + 1):
            with self.subTest(split=split):
                item, code = {}, MarkdownCode()
                first = code.find_start(pattern, item, text[:split], 0, 0)
                second = code.find_start(pattern, item, text, max(0, split - 6), split)
                self.assertEqual([m.start() for m in (first, second) if m], [text.rindex('<think>')])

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

        def rows(query):
            with engine.connect() as conn:
                return conn.execute(text(query)).all()

        (head,) = ScriptDirectory.from_config(cfg).get_heads()
        self.assertEqual(rows('SELECT version_num FROM alembic_version'), [(head,)])
        chats = rows('SELECT id, updated_at FROM chat ORDER BY id')
        # Also upgrade existing fork databases with their saved policy, journal and history intact.
        fork_heads = ('ea4b7f019d32', 'ce255f3d9fbf', '94904daed80b')
        official_heads = ('3b7e1c9a5f20', '7d2f4b9c1e60', 'a8c3e5f2d917')
        for start in (*fork_heads, *official_heads):
            with self.subTest(start=start):
                command.downgrade(cfg, '3b7e1c9a5f20')
                self.assertFalse({'retention_file', 'nonce'} & set(inspect(engine).get_table_names()))
                command.upgrade(cfg, start)
                self.assertEqual(rows('SELECT version_num FROM alembic_version'), [(start,)])
                self.assertNotIn('retention_protected', {col['name'] for col in inspect(engine).get_columns('chat')})
                if start in fork_heads:
                    policy = Policy(retention_days=45).model_dump()
                    with engine.begin() as conn:
                        conn.execute(update(RetentionState).values(policy=policy, last_attempt=123, next_run=456))
                        conn.execute(
                            RetentionJob.__table__.insert().values(
                                id=uid(),
                                actor='admin',
                                mode='preview',
                                started=122,
                                finished=123,
                                status='COMPLETED',
                                policy=policy,
                                report={'eligible_chats': 3},
                            )
                        )
                        conn.execute(
                            RetentionFile.__table__.insert().values(
                                id=uid(),
                                owner='owner',
                                path='fixture',
                                updated=120,
                                indexed=1,
                                stage='vectors',
                                attempts=2,
                                retry_at=900,
                            )
                        )
                    before = {name: rows(f'SELECT * FROM retention_{name}') for name in ('state', 'job', 'file')}
                elif start == 'a8c3e5f2d917':
                    with engine.begin() as conn:
                        conn.execute(text("INSERT INTO nonce (id, expires_at) VALUES ('fixture', 12345)"))
                command.upgrade(cfg, 'head')
                command.upgrade(cfg, 'head')
                self.assertEqual(rows('SELECT version_num FROM alembic_version'), [(head,)])
                self.assertEqual(rows('SELECT id, updated_at FROM chat ORDER BY id'), chats)
                self.assertEqual(rows('SELECT id FROM chat WHERE retention_protected IS NOT FALSE'), [])
                if start in fork_heads:
                    for name, saved in before.items():
                        self.assertEqual(rows(f'SELECT * FROM retention_{name}'), saved)
                else:
                    self.assertEqual(rows('SELECT last_attempt FROM retention_state'), [(None,)])
                self.assertEqual(rows('SELECT expires_at FROM nonce'), [(12345,)] if start == 'a8c3e5f2d917' else [])
                self.assertTrue(
                    {'resource_pin', 'retention_job', 'retention_file'} <= set(inspect(engine).get_table_names())
                )
                self.assertIn('ix_nonce_expires_at', {idx['name'] for idx in inspect(engine).get_indexes('nonce')})


if __name__ == '__main__':
    unittest.main()
