"""Run by stdin in a fresh, network-isolated application container."""

import asyncio
import importlib.util
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

if not __debug__ or os.getenv('RETENTION_TEST') != 'synthetic':
    raise SystemExit('Requires a synthetic test container')

with tempfile.TemporaryDirectory() as test:
    os.environ.update(
        DATA_DIR=test,
        STATIC_DIR=str(Path(test) / 'static'),
        DATABASE_URL='sqlite:///' + test + '/db',
        WEBUI_SECRET_KEY=secrets.token_hex(32),
        OFFLINE_MODE='true',
        VECTOR_DB='chroma',
        CHROMA_HTTP_HOST='',
        HF_HUB_OFFLINE='1',
        OMP_NUM_THREADS='1',
        ANONYMIZED_TELEMETRY='false',
    )
    from open_webui.config import (
        CHROMA_DATA_PATH,
        EMBEDDING_MODEL,
        EMBEDDING_MODEL_TRUST_REMOTE_CODE,
        RERANKING_MODEL_TRUST_REMOTE_CODE,
    )
    from open_webui.main import app
    from open_webui.retrieval.vector.dbs import chroma_native
    from open_webui.retrieval.vector.factory import get_vector_db_client
    from open_webui.retrieval.vector.main import VectorItem
    from open_webui.utils import retention_resources as resources
    from sentence_transformers import SentenceTransformer

    assert not EMBEDDING_MODEL_TRUST_REMOTE_CODE and not RERANKING_MODEL_TRUST_REMOTE_CODE
    assert Path(CHROMA_DATA_PATH).resolve().is_relative_to(Path(test))
    assert not any('/api/v2/tenants' in getattr(route, 'path', '') for route in app.routes)
    client = get_vector_db_client()
    assert isinstance(client, chroma_native.NativeChromaClient)
    assert (Path(CHROMA_DATA_PATH) / 'chroma.sqlite3').is_file()
    assert importlib.util.find_spec('chromadb') is None
    assert not hasattr(chroma_native.chroma, 'cli')
    assert not hasattr(client._db, 'update_collection')
    assert not hasattr(client._db, 'get_collection_by_id')
    for parameter in ('configuration_json_str', 'schema_str'):
        try:
            client._db.create_collection('invalid-settings', **{parameter: '{}'})
        except TypeError as exc:
            assert parameter in str(exc)
        else:
            raise AssertionError(f'Unexpected Chroma creation parameter {parameter}')
    assert not client.has_collection('invalid-settings')
    remote = subprocess.run(
        [sys.executable, '-c', 'import open_webui.config'],
        env=dict(os.environ, CHROMA_HTTP_HOST='remote.invalid'),
        capture_output=True,
        timeout=60,
    )
    assert remote.returncode != 0 and b'cannot connect to CHROMA_HTTP_HOST' in remote.stderr

    sample = 'test-collection'
    assert client.search(sample, [[1, 0]]) is None
    assert client.query(sample, {}) is None
    first = VectorItem(id='a', vector=[1, 0], text='first', metadata={'group': 'x'})
    second = VectorItem(id='b', vector=[0, 1], text='second', metadata={'group': 'y'})
    client.insert(sample, [first, second])
    assert client.has_collection(sample) and sample in client.list_collections()
    result = client.search(sample, [[1, 0], [0, 1]], limit=2)
    assert result.ids == [['a', 'b'], ['b', 'a']]
    assert result.distances == [[1, 0.5], [1, 0.5]]
    assert client.search(sample, [[0, 1]], filter={'group': 'x'}).ids == [['a']]
    assert client.query(sample, {'group': {'$in': ['y']}}, limit=1).documents == [['second']]
    first.text = 'revised'
    client.upsert(sample, [first])
    client.delete(sample, filter={'group': 'y'})
    client.delete(sample, ids=[])
    assert client.get(sample).documents == [['revised']]
    client.delete_collection(sample)
    assert not client.has_collection(sample)

    # Cross the native SQLite write limit and the application's read page size.
    size = max(client._db.get_max_batch_size(), chroma_native.GET_PAGE_SIZE) + 1
    records = [
        {'id': str(n), 'vector': [n % 23, 1, n % 41], 'text': f'row {n}', 'metadata': {'position': n}}
        for n in range(size)
    ]
    client.insert(sample, records)
    result = client.get(sample)
    assert set(result.ids[0]) == {row['id'] for row in records}
    for key, text, meta in zip(result.ids[0], result.documents[0], result.metadatas[0], strict=True):
        assert text == f'row {key}' and meta['position'] == int(key)
    client.delete_collection(sample)
    print(f'Chroma batch and page boundaries passed with {size} vectors.')

    model = SentenceTransformer(EMBEDDING_MODEL, local_files_only=True, trust_remote_code=False, device='cpu')
    document = 'The synthetic blue notebook is on the desk.'
    vectors = model.encode([document, 'Where is the blue notebook?']).tolist()
    item = SimpleNamespace(id=str(uuid4()), owner='synthetic', indexed=True)
    file_collection = 'file-' + item.id
    chunk = str(uuid4())
    point = {
        'id': chunk,
        'text': document,
        'vector': vectors[0],
        'metadata': {'file_id': item.id, 'created_by': item.owner},
    }
    for name in (file_collection, 'knowledge-test'):
        client.insert(name, [point])
        assert client.search(name, [vectors[1]], limit=1).documents == [[document]]

    async def verify():
        ids = await resources.vector_ids(item)
        assert ids == [chunk]
        assert await resources.remove_vectors(item, ids) == 1
        assert await resources.vector_ids(item) == []

    asyncio.run(verify())
    assert client.search('knowledge-test', [vectors[1]], limit=1).ids == [[chunk]]
    client.reset()
    assert not client.list_collections()
    print('Offline embeddings, embedded Chroma retrieval and scoped vector removal passed.')
