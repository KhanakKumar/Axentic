"""ChromaDB access (persistent local vector store, cosine similarity)."""
import chromadb
from chromadb.config import Settings

import config


def get_client():
    config.DB_PATH.mkdir(parents=True, exist_ok=True)
    return chromadb.PersistentClient(
        path=str(config.DB_PATH),
        settings=Settings(anonymized_telemetry=False),
    )


def get_collection(client=None):
    client = client or get_client()
    return client.get_or_create_collection(
        name=config.COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
        embedding_function=None,          # we always supply Gemini embeddings ourselves
    )


def reset_collection():
    client = get_client()
    try:
        client.delete_collection(config.COLLECTION_NAME)
    except Exception:
        pass
    return get_collection(client)
