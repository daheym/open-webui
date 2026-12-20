"""Pass one disposable Chroma store between the official and local images."""

import json
import os
import secrets
import sqlite3
import sys
from pathlib import Path

root = Path('/app/backend/data')
if not __debug__ or os.getenv('RETENTION_TEST') != 'synthetic':
    raise SystemExit('Requires a synthetic test container')
phase = sys.argv[1]
path = root / 'vector_db'
if phase == 'seed':
    assert not any(root.iterdir())
    (root / 'fixture').write_text(os.environ['FIXTURE_ID'])
else:
    assert (root / 'fixture').read_text() == os.environ['FIXTURE_ID']
    assert (path / 'chroma.sqlite3').is_file()
    assert list(path.glob('*/header.bin')), 'Missing persisted HNSW index'

os.environ.update(DATA_DIR=str(root), WEBUI_SECRET_KEY=secrets.token_hex(32), ANONYMIZED_TELEMETRY='false')
name = 'original-store'
count = 1050  # Cross the default HNSW persistence threshold.
scope = {'tenant': 'synthetic-team', 'database': 'synthetic-database'}


def collection_settings():
    with sqlite3.connect(path / 'chroma.sqlite3') as database:
        return database.execute('SELECT id, config_json_str, schema_str FROM collections ORDER BY id').fetchall()


if phase == 'upgrade':
    os.environ.update(CHROMA_TENANT=scope['tenant'], CHROMA_DATABASE=scope['database'])
    from open_webui.retrieval.vector.factory import get_vector_db_client

    before = collection_settings()
    configs = [
        json.loads(schema)['keys']['#embedding']['float_list']['vector_index']['config'] for _, _, schema in before
    ]
    assert any(config.get('embedding_function', {}).get('name') == 'default' for config in configs)
    client = get_vector_db_client()
    assert set(client.list_collections()) == {name, 'configured-store'}
    assert len(client.get(name).ids[0]) == count
    assert client.query(name, {'position': 1}).documents == [['record 1']]
    assert client.search(name, [[1, 0]], limit=1).ids == [['0']]
    entry = {'id': '1', 'text': 'revised', 'metadata': {'position': 1}, 'vector': [0, 1]}
    client.upsert(name, [entry])
    client.upsert('configured-store', [entry])
    assert client.search('configured-store', [[0, 1]], limit=1).documents == [['revised']]
    assert collection_settings() == before
    client.insert('new-store', [entry])
elif phase in ('seed', 'reopen'):
    import chromadb

    settings = chromadb.Settings(is_persistent=True, persist_directory=str(path), anonymized_telemetry=False)
    if phase == 'seed':
        admin = chromadb.AdminClient(settings=settings)
        admin.create_tenant(scope['tenant'])
        admin.create_database(scope['database'], tenant=scope['tenant'])
    default = chromadb.PersistentClient(path=str(path), settings=settings)
    upstream = chromadb.PersistentClient(path=str(path), settings=settings, **scope)
    if phase == 'seed':
        # Store a benign model selection using the official client. Supply
        # vectors directly so all three phases run entirely offline.
        for owner, key in [(default, name), (upstream, 'configured-store')]:
            saved = owner.create_collection(key, metadata={'hnsw:space': 'cosine'})
            saved.add(ids=['1'], documents=['original'], metadatas=[{'position': 1}], embeddings=[[1.0, 0.0]])
        collection = upstream.create_collection(name, metadata={'hnsw:space': 'cosine'}, embedding_function=None)
        collection.add(
            ids=[str(i) for i in range(count)],
            documents=[f'record {i}' for i in range(count)],
            metadatas=[{'position': i} for i in range(count)],
            embeddings=[[1.0, 0.0]] + [[i / count, 1.0] for i in range(1, count)],
        )
    else:
        assert default.get_collection(name).get(ids=['1'])['documents'] == ['original']
        for key in (name, 'configured-store', 'new-store'):
            collection = upstream.get_collection(name=key, embedding_function=None)
            assert collection.count() == (count if key == name else 1)
            assert collection.get(ids=['1'])['documents'] == ['revised']
        original = upstream.get_collection(name, embedding_function=None)
        assert original.query(query_embeddings=[[1.0, 0.0]], n_results=1)['ids'] == [['0']]
else:
    raise ValueError('Unknown compatibility test phase')
