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
_lock = threading.Lock()


def item_text(item):
    text = item.get("text") or ""
    if item.get("translated_text") and item["translated_text"] != text:
        text = f"{text} | {item['translated_text']}"
    return text[:EMBED_CHARS]


def text_hash(text):
    return hashlib.sha1(f"{EMBED_MODEL}\n{text}".encode("utf-8")).hexdigest()


def _cache():
    os.makedirs(APP_DIR, exist_ok=True)
    db = sqlite3.connect(CACHE_PATH, timeout=30)
    db.execute("CREATE TABLE IF NOT EXISTS emb (hash TEXT PRIMARY KEY, dim INTEGER, vec BLOB)")
    return db


def available(endpoint):
    try:
        names = [model["name"] for model in requests.get(f"{endpoint}/api/tags", timeout=5).json().get("models", [])]
        return any(name.split(":")[0] == EMBED_MODEL for name in names)
    except (requests.RequestException, ValueError):
        return False


def embed_texts(texts, endpoint, progress=None):
    hashes = [text_hash(text) for text in texts]
    found = {}
    with _lock, _cache() as db:
        for start in range(0, len(hashes), 500):
            chunk = hashes[start:start + 500]
            for text_digest, dim, blob in db.execute(
                    f"SELECT hash, dim, vec FROM emb WHERE hash IN ({','.join('?' * len(chunk))})", chunk):
                found[text_digest] = numpy.frombuffer(blob, dtype=numpy.float32)
    missing = [(text_digest, text) for text_digest, text in zip(hashes, texts) if text_digest not in found]
    for start in range(0, len(missing), EMBED_BATCH):
        batch = missing[start:start + EMBED_BATCH]
        response = requests.post(f"{endpoint}/api/embed", json={
            "model": EMBED_MODEL, "input": [text or " " for _, text in batch], "options": {"num_gpu": 0}}, timeout=900)
        response.raise_for_status()
        vectors = numpy.array(response.json()["embeddings"], dtype=numpy.float32)
        vectors /= numpy.maximum(numpy.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)
        with _lock, _cache() as db:
            db.executemany("INSERT OR REPLACE INTO emb VALUES (?, ?, ?)",
                           [(text_digest, len(vector), vector.tobytes()) for (text_digest, _), vector in zip(batch, vectors)])
        for (text_digest, _), vector in zip(batch, vectors):
            found[text_digest] = vector
        if progress:
            progress(min(start + EMBED_BATCH, len(missing)), len(missing))
    return numpy.vstack([found[text_digest] for text_digest in hashes]) if hashes else numpy.zeros((0, 1024), dtype=numpy.float32)


def hyde_examples(llm, question):
    try:
        answer = llm.ask(
            "Pomagasz przeszukiwać wiadomości z telefonu. Odpowiadasz wyłącznie JSON.",
            f"Pytanie śledczego: {question}\nNapisz 6 krótkich, realistycznych przykładowych wiadomości SMS/WhatsApp "
            "po polsku (potocznie, także wulgarnie, jeśli pasuje do pytania), które byłyby odpowiedzią na to pytanie, "
            "gdyby znalazły się w telefonie.",
            {"type": "object", "required": ["examples"],
             "properties": {"examples": {"type": "array", "items": {"type": "string", "maxLength": 200}}}})
        return [example for example in answer.get("examples", []) if isinstance(example, str) and example.strip()][:8]
    except RuntimeError:
        return []


def rank(question, examples, items, endpoint, progress=None):
    vectors = embed_texts([item_text(item) for item in items], endpoint, progress)
    queries = embed_texts([question] + examples, endpoint)
    scores = (vectors @ queries.T).max(axis=1) if len(items) else numpy.zeros(0)
    return list(numpy.argsort(-scores)), scores
