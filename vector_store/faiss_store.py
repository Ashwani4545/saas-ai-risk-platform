"""FAISS vector store with persistent, thread-safe per-tenant embeddings."""
import os
import threading
from typing import List, Optional, Dict, Any

import faiss
import numpy as np

from core.tenancy import validate_tenant_id

INDEX_ROOT = "data/faiss_index"


class VectorStore:
    """Vector store for one tenant's customer risk embeddings."""

    def __init__(self, tenant_id: str, dimension: int = 8):
        self.tenant_id = validate_tenant_id(tenant_id)
        if isinstance(dimension, bool) or not isinstance(dimension, int) or dimension <= 0:
            raise ValueError("dimension must be a positive integer")
        self.dimension = dimension
        self.index = faiss.IndexFlatL2(dimension)
        self.id_map: Dict[int, int] = {}
        self.reverse_map: Dict[int, int] = {}
        self._lock = threading.RLock()
        self._load_if_exists()

    def _path(self):
        return os.path.join(INDEX_ROOT, self.tenant_id, "store.npz")

    def _load_if_exists(self):
        store_file = self._path()
        if not os.path.exists(store_file):
            return

        try:
            with np.load(store_file, allow_pickle=False) as data:
                loaded_index = faiss.deserialize_index(
                    np.asarray(data["index"], dtype=np.uint8)
                )
                customer_ids = np.asarray(data["customer_ids"], dtype=np.int64)
                positions = np.asarray(data["positions"], dtype=np.int64)
        except Exception as exc:
            raise ValueError("Persisted vector store is invalid or unreadable") from exc

        if loaded_index.d != self.dimension:
            raise ValueError("Persisted FAISS index dimension does not match configured dimension")
        if customer_ids.ndim != 1 or positions.ndim != 1 or customer_ids.shape != positions.shape:
            raise ValueError("Persisted FAISS ID maps are invalid")
        if loaded_index.ntotal != len(customer_ids):
            raise ValueError("Persisted FAISS index and ID maps are inconsistent")
        if len(set(customer_ids.tolist())) != len(customer_ids):
            raise ValueError("Persisted FAISS customer IDs are not unique")
        if sorted(positions.tolist()) != list(range(loaded_index.ntotal)):
            raise ValueError("Persisted FAISS positions are inconsistent")

        self.index = loaded_index
        self.id_map = {
            int(customer_id): int(position)
            for customer_id, position in zip(customer_ids, positions)
        }
        self.reverse_map = {
            int(position): int(customer_id)
            for customer_id, position in zip(customer_ids, positions)
        }

    def save(self):
        """Atomically persist the FAISS index and ID map as one non-pickle file."""
        with self._lock:
            store_file = self._path()
            os.makedirs(os.path.dirname(store_file), exist_ok=True)
            temporary = store_file + ".tmp"
            ordered = sorted(self.reverse_map.items())
            customer_ids = np.asarray([customer_id for _, customer_id in ordered], dtype=np.int64)
            positions = np.asarray([position for position, _ in ordered], dtype=np.int64)
            try:
                with open(temporary, "wb") as output:
                    np.savez_compressed(
                        output,
                        index=faiss.serialize_index(self.index),
                        customer_ids=customer_ids,
                        positions=positions,
                    )
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, store_file)
            finally:
                if os.path.exists(temporary):
                    os.remove(temporary)

    def add_customer_embedding(self, customer_id: int, embedding: np.ndarray) -> int:
        """Insert or replace a customer's vector and persist it immediately."""
        if isinstance(customer_id, bool) or not isinstance(customer_id, (int, np.integer)):
            raise ValueError("customer_id must be an integer")
        vector = np.asarray(embedding, dtype=np.float32)
        if vector.shape != (self.dimension,):
            raise ValueError(f"embedding must contain exactly {self.dimension} values")
        if not np.isfinite(vector).all():
            raise ValueError("embedding must contain only finite values")

        with self._lock:
            previous_index = self.id_map.get(int(customer_id))
            if previous_index is not None:
                self.index.remove_ids(np.asarray([previous_index], dtype=np.int64))
                remaining = sorted(
                    (index, existing_id)
                    for index, existing_id in self.reverse_map.items()
                    if index != previous_index
                )
                self.reverse_map = {
                    new_index: existing_id
                    for new_index, (_, existing_id) in enumerate(remaining)
                }
                self.id_map = {
                    existing_id: new_index
                    for new_index, existing_id in self.reverse_map.items()
                }

            index = self.index.ntotal
            self.index.add(vector.reshape(1, -1))
            self.id_map[int(customer_id)] = index
            self.reverse_map[index] = int(customer_id)
            self.save()
            return index

    def search_similar_customers(
        self, query_embedding: np.ndarray, k: int = 5, exclude_customer_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        if isinstance(k, bool) or not isinstance(k, int) or k < 1:
            raise ValueError("k must be a positive integer")
        query = np.asarray(query_embedding, dtype=np.float32)
        if query.shape != (self.dimension,):
            raise ValueError(f"query_embedding must contain exactly {self.dimension} values")
        if not np.isfinite(query).all():
            raise ValueError("query_embedding must contain only finite values")

        with self._lock:
            if self.index.ntotal == 0:
                return []
            search_k = k + 1 if exclude_customer_id is not None else k
            distances, indices = self.index.search(query.reshape(1, -1), min(search_k, self.index.ntotal))

            results = []
            for distance, index in zip(distances[0], indices[0]):
                if index == -1:
                    break
                customer_id = self.reverse_map.get(int(index))
                if customer_id is None or customer_id == exclude_customer_id:
                    continue
                results.append({
                    "customer_id": customer_id,
                    "distance": float(distance),
                    "similarity_score": 1.0 / (1.0 + float(distance)),
                })
                if len(results) >= k:
                    break
            return results

    def get_customer_embedding(self, customer_id: int) -> Optional[np.ndarray]:
        with self._lock:
            index = self.id_map.get(customer_id)
            if index is None:
                return None
            return self.index.reconstruct(index)

    @property
    def total_embeddings(self) -> int:
        with self._lock:
            return self.index.ntotal


_stores: Dict[str, VectorStore] = {}
_lock = threading.Lock()


def get_vector_store(tenant_id: str) -> VectorStore:
    """Get (or create) the vector store for one validated tenant."""
    tenant_id = validate_tenant_id(tenant_id)
    with _lock:
        if tenant_id not in _stores:
            _stores[tenant_id] = VectorStore(tenant_id=tenant_id)
        return _stores[tenant_id]
