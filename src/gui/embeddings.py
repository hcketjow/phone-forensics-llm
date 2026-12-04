import hashlib
import os
import sqlite3
import threading

import numpy
import requests

from gui.store import APP_DIR

EMBED_MODEL = "bge-m3"
EMBED_BATCH = 32
EMBED_CHARS = 1000
CACHE_PATH = os.path.join(APP_DIR, "embeddings.db")


def item_text(item):
    text = item.get("text") or ""
    if item.get("translated_text") and item["translated_text"] != text:
        text = f"{text} | {item['translated_text']}"
    return text[:EMBED_CHARS]


def text_hash(text):
    return hashlib.sha1(f"{EMBED_MODEL}\n{text}".encode("utf-8")).hexdigest()


def available(endpoint):
    try:
        names = [model["name"] for model in requests.get(f"{endpoint}/api/tags", timeout=5).json().get("models", [])]
        return any(name.split(":")[0] == EMBED_MODEL for name in names)
    except (requests.RequestException, ValueError):
        return False


class EmbeddingCache:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def connect(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        database = sqlite3.connect(self.path, timeout=30)
        database.execute("CREATE TABLE IF NOT EXISTS emb (hash TEXT PRIMARY KEY, dim INTEGER, vec BLOB)")
        return database

    def cached_vectors(self, hashes):
        found = {}
        with self.lock, self.connect() as database:
            for start in range(0, len(hashes), 500):
                chunk = hashes[start:start + 500]
                for text_digest, blob in database.execute(
                        f"SELECT hash, vec FROM emb WHERE hash IN ({','.join('?' * len(chunk))})", chunk):
                    found[text_digest] = numpy.frombuffer(blob, dtype=numpy.float32)
        return found

    def embed(self, texts, endpoint, progress=None):
        hashes = [text_hash(text) for text in texts]
        found = self.cached_vectors(hashes)
        missing = [(text_digest, text) for text_digest, text in zip(hashes, texts) if text_digest not in found]
        for start in range(0, len(missing), EMBED_BATCH):
            batch = missing[start:start + EMBED_BATCH]
            response = requests.post(f"{endpoint}/api/embed", json={
                "model": EMBED_MODEL, "input": [text or " " for _, text in batch], "options": {"num_gpu": 0}}, timeout=900)
            response.raise_for_status()
            vectors = numpy.array(response.json()["embeddings"], dtype=numpy.float32)
            vectors /= numpy.maximum(numpy.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)
            with self.lock, self.connect() as database:
                database.executemany("INSERT OR REPLACE INTO emb VALUES (?, ?, ?)",
                                     [(text_digest, len(vector), vector.tobytes()) for (text_digest, _), vector in zip(batch, vectors)])
            for (text_digest, _), vector in zip(batch, vectors):
                found[text_digest] = vector
            if progress:
                progress(min(start + EMBED_BATCH, len(missing)), len(missing))
        if not hashes:
            return numpy.zeros((0, 1024), dtype=numpy.float32)
        return numpy.vstack([found[text_digest] for text_digest in hashes])


embedding_cache = EmbeddingCache(CACHE_PATH)
