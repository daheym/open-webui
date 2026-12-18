"""Owner protection and administrative retention policy. No caller supplies deletion targets."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from open_webui.internal.db import AsyncSessionLocal
from open_webui.models.chats import Chat
from open_webui.models.retention import Job, Policy, RetentionFile, RetentionJob, RetentionState
from open_webui.socket.main import emit_to_users
from open_webui.utils import retention
from open_webui.utils.auth import get_admin_user, get_verified_user
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update


async def require_json(request: Request):
    if request.method != 'GET' and request.headers.get('sec-fetch-site') == 'cross-site':
        raise HTTPException(403, 'Cross-site request rejected')
    if request.method != 'GET' and request.headers.get('content-type', '').split(';')[0] != 'application/json':
        raise HTTPException(415, 'JSON required')


router = APIRouter(dependencies=[Depends(get_admin_user), Depends(require_json)])
chat_router = APIRouter(dependencies=[Depends(require_json)])


class ChatProtection(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    protected: bool


class ChatProtectionStatus(ChatProtection):
    pinned: bool


def protection_status(row) -> ChatProtectionStatus:
    if row is None:
        raise HTTPException(404, 'Chat not found')
    return ChatProtectionStatus(protected=row.retention_protected, pinned=bool(row.pinned))


@chat_router.get('/{id}/retention-protection')
async def chat_protection(id: str, user=Depends(get_verified_user)) -> ChatProtectionStatus:
    # One small read for both controls when a chat menu opens.
    async with AsyncSessionLocal() as db:
        query = select(Chat.retention_protected, Chat.pinned).where(Chat.id == id, Chat.user_id == user.id)
        return protection_status((await db.execute(query)).one_or_none())


@chat_router.put('/{id}/retention-protection')
async def set_chat_protection(id: str, form: ChatProtection, user=Depends(get_verified_user)) -> ChatProtectionStatus:
    # The owner check and the write are atomic with respect to the cleanup worker's
    # chat row lock. Changing protection must never refresh the inactivity clock.
    async with AsyncSessionLocal.begin() as db:
        query = (
            update(Chat)
            .where(Chat.id == id, Chat.user_id == user.id)
            .values(retention_protected=form.protected)
            .returning(Chat.retention_protected, Chat.pinned)
        )
        saved = protection_status((await db.execute(query)).one_or_none())

    # Notify only the owner's sessions, after the write commits.
    await emit_to_users(
        'events',
        {'chat_id': id, 'data': {'type': 'chat:list', 'data': {'retention_protected': saved.protected}}},
        [user.id],
    )
    return saved


class Save(Policy):
    confirm: bool = False


class Run(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    mode: Literal['dry_run', 'cleanup']
    confirm: bool = False


class Status(BaseModel):
    force_dry_run: bool
    last_attempt: int | None
    last_success: int | None
    next_run: int | None
    active: str | None
    latest: Job | None
    outstanding: int
    exhausted: int
    errors: list[dict[str, int]]


@router.get('/config')
async def config() -> Policy:
    async with AsyncSessionLocal() as db:
        return retention.policy_of(await db.get(RetentionState, 1))


@router.put('/config')
async def configure(form: Save) -> Policy:
    policy = Policy(**form.model_dump(exclude={'confirm'}))
    try:
        await retention.save(policy, form.confirm)
    except PermissionError:
        raise HTTPException(403, 'Dry-run enforced by deployment')
    except retention.Busy:
        raise HTTPException(409, 'Retention job in progress')
    except retention.ConfirmationRequired:
        raise HTTPException(409, 'Confirm destructive policy')
    return policy


@router.get('/status')
async def status() -> Status:
    async with AsyncSessionLocal() as db:
        state = await db.get(RetentionState, 1)
        recent = list(await db.scalars(select(RetentionJob).order_by(RetentionJob.started.desc()).limit(10)))
        files = select(func.count()).select_from(RetentionFile)
        return Status(
            force_dry_run=retention.force_dry_run(),
            last_attempt=state.last_attempt,
            last_success=state.last_success,
            next_run=state.next_run,
            active=state.active,
            latest=recent[0] if recent else None,
            outstanding=await db.scalar(files),
            exhausted=await db.scalar(files.where(RetentionFile.attempts >= retention.MAX_ATTEMPTS)),
            errors=[j.report['errors'] for j in recent if j.report['errors']],
        )


async def start(request, mode, user, confirm=False):
    try:
        job = await retention.claim(mode, user.id, confirm)
    except retention.Throttled:
        raise HTTPException(429, 'Please wait before starting another job', headers={'Retry-After': '10'})
    except retention.Busy:
        raise HTTPException(409, 'Retention job in progress')
    except retention.ConfirmationRequired:
        raise HTTPException(409, 'Disable dry-run and confirm cleanup')
    retention.spawn(request.app, retention.execute(job, getattr(request.app.state, 'redis', None)))
    return Job.model_validate(job)


@router.post('/preview', status_code=202)
async def preview(request: Request, user=Depends(get_admin_user)) -> Job:
    return await start(request, 'preview', user)


@router.post('/run', status_code=202)
async def run(request: Request, form: Run, user=Depends(get_admin_user)) -> Job:
    return await start(request, form.mode, user, form.confirm)


@router.get('/history')
async def history(page: int = Query(1, ge=1, le=100), limit: int = Query(10, ge=1, le=50)) -> list[Job]:
    async with AsyncSessionLocal() as db:
        return list(
            await db.scalars(
                select(RetentionJob).order_by(RetentionJob.started.desc()).offset((page - 1) * limit).limit(limit)
            )
        )


@router.get('/jobs/{job_id}')
async def get_job(job_id: UUID) -> Job:
    async with AsyncSessionLocal() as db:
        job = await db.get(RetentionJob, str(job_id))
        if not job:
            raise HTTPException(404, 'Unknown job')
        return Job.model_validate(job)
