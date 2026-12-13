"""Database-coordinated, bounded data retention worker."""

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from open_webui.internal.db import AsyncSessionLocal
from open_webui.models.chat_messages import ChatMessage
from open_webui.models.chats import Chat, ChatFile, Chats
from open_webui.models.files import File
from open_webui.models.notifications import emit_changes
from open_webui.models.retention import Policy, Report, RetentionFile, RetentionJob, RetentionState
from open_webui.models.users import User
from open_webui.runs import has_active_runs
from open_webui.utils import retention_resources as resources
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import aliased, load_only

log = logging.getLogger(__name__)
MAX_CHATS = 500
MAX_FILES = 100
MAX_ATTEMPTS = 5
LEASE = 900


class Busy(Exception):
    pass


class Throttled(Exception):
    pass


class ConfirmationRequired(Exception):
    pass


def now():
    return int(time.time())


async def lock(db, token=None):
    # A write acquires SQLite's writer lock even where FOR UPDATE is ignored.
    # On PostgreSQL this only serializes the singleton policy row.
    stmt = update(RetentionState).where(RetentionState.id == 1)
    if token:
        stmt = stmt.where(RetentionState.active == token)
    result = await db.execute(stmt.values(heartbeat=now() if token else RetentionState.heartbeat))
    if result.rowcount != 1:
        raise Busy()
    return await db.get(RetentionState, 1)


def force_dry_run():
    # Only an explicit false can turn off a configured deployment lock.
    return os.getenv('DATA_RETENTION_FORCE_DRY_RUN', 'false').lower() != 'false'


def policy_of(state):
    policy = Policy.model_validate(state.policy) if state.policy is not None else Policy.defaults()
    if force_dry_run():
        policy.dry_run = True
    return policy


async def save(policy, confirm):
    if not policy.dry_run and force_dry_run():
        raise PermissionError('Dry-run enforced by deployment')
    async with AsyncSessionLocal.begin() as db:
        state = await lock(db)
        if state.active:
            raise Busy()
        if not policy.dry_run and not confirm:
            raise ConfirmationRequired()
        state.policy = policy.model_dump()
        state.next_run = policy.next_run(now())


async def claim(mode, actor, confirm=False):
    async with AsyncSessionLocal.begin() as db:
        state = await lock(db)
        stamp = now()
        policy = policy_of(state)
        if state.policy is None:
            state.policy = policy.model_dump()
            state.next_run = policy.next_run(stamp)
        if state.active:
            if stamp - state.heartbeat < LEASE:
                raise Busy()
            stale = await db.get(RetentionJob, state.active)
            stale.status = 'PARTIALLY_COMPLETED'
            log.warning('retention job=%s failure=interrupted', stale.id)
            stale.finished = stamp
            stale.report = {**stale.report, 'errors': {**stale.report['errors'], 'interrupted': 1}}
            state.active = None
        if mode == 'scheduled':
            if not policy.enabled or state.next_run is None or state.next_run > stamp:
                return None
            late = stamp - state.next_run
            state.next_run = policy.next_run(stamp)
            if late > 300 and not policy.catch_up:
                skipped = Report(skipped={'missed_schedule': 1})
                db.add(
                    RetentionJob(
                        id=str(uuid4()),
                        mode=mode,
                        actor=actor,
                        status='SKIPPED',
                        started=stamp,
                        finished=stamp,
                        policy=policy.model_dump(),
                        report=skipped.model_dump(),
                    )
                )
                await prune(db)
                log.info('retention skipped missed daily execution')
                return None
        elif state.last_attempt and stamp - state.last_attempt < 10:
            raise Throttled()
        if mode == 'cleanup' and (not confirm or policy.dry_run):
            raise ConfirmationRequired()
        state.active = str(uuid4())
        state.heartbeat = state.last_attempt = stamp
        job = RetentionJob(
            id=state.active,
            mode=mode,
            actor=actor,
            status='PENDING',
            started=stamp,
            policy=policy.model_dump(),
            report=Report().model_dump(),
        )
        db.add(job)
        return job


def expired(cutoff):
    # Chat timestamps and normalized message timestamps are seconds. last_read_at
    # and per-reader view state intentionally do not participate.
    recent = (
        select(ChatMessage.id)
        .where(
            ChatMessage.chat_id == Chat.id,
            or_(
                ChatMessage.created_at >= cutoff,
                ChatMessage.updated_at >= cutoff,
                ChatMessage.updated_at.is_(None),
                ChatMessage.done.is_(False),
            ),
        )
        .exists()
    )
    attachments = (
        select(ChatFile.id)
        .where(ChatFile.chat_id == Chat.id, or_(ChatFile.updated_at >= cutoff, ChatFile.created_at >= cutoff))
        .exists()
    )
    return (
        ~attachments,
        Chat.created_at > 0,
        Chat.created_at < cutoff,
        Chat.updated_at > 0,
        Chat.updated_at < cutoff,
        ~recent,
    )


def eligible(policy, cutoff):
    child = aliased(Chat)
    parent = child.meta['parent_chat_id'].as_string()
    return (
        *expired(cutoff),
        Chat.user_id.in_(select(User.id)),
        Chat.user_id != '',
        Chat.timer_at.is_(None),
        Chat.meta['internal'].as_boolean().is_not(True),
        Chat.id.not_in(select(parent).where(parent.is_not(None))),
        Chat.pinned.is_not(True) if policy.protect_pinned else True,
        True if policy.include_archived else Chat.archived.is_(False),
    )


class Execution:
    def __init__(self, job, redis=None):
        self.redis = redis
        self.job = job
        self.policy = Policy.model_validate(job.policy)
        self.destructive = job.mode in ('cleanup', 'scheduled') and not self.policy.dry_run and not force_dry_run()
        self.cutoff = job.started - self.policy.retention_days * 86400
        self.report = Report()
        self.start = time.monotonic()
        self.planned = set()
        self.files = {}

    @asynccontextmanager
    async def transaction(self):
        async with AsyncSessionLocal.begin() as db:
            if self.destructive:
                await lock(db, self.job.id)
            yield db
            await lock(db, self.job.id)
            self.report.duration_ms = int((time.monotonic() - self.start) * 1000)
            await db.execute(
                update(RetentionJob)
                .where(RetentionJob.id == self.job.id)
                .values(status='RUNNING', report=self.report.model_dump())
            )

    async def plan(self):
        async with self.transaction() as db:
            count = select(func.count()).select_from(Chat)
            self.report.scanned = await db.scalar(count)
            old = count.where(*expired(self.cutoff))
            self.report.expired = await db.scalar(old)
            if self.policy.protect_pinned:
                self.report.pinned = await db.scalar(old.where(Chat.pinned.is_(True)))
            ids = list(
                await db.scalars(
                    select(Chat.id)
                    .where(*eligible(self.policy, self.cutoff))
                    .order_by(Chat.updated_at, Chat.id)
                    .limit(MAX_CHATS + 1)
                )
            )
            self.report.protected_chats = self.report.expired - await db.scalar(
                count.where(*eligible(self.policy, self.cutoff))
            )
            if len(ids) > MAX_CHATS:
                self.report.count('chat_limit', error=True)
            return ids[:MAX_CHATS]

    async def chats(self, ids):
        recipients = set()
        async with self.transaction() as db:
            # Lock before the second eligibility check. Do not cascade into children.
            if self.destructive:
                await db.execute(select(Chat.id).where(Chat.id.in_(ids)).order_by(Chat.id).with_for_update())
                locked = await db.stream_scalars(
                    select(ChatMessage.id)
                    .where(ChatMessage.chat_id.in_(ids))
                    .with_for_update()
                    .execution_options(yield_per=500)
                )
                async for _ in locked.partitions():
                    pass
            chats = {
                c.id: c
                for c in await db.scalars(
                    select(Chat)
                    .options(load_only(Chat.id, Chat.user_id))
                    .where(Chat.id.in_(ids), *eligible(self.policy, self.cutoff))
                )
            }
            for key in list(chats):
                if await has_active_runs(self.redis, key):
                    del chats[key]
            self.planned.update(chats)
            self.report.eligible_chats += len(chats)
            if len(chats) < len(ids):
                self.report.count('changed_chat')
                self.report.protected_chats += len(ids) - len(chats)
            if self.policy.cleanup_files and chats:
                await self.discover(db, chats)
            if self.destructive:
                for key in chats:
                    recipients.update(await Chats.delete_chat_rows(key, db))
                    self.report.deleted_chats += 1
        if recipients:
            await emit_changes(recipients)

    async def discover(self, db, chats):
        # Avoid materializing an entire batch of extracted document bodies.
        links = await db.stream(
            select(ChatFile, File)
            .outerjoin(File, ChatFile.file_id == File.id)
            .where(ChatFile.chat_id.in_(chats.keys()))
            .limit(1001)
            .execution_options(yield_per=10)
        )
        candidates = {}
        linked = set()
        total = 0
        async for link, file in links:
            total += 1
            if total > 1000:
                raise ValueError('attachment_limit')
            linked.add(link.file_id)
            item = resources.candidate(file, link, chats[link.chat_id], self.cutoff, self.policy)
            if isinstance(item, str):
                self.report.count(item)
                if item == 'knowledge_origin':
                    self.report.knowledge += 1
            elif item.id not in self.files:
                candidates[item.id] = item
        self.files.update(candidates)
        if self.destructive and candidates:
            existing = set(await db.scalars(select(RetentionFile.id).where(RetentionFile.id.in_(candidates.keys()))))
            db.add_all([row for key, row in candidates.items() if key not in existing])
        await self.unverified_attachments(db, chats, linked)

    async def unverified_attachments(self, db, chats, linked):
        # JSON may identify additional uploads, but never proves ownership.
        for model, column, foreign_key in (
            (Chat, Chat.chat['files'], Chat.id),
            (ChatMessage, ChatMessage.files, ChatMessage.chat_id),
        ):
            rows = await db.stream_scalars(
                select(column).select_from(model).where(foreign_key.in_(chats.keys())).execution_options(yield_per=50)
            )
            async for group in rows:
                if isinstance(group, list):
                    for entry in group:
                        if isinstance(entry, dict) and entry.get('type') in ('file', 'image'):
                            if not isinstance(entry.get('id'), str) or entry['id'] not in linked:
                                self.report.count('unverified_attachment')

    async def protection(self, db, item, file):
        key = item.id
        reason = None
        if not resources.safe_path(key, item.path) or item.updated >= self.cutoff:
            reason = 'invalid_or_recent'
        elif item.stage == 'verify':
            reason = resources.revalidate(item, file, self.policy)
        elif file:
            reason = 'reused_identifier'
        if not reason:
            reason = await resources.protected(db, item, () if self.destructive else self.planned)
        return reason

    async def inspect_vectors(self, item):
        try:
            ids = await resources.vector_ids(item) if item.stage != 'storage' else []
        except resources.UnverifiedVectors:
            self.report.count('unverified_vectors')
            self.failure(item, 'vector_validation')
            return
        except Exception:
            self.failure(item, 'vector_read')
            return
        return ids

    async def preserve(self, db, item, reason):
        self.report.count(reason)
        self.report.shared += int(reason == 'shared')
        self.report.knowledge += int(reason == 'knowledge')
        if self.destructive and item.stage == 'verify':
            await db.delete(item)
        elif item.stage != 'verify':
            self.failure(item, 'protected_on_retry')

    async def process_file(self, key):
        async with self.transaction() as db:
            item = await db.get(RetentionFile, key) or self.files.get(key)
            if not item:
                return
            if item.attempts >= MAX_ATTEMPTS or item.retry_at > now():
                self.report.count('retry_exhausted' if item.attempts >= MAX_ATTEMPTS else 'retry_pending', error=True)
                return
            if item.attempts:
                self.report.retries += 1
            stmt = select(File).where(File.id == key)
            file = await db.scalar(stmt.with_for_update() if self.destructive else stmt)
            reason = await self.protection(db, item, file)
            if reason:
                await self.preserve(db, item, reason)
                return
            ids = await self.inspect_vectors(item)
            if ids is None:
                return
            self.report.eligible_files += 1
            self.report.eligible_vectors += len(ids)
            size = (file.meta or {}).get('size') if file else None
            self.report.estimated_bytes += resources.local_bytes(item.path) or (
                size if isinstance(size, int) and size > 0 else 0
            )
            if not self.destructive:
                return
            if item.stage == 'verify':
                # Logical removal and durable intent commit together before any
                # external IO. New attachments cannot resolve a deleted file.
                if item.indexed and await resources.protected(db, item):
                    self.report.count('new_reference')
                    await db.delete(item)
                    return
                await db.delete(file)
                item.stage = 'vectors' if item.indexed else 'storage'
        await self.dispatch(key)

    async def dispatch(self, key):
        for stage in ('vectors', 'storage'):
            async with self.transaction() as db:
                item = await db.get(RetentionFile, key)
                if not item or item.stage != stage:
                    continue
                if (
                    await db.get(File, key)
                    or await resources.protected(db, item)
                    or not resources.safe_path(key, item.path)
                ):
                    self.failure(item, 'protected_on_retry')
                    return
                try:
                    if stage == 'vectors':
                        ids = await resources.vector_ids(item)
                        self.report.deleted_vectors += await resources.remove_vectors(item, ids)
                        item.stage = 'storage'
                    else:
                        self.report.reclaimed_bytes += await resources.remove_object(item)
                        self.report.deleted_files += 1
                        await db.delete(item)
                except Exception:
                    self.failure(item, stage)
                    return

    def failure(self, item, category):
        self.report.count(category, error=True)
        if self.destructive:
            item.attempts += 1
            item.error = category
            item.retry_at = now() + 60 * 2**item.attempts

    async def run(self):
        ids = await self.plan()
        for start in range(0, len(ids), 20):
            if time.monotonic() - self.start > 600:
                self.report.count('time_limit', error=True)
                return
            await self.chats(ids[start : start + 20])
        if self.policy.cleanup_files:
            async with self.transaction() as db:
                keys = list(
                    await db.scalars(
                        select(RetentionFile.id)
                        .where(RetentionFile.attempts < MAX_ATTEMPTS, RetentionFile.retry_at <= now())
                        .order_by(RetentionFile.retry_at, RetentionFile.id)
                        .limit(MAX_FILES + 1)
                    )
                )
                if await db.scalar(select(RetentionFile.id).where(RetentionFile.attempts >= MAX_ATTEMPTS).limit(1)):
                    self.report.count('retry_exhausted', error=True)
                if await db.scalar(select(RetentionFile.id).where(RetentionFile.retry_at > now()).limit(1)):
                    self.report.count('retry_pending', error=True)
            keys = list(dict.fromkeys(keys + list(self.files)))
            if len(keys) > MAX_FILES:
                self.report.count('file_limit', error=True)
            for key in keys[:MAX_FILES]:
                if time.monotonic() - self.start > 600:
                    self.report.count('time_limit', error=True)
                    return
                await self.process_file(key)


async def prune(db):
    await db.flush()
    keep = select(RetentionJob.id).order_by(RetentionJob.started.desc(), RetentionJob.id).limit(100)
    await db.execute(
        delete(RetentionJob).where(RetentionJob.id.not_in(keep)).execution_options(synchronize_session=False)
    )


async def execute(job, redis=None):
    worker = Execution(job, redis)
    failed = False
    try:
        await worker.run()
    except Busy:
        return
    except Exception as exc:
        failed = True
        log.error('retention job=%s failure=%s', job.id, type(exc).__name__)
    async with AsyncSessionLocal.begin() as db:
        state = await lock(db, job.id)
        record = await db.get(RetentionJob, job.id)
        report = Report(**record.report) if failed else worker.report
        if failed:
            report.count('interrupted_or_database', error=True)
        report.duration_ms = int((time.monotonic() - worker.start) * 1000)
        record.report = report.model_dump()
        record.finished = now()
        state.active = None
        record.status = 'COMPLETED'
        if report.errors:
            record.status = 'FAILED' if failed and not report.deleted_chats else 'PARTIALLY_COMPLETED'
        elif job.mode != 'preview':
            state.last_success = record.finished
        await prune(db)
    log.info(
        'retention %s',
        json.dumps(
            {
                'job': job.id,
                'mode': job.mode,
                'started': job.started,
                'finished': record.finished,
                'status': record.status,
                'policy': job.policy,
                'report': record.report,
            }
        ),
    )


async def scheduler(app):
    while True:
        try:
            async with AsyncSessionLocal() as db:
                state = await db.get(RetentionState, 1)
                due = state.policy is None or (state.next_run and state.next_run <= now())
                stale = state.active and state.heartbeat <= now() - LEASE
            if due or stale:
                job = await claim('scheduled', 'scheduler')
                if job:
                    spawn(app, execute(job, app.state.redis))
        except Busy:
            pass
        except Exception as exc:
            log.error('retention scheduler failure=%s', type(exc).__name__)
        await asyncio.sleep(30)


def spawn(app, coroutine):
    task = asyncio.create_task(coroutine)
    app.state.retention_tasks.add(task)

    def finished(task):
        app.state.retention_tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error('retention worker stopped category=%s', type(task.exception()).__name__)

    task.add_done_callback(finished)
    return task


async def shutdown(app):
    app.state.retention_scheduler.cancel()
    await asyncio.gather(app.state.retention_scheduler, return_exceptions=True)
    tasks = list(app.state.retention_tasks)
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=20)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
