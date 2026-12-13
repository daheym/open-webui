"""Conservative attachment discovery and external cleanup for retention."""

import asyncio
import re
from pathlib import Path
from uuid import UUID

from open_webui.config import VECTOR_DB
from open_webui.internal.db import Base, JSONField
from open_webui.models.chat_messages import ChatMessage
from open_webui.models.chat_views import ChatViewState
from open_webui.models.chats import Chat, ChatFile
from open_webui.models.files import File
from open_webui.models.knowledge import KnowledgeFile
from open_webui.models.retention import RetentionFile
from open_webui.models.shared_chats import SharedChat
from open_webui.retrieval.vector.async_client import ASYNC_VECTOR_DB_CLIENT as vectors
from open_webui.retrieval.vector.main import strict_reads
from open_webui.storage import provider
from sqlalchemy import JSON, String, Text, cast, literal, or_, select, union_all


def safe_path(file_id, path):
    """Match the exact object namespace produced by upload_file_handler."""
    if (
        not path
        or not isinstance(path, str)
        or len(path) > 2048
        or re.search(r'[\\\x00-\x1f]', path)
        or '..' in path.split('/')
    ):
        return False
    try:
        if str(UUID(file_id)) != file_id:
            return False
    except ValueError:
        return False
    name = path.split('/')[-1]
    if not re.fullmatch(re.escape(file_id) + r'(?:_.+|\.[a-zA-Z0-9]+)?', name):
        return False
    if len(name.encode()) > 255:
        return False
    root = Path(provider.UPLOAD_DIR)
    local = root / name
    if (
        any(p.is_symlink() for p in root.parents)
        or root.is_symlink()
        or local.is_symlink()
        or (local.exists() and not local.is_file())
    ):
        return False
    return matches_provider(path, name, local)


def matches_provider(path, name, local):
    storage = provider.Storage
    if isinstance(storage, provider.LocalStorageProvider):
        return path == str(local)
    if isinstance(storage, provider.S3StorageProvider):
        return path == f's3://{storage.bucket_name}/{Path(storage.key_prefix) / name}'
    if isinstance(storage, provider.GCSStorageProvider):
        return path == f'gs://{storage.bucket_name}/{name}'
    if isinstance(storage, provider.AzureStorageProvider):
        return path == f'{storage.endpoint}/{storage.container_name}/{name}'
    return False


def candidate(file, link, chat, cutoff, policy):
    if not file or file.user_id != chat.user_id or link.user_id != chat.user_id:
        return 'ownership'
    if not link.created_at or not link.updated_at or max(link.created_at, link.updated_at) >= cutoff:
        return 'recent_link'
    if not safe_path(file.id, file.path):
        return 'unsafe_path'
    if (
        not file.updated_at
        or not file.created_at
        or min(file.created_at, file.updated_at) < 1
        or max(file.created_at, file.updated_at) >= cutoff
    ):
        return 'file_activity'
    if (file.meta is not None and not isinstance(file.meta, dict)) or (
        file.data is not None and not isinstance(file.data, dict)
    ):
        return 'invalid_metadata'
    return check_origin(file, link, chat, policy)


def check_origin(file, link, chat, policy):
    meta = file.meta or {}
    origin = meta.get('data') or {}
    if not isinstance(origin, dict) or origin.get('channel_id') or origin.get('chat_id') not in (None, chat.id):
        return 'ambiguous_origin'
    # A user can attach a previously independent library file. Without
    # explicit generation provenance, require upload near the first chat link.
    if not origin.get('chat_id') and abs(link.created_at - file.created_at) > 3600:
        return 'independent_upload'
    if policy.protect_knowledge and origin.get('knowledge_id'):
        return 'knowledge_origin'
    if meta.get('collection_name') not in (None, f'file-{file.id}'):
        return 'other_collection'
    if (file.data or {}).get('status') in ('pending', 'processing'):
        return 'processing'
    return RetentionFile(
        id=file.id,
        owner=file.user_id,
        path=file.path,
        updated=file.updated_at,
        indexed=int(bool(meta.get('collection_name'))),
        stage='verify',
        attempts=0,
        retry_at=0,
    )


def revalidate(item, file, policy):
    if not file or (file.path, file.user_id, file.updated_at) != (item.path, item.owner, item.updated):
        return 'changed_file'
    meta = file.meta or {}
    data = file.data or {}
    if not isinstance(meta, dict) or not isinstance(data, dict):
        return 'invalid_metadata'
    origin = meta.get('data') or {}
    if not isinstance(origin, dict) or origin.get('channel_id'):
        return 'ambiguous_origin'
    if policy.protect_knowledge and origin.get('knowledge_id'):
        return 'knowledge_origin'
    expected = f'file-{item.id}' if item.indexed else None
    if meta.get('collection_name') != expected or data.get('status') in ('processing', 'pending'):
        return 'changed_file'
    return None


async def protected(db, item, excluding=()):
    """Scan indirect references too, including snapshots, configuration and linked history.

    Use bound UUIDs only. False positives are intentional. Never return matching content.
    """
    if await db.scalar(select(KnowledgeFile.id).where(KnowledgeFile.file_id == item.id).limit(1)):
        return 'knowledge'
    owners = {
        Chat.__table__: Chat.id,
        ChatFile.__table__: ChatFile.chat_id,
        ChatMessage.__table__: ChatMessage.chat_id,
        SharedChat.__table__: SharedChat.chat_id,
        ChatViewState.__table__: ChatViewState.chat_id,
    }
    checks = []
    for table in Base.metadata.tables.values():
        if table.name.startswith('retention_') or table.name in ('auth', 'api_key', 'auth_session', 'oauth_session'):
            continue
        columns = [c for c in table.c if isinstance(c.type, (JSON, JSONField, String))]
        if not columns:
            continue
        conditions = [cast(c, Text).ilike('%' + item.id + '%') for c in columns]
        query = select(literal(1)).select_from(table).where(or_(*conditions))
        if table is File.__table__:
            query = query.where(File.id != item.id)
        if table in owners and excluding:
            query = query.where(owners[table].not_in(excluding))
        checks.append(query)
    return 'shared' if await db.scalar(union_all(*checks).limit(1)) else None


class UnverifiedVectors(Exception):
    pass


async def vector_ids(item):
    if not item.indexed:
        return []
    name = f'file-{item.id}'
    token = strict_reads.set(True)
    try:
        result = await vectors.get(collection_name=name)
    finally:
        strict_reads.reset(token)
    if result is None:
        raise UnverifiedVectors()
    if not result.ids or len(result.ids) != 1 or not result.metadatas or len(result.metadatas) != 1:
        raise UnverifiedVectors()
    ids, metadata = result.ids[0], result.metadatas[0]
    if len(ids) != len(metadata) or len(ids) > 10000 or len(set(ids)) != len(ids):
        raise UnverifiedVectors()
    for key, meta in zip(ids, metadata):
        if (
            not isinstance(key, str)
            or not re.fullmatch(r'[a-zA-Z0-9._:-]{1,256}', key)
            or not isinstance(meta, dict)
            or meta.get('file_id') != item.id
            or meta.get('created_by') != item.owner
        ):
            raise UnverifiedVectors()
    return ids


async def remove_vectors(item, ids):
    # Some backends return only one page. Require progress and verify emptiness.
    removed = set()
    for _ in range(100):
        if not ids:
            return len(removed)
        if removed.intersection(ids) or len(removed) + len(ids) > 10000:
            raise UnverifiedVectors()
        if VECTOR_DB == 'pinecone':
            # Pinecone ID deletion is global; its filter API adds the collection.
            await vectors.delete(
                collection_name=f'file-{item.id}', filter={'file_id': item.id, 'created_by': item.owner}
            )
        else:
            for start in range(0, len(ids), 100):
                await vectors.delete(collection_name=f'file-{item.id}', ids=ids[start : start + 100])
        removed.update(ids)
        ids = await vector_ids(item)
    raise UnverifiedVectors()


def local_bytes(path):
    if not isinstance(provider.Storage, provider.LocalStorageProvider):
        return 0
    try:
        return Path(path).lstat().st_size
    except FileNotFoundError:
        return 0


async def remove_object(item):
    if not safe_path(item.id, item.path):
        raise ValueError('unsafe_path')
    size = local_bytes(item.path)
    if isinstance(provider.Storage, provider.LocalStorageProvider) and not Path(item.path).exists():
        return 0
    try:
        await asyncio.to_thread(provider.Storage.delete_file, item.path)
    except FileNotFoundError:
        return 0
    except RuntimeError as exc:
        # GCS/Azure wrap provider-specific 404s; a previous attempt may have succeeded.
        if getattr(exc.__cause__, 'status_code', None) != 404 and getattr(exc.__cause__, 'code', None) != 404:
            raise
        await asyncio.to_thread(provider.LocalStorageProvider.delete_file, item.path)
    return size
