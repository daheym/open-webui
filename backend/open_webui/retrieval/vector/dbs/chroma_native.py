"""Embedded Chroma for the local CPU image. WebUI supplies all embeddings."""

import json
import resource
from pathlib import Path

import chromadb_rust_bindings as chroma
from open_webui.config import CHROMA_DATA_PATH, CHROMA_DATABASE, CHROMA_TENANT
from open_webui.retrieval.vector.main import GetResult, SearchResult, VectorDBBase, VectorItem
from open_webui.retrieval.vector.utils import process_metadata

GET_PAGE_SIZE = 10000


class NativeChromaClient(VectorDBBase):
    def __init__(self):
        path = Path(CHROMA_DATA_PATH)
        path.mkdir(parents=True, exist_ok=True)
        self._scope = {'tenant': CHROMA_TENANT, 'database': CHROMA_DATABASE}
        # Match PersistentClient's existing migration checksums and file layout.
        config = chroma.SqliteDBConfig(
            url=str(path / 'chroma.sqlite3'),
            hash_type=chroma.MigrationHash.MD5,
            migration_mode=chroma.MigrationMode.Apply,
        )
        self._db = chroma.Bindings(
            allow_reset=True,
            sqlite_db_config=config,
            persist_path=str(path),
            hnsw_cache_size=max(1, resource.getrlimit(resource.RLIMIT_NOFILE)[0] // 5),
        )
        self._db.get_tenant(CHROMA_TENANT)
        self._db.get_database(CHROMA_DATABASE, CHROMA_TENANT)

    def _id(self, name):
        return str(self._db.get_collection(name, **self._scope).id)

    def has_collection(self, collection_name: str) -> bool:
        try:
            self._id(collection_name)
            return True
        except chroma.NotFoundError:
            return False

    def list_collections(self) -> list[str]:
        return [collection.name for collection in self._db.list_collections(**self._scope)]

    def delete_collection(self, collection_name: str):
        self._db.delete_collection(collection_name, **self._scope)

    def _write(self, name, items, write):
        if not items:
            return
        items = [item.model_dump() if isinstance(item, VectorItem) else item for item in items]
        ids = [item['id'] for item in items]
        if len(set(ids)) != len(ids):
            raise ValueError('Duplicate vector IDs')
        metadata = [process_metadata(item['metadata']) for item in items]
        if any('chroma:document' in entry for entry in metadata):
            raise ValueError('Reserved Chroma document metadata')
        collection = self._db.create_collection(
            name, metadata={'hnsw:space': 'cosine'}, get_or_create=True, **self._scope
        )
        size = self._db.get_max_batch_size()
        for start in range(0, len(items), size):
            batch = items[start : start + size]
            write(
                collection_id=str(collection.id),
                ids=ids[start : start + size],
                embeddings=[item['vector'] for item in batch],
                documents=[item['text'] for item in batch],
                metadatas=metadata[start : start + size],
                **self._scope,
            )

    def insert(self, collection_name: str, items: list[VectorItem]):
        self._write(collection_name, items, self._db.add)

    def upsert(self, collection_name: str, items: list[VectorItem]):
        self._write(collection_name, items, self._db.upsert)

    def search(self, collection_name: str, vectors, filter=None, limit: int = 10) -> SearchResult | None:
        try:
            result = self._db.query(
                collection_id=self._id(collection_name),
                ids=None,
                query_embeddings=vectors,
                n_results=limit,
                where=json.dumps(filter) if filter else None,
                include=['documents', 'metadatas', 'distances'],
                **self._scope,
            )
        except chroma.NotFoundError:
            return None
        return SearchResult(
            ids=result.ids,
            documents=result.documents,
            metadatas=result.metadatas,
            distances=[[1 - distance / 2 for distance in row] for row in result.distances],
        )

    def query(self, collection_name: str, filter: dict, limit: int | None = None) -> GetResult | None:
        try:
            result = self._db.get(
                collection_id=self._id(collection_name),
                where=json.dumps(filter) if filter else None,
                limit=limit,
                **self._scope,
            )
        except chroma.NotFoundError:
            return None
        return GetResult(ids=[result.ids], documents=[result.documents], metadatas=[result.metadatas])

    def get(self, collection_name: str) -> GetResult:
        # Retention requires a complete read. Never report a failed page as empty.
        key = self._id(collection_name)
        ids, documents, metadatas = [], [], []
        count = self._db.count(key, **self._scope)
        for offset in range(0, count, GET_PAGE_SIZE):
            page = self._db.get(key, limit=GET_PAGE_SIZE, offset=offset, **self._scope)
            ids.extend(page.ids)
            documents.extend(page.documents)
            metadatas.extend(page.metadatas)
        if not len(set(ids)) == len(ids) == len(documents) == len(metadatas) == count:
            raise RuntimeError('Incomplete Chroma collection read')
        return GetResult(ids=[ids], documents=[documents], metadatas=[metadatas])

    def delete(self, collection_name: str, ids=None, filter=None):
        if not ids and not filter:
            return
        try:
            self._db.delete(
                collection_id=self._id(collection_name),
                ids=ids or None,
                where=json.dumps(filter) if filter else None,
                **self._scope,
            )
        except chroma.NotFoundError:
            return

    def reset(self):
        return self._db.reset()
