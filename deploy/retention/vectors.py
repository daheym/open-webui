"""Run by stdin in a fresh, network-isolated application container."""

import asyncio
import os
import secrets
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
    from open_webui.config import CHROMA_DATA_PATH, EMBEDDING_MODEL, EMBEDDING_MODEL_TRUST_REMOTE_CODE
    from open_webui.main import app
    from open_webui.retrieval.vector.factory import get_vector_db_client
    from open_webui.utils import retention_resources as resources
    from sentence_transformers import SentenceTransformer

    assert not EMBEDDING_MODEL_TRUST_REMOTE_CODE
    assert Path(CHROMA_DATA_PATH).resolve().is_relative_to(Path(test))
    assert not any('/api/v2/tenants' in getattr(route, 'path', '') for route in app.routes)
    client = get_vector_db_client()
    assert client.client.get_settings().is_persistent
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
    print('Offline embeddings, embedded Chroma retrieval and scoped vector removal passed.')
