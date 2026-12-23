"""
Octopus AI — Vector Memory 🧠
Wraps Qdrant and Sentence-Transformers for semantic search and long-term memory.
"""
import os
import time
import uuid
import logging
import threading
from typing import List, Dict, Any

try:
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, VectorParams, PointStruct
    HAS_VECTOR_DB = True
except ImportError:
    HAS_VECTOR_DB = False
    
try:
    from sentence_transformers import SentenceTransformer
    HAS_TRANSFORMERS = True
except ImportError:
    HAS_TRANSFORMERS = False

logger = logging.getLogger("octopus.vector_memory")

class VectorMemory:
    """Manages long-term vector embeddings using local Qdrant.

    Qdrant's local (embedded) mode permits only one client per storage folder,
    so clients and the (heavy) embedding model are cached per-path and reused
    across every VectorMemory instance in the process. Any initialization
    failure degrades gracefully to a disabled-but-functional no-op.
    """

    # path -> (client, embedding_model, vector_size)
    _shared: dict = {}
    # The HF fast tokenizer isn't safe for concurrent use ("Already borrowed"),
    # so every encode() call across threads is serialized through this lock.
    _embed_lock = threading.Lock()

    def __init__(self, persist_directory: str = "data/vector_db"):
        self.persist_directory = persist_directory
        self.client = None
        self.embedding_model = None
        self.vector_size = 0
        self.enabled = False

        if not (HAS_VECTOR_DB and HAS_TRANSFORMERS):
            logger.warning("Vector memory disabled: qdrant-client or sentence-transformers missing.")
            return

        try:
            cached = VectorMemory._shared.get(persist_directory)
            if cached is None:
                os.makedirs(persist_directory, exist_ok=True)
                client = QdrantClient(path=persist_directory)
                model = SentenceTransformer("all-MiniLM-L6-v2")
                cached = (client, model, model.get_sentence_embedding_dimension())
                VectorMemory._shared[persist_directory] = cached

            self.client, self.embedding_model, self.vector_size = cached
            self.enabled = True

            self._ensure_collection("conversations")
            self._ensure_collection("preferences")
        except Exception as e:
            # e.g. storage already locked by another process, model download
            # failure, etc. RAG is best-effort — never let it take down the app.
            logger.warning(f"Vector memory disabled (init failed): {e}")
            self.enabled = False

    def _ensure_collection(self, name: str):
        if not self.client.collection_exists(collection_name=name):
            self.client.create_collection(
                collection_name=name,
                vectors_config=VectorParams(size=self.vector_size, distance=Distance.COSINE),
            )

    def _embed(self, text: str) -> List[float]:
        with VectorMemory._embed_lock:
            return self.embedding_model.encode(text).tolist()
        
    def add_conversation_message(self, conv_id: str, message_id: str, role: str, content: str):
        """Store a conversation message in vector memory."""
        if not self.enabled or not content.strip():
            return
            
        try:
            vector = self._embed(content)
            # Use deterministic UUID based on conv_id and msg_id
            import hashlib
            point_id = str(uuid.UUID(hashlib.md5(f"{conv_id}_{message_id}".encode()).hexdigest()))
            
            self.client.upsert(
                collection_name="conversations",
                points=[
                    PointStruct(
                        id=point_id,
                        vector=vector,
                        payload={
                            "content": content,
                            "conv_id": conv_id,
                            "role": role,
                            "timestamp": time.time()
                        }
                    )
                ]
            )
        except Exception as e:
            logger.error(f"Failed to vectorize message: {e}")

    def search_conversations(self, query: str, limit: int = 5,
                             exclude_conv_id: str | None = None) -> List[Dict[str, Any]]:
        """Search past conversations for semantic matches.

        ``exclude_conv_id`` drops hits from that conversation (normally the
        active one, whose messages are already in the context window)."""
        if not self.enabled:
            return []

        try:
            vector = self._embed(query)
            query_filter = None
            if exclude_conv_id:
                from qdrant_client.models import FieldCondition, Filter, MatchValue
                query_filter = Filter(must_not=[
                    FieldCondition(key="conv_id", match=MatchValue(value=exclude_conv_id))
                ])
            results = self.client.query_points(
                collection_name="conversations",
                query=vector,
                query_filter=query_filter,
                limit=limit
            ).points
            
            output = []
            for hit in results:
                output.append({
                    "content": hit.payload.get("content", ""),
                    "metadata": hit.payload,
                    "score": hit.score
                })
            return output
        except Exception as e:
            logger.error(f"Vector search failed: {e}")
            return []
            
    def delete_conversation(self, conv_id: str):
        """Remove every vector belonging to a conversation."""
        if not self.enabled:
            return
        from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue
        self.client.delete(
            collection_name="conversations",
            points_selector=FilterSelector(filter=Filter(must=[
                FieldCondition(key="conv_id", match=MatchValue(value=conv_id))
            ])),
        )

    # ─── Memory inspector ──────────────────────────────────────────────
    def list_memories(self, limit: int = 50, offset=None) -> dict:
        """One page of stored conversation memories (no vectors)."""
        if not self.enabled:
            return {"enabled": False, "total": 0, "items": [], "next_offset": None}
        limit = max(1, min(int(limit), 200))
        points, next_offset = self.client.scroll(
            collection_name="conversations", limit=limit, offset=offset,
            with_payload=True, with_vectors=False,
        )
        total = self.client.count(collection_name="conversations", exact=True).count
        items = []
        for p in points:
            payload = p.payload or {}
            content = str(payload.get("content", ""))
            items.append({
                "id": str(p.id),
                "conv_id": payload.get("conv_id"),
                "role": payload.get("role"),
                "timestamp": payload.get("timestamp"),
                "content": content[:500] + ("…" if len(content) > 500 else ""),
            })
        return {"enabled": True, "total": total, "items": items,
                "next_offset": str(next_offset) if next_offset is not None else None}

    def delete_memory(self, point_id: str) -> None:
        if not self.enabled:
            return
        from qdrant_client.models import PointIdsList
        self.client.delete(collection_name="conversations",
                           points_selector=PointIdsList(points=[point_id]))

    def store_preference(self, key: str, value: str):
        """Store a long-term user preference."""
        if not self.enabled:
            return
            
        try:
            vector = self._embed(value)
            # Hash key for UUID
            import hashlib
            point_id = str(uuid.UUID(hashlib.md5(key.encode()).hexdigest()))
            
            self.client.upsert(
                collection_name="preferences",
                points=[
                    PointStruct(
                        id=point_id,
                        vector=vector,
                        payload={
                            "key": key,
                            "value": value,
                            "timestamp": time.time()
                        }
                    )
                ]
            )
        except Exception as e:
            logger.error(f"Failed to store preference: {e}")
            
    def get_relevant_preferences(self, query: str, limit: int = 3) -> List[str]:
        if not self.enabled:
            return []
            
        try:
            vector = self._embed(query)
            results = self.client.query_points(
                collection_name="preferences",
                query=vector,
                limit=limit
            ).points
            return [hit.payload.get("value", "") for hit in results if hit.payload]
        except Exception as e:
            logger.error(f"Preference search failed: {e}")
            return []
