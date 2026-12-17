import hashlib
import json
import math
import os
import threading
from collections import Counter

from sklearn.cluster import KMeans

from agents import OllamaJSON
from config import BIELIK_MODEL
from enums import TopicStatus
from gui import analysis, embeddings, tabs
from gui.store import APP_DIR, app_database
from gui.timeframe import phone_frame
from timeutil import now

CACHE_PATH = os.path.join(APP_DIR, "topics.db")
MIN_TEXTS = 6
MIN_TOPICS, MAX_TOPICS = 2, 10
REPRESENTATIVES = 8
_status = {}
_lock = threading.Lock()


def _cache():
    return app_database(CACHE_PATH, "CREATE TABLE IF NOT EXISTS topics (db_path TEXT, signature TEXT, data TEXT, created TEXT, "
                                    "PRIMARY KEY (db_path, signature))")


def signature(items):
    joined = "\n".join(sorted(f"{item.get('artifact')}|{embeddings.text_hash(embeddings.item_text(item))}" for item in items))
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()


def phone_items(phone):
    return [item for item in tabs.text_items(phone) if len((item.get("text") or "").split()) >= 2]


def cached(phone):
    items = phone_items(phone)
    with _cache() as database:
        row = database.execute("SELECT data FROM topics WHERE db_path = ? AND signature = ?",
                               (phone["db_path"], signature(items))).fetchone()
    return with_local_times(phone["db_path"], json.loads(row[0])) if row else None


def with_local_times(db_path, data):
    frame = phone_frame(db_path)
    for topic in data["topics"]:
        topic.update(first=frame.text(topic["first_utc"]), last=frame.text(topic["last_utc"]))
        tabs.local_times(db_path, topic["texts"])
    return data


def status(phone):
    return _status.get(phone["db_path"])


def label_topic(llm, texts):
    sample = "\n".join(f"- {analysis.clip(text, 220)}" for text in texts)
    try:
        answer = llm.ask(
            "Jesteś analitykiem kryminalistycznym. Odpowiadasz wyłącznie JSON.",
            "Poniżej typowe wiadomości z jednej grupy tematycznej z telefonu. Nazwij temat 2–5 słowami (po polsku, "
            "konkretnie, np. 'umawianie spotkań', 'konflikt o partnera', 'doładowania i usługi operatora') "
            f"i opisz go jednym zdaniem.\n\n{sample}",
            {"type": "object", "required": ["label", "description"], "properties": {
                "label": {"type": "string", "maxLength": 60}, "description": {"type": "string", "maxLength": 240}}})
        return answer.get("label") or "temat", answer.get("description") or ""
    except RuntimeError:
        return "temat (bez nazwy)", ""


def compute(phone, endpoint):
    db_path = phone["db_path"]
    try:
        items = phone_items(phone)
        if len(items) < MIN_TEXTS:
            data = {"topics": [], "texts": len(items), "note": "za mało tekstów do wyznaczenia tematów"}
        else:
            _status[db_path] = {"status": TopicStatus.COUNTING, "stage": "embeddingi wiadomości"}

            def show_progress(done, total):
                _status.update({db_path: {"status": TopicStatus.COUNTING, "stage": f"embeddingi {done}/{total}"}})

            vectors = embeddings.embedding_cache.embed([embeddings.item_text(item) for item in items], endpoint, progress=show_progress)
            topic_count = max(MIN_TOPICS, min(MAX_TOPICS, round(math.sqrt(len(items) / 2))))
            model = KMeans(n_clusters=topic_count, random_state=0).set_params(n_init=10)
            labels = model.fit_predict(vectors)
            llm = OllamaJSON(BIELIK_MODEL, endpoint, num_ctx=8192, num_gpu=None)
            topics = []
            for number, center in enumerate(model.cluster_centers_):
                _status[db_path] = {"status": TopicStatus.COUNTING, "stage": f"Bielik nazywa tematy {number + 1}/{topic_count}"}
                members = [index for index, cluster_label in enumerate(labels) if cluster_label == number]
                members.sort(key=lambda index: -float(vectors[index] @ center))
                label, description = label_topic(llm, [embeddings.item_text(items[index]) for index in members[:REPRESENTATIVES]])
                times = sorted(items[index]["time_utc"] for index in members if items[index].get("time_utc"))
                topics.append({
                    "label": label, "description": description, "count": len(members),
                    "first_utc": times[0] if times else None, "last_utc": times[-1] if times else None,
                    "contacts": [contact for contact, _ in Counter(items[index].get("who") for index in members if items[index].get("who")).most_common(4)],
                    "texts": [{"time_utc": items[index].get("time_utc"), "who": items[index].get("who"),
                               "direction": items[index].get("direction"), "kind": items[index]["kind"],
                               "text": analysis.clip(embeddings.item_text(items[index]), 400)} for index in members],
                })
            topics.sort(key=lambda topic: -topic["count"])
            data = {"topics": topics, "texts": len(items), "k": topic_count}
        with _cache() as database:
            database.execute("INSERT OR REPLACE INTO topics VALUES (?, ?, ?, ?)",
                             (db_path, signature(items), json.dumps(data, ensure_ascii=False), now()))
        _status.pop(db_path, None)
    except Exception as error:
        _status[db_path] = {"status": TopicStatus.ERROR, "stage": str(error)}


def start(phone, endpoint, force=False):
    with _lock:
        if not force:
            data = cached(phone)
            if data is not None:
                return {"status": TopicStatus.READY, **data}
        current = _status.get(phone["db_path"])
        if not current or current["status"] == TopicStatus.ERROR:
            _status[phone["db_path"]] = {"status": TopicStatus.COUNTING, "stage": "start"}
            threading.Thread(target=compute, args=(phone, endpoint), daemon=True).start()
        return dict(_status[phone["db_path"]])
