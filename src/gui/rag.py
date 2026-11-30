import os
import re
import sqlite3
import threading

import numpy

from agent_fields import normalized
from gui import analysis, embeddings, people, places, talks, threats
from ollama_env import estimate_tokens

CHUNK_MESSAGES, CHUNK_OVERLAP, CHUNK_GAP_S = 8, 2, 6 * 3600
TOP_EACH, FUSION, PERSON_BONUS = 40, 60, 0.012
EVIDENCE_TOKENS, MIN_IMAGE_PX, MAX_SENTENCES = 3600, 200, 6
MIN_SIMILARITY, MIN_QUOTE, MIN_SUPPORT = 0.42, 6, 0.45
USER_IMAGES = re.compile(r"(?i)camera|dcim|whatsapp|gallery|screenshot|download|messag|telegram|signal|instagram|facebook")
INDEXES, LOCK = {}, threading.Lock()
SCHEMA = {"type": "object", "required": ["jest_odpowiedz", "zdania"], "properties": {
    "jest_odpowiedz": {"type": "boolean"},
    "zdania": {"type": "array", "maxItems": MAX_SENTENCES, "items": {
        "type": "object", "required": ["tekst", "zrodlo", "cytat"], "properties": {
            "tekst": {"type": "string", "maxLength": 220}, "zrodlo": {"type": "integer"}, "cytat": {"type": "string", "maxLength": 140}}}}}}


def entry(text, time_utc=None, keys=(), translated=None):
    return {"text": text, "time_utc": time_utc, "keys": set(keys), "translated": translated}


def trusted(original, translated):
    if not translated or translated == original:
        return False
    return len(translated) <= 1.8 * len(original) + 25 and not re.search(r"[ąćęłńóśźż]", original.lower())


def message_entry(record, tools):
    translated = record["translated_text"] if trusted(record["body"], record["translated_text"]) else None
    return entry(talks.line(record, tools)[2:], record["time_utc"], (record["sender"][0], record["receiver"][0]), translated)


def conversations(tools):
    talk = {}
    for record in talks.load(tools, "messages"):
        if record["body"]:
            talk.setdefault(tuple(sorted((record["sender"][0], record["receiver"][0]))), []).append(record)
    for records in talk.values():
        part, previous = [], None
        for record in records:
            moment = tools.timeframe.local(record["time_utc"])
            gap = previous and moment and (moment - previous).total_seconds() > CHUNK_GAP_S
            if part and (gap or len(part) >= CHUNK_MESSAGES):
                yield "rozmowa", [message_entry(item, tools) for item in part]
                part = [] if gap else part[-CHUNK_OVERLAP:]
            part.append(record)
            previous = moment or previous
        if part:
            yield "rozmowa", [message_entry(item, tools) for item in part]


def other_documents(tools):
    frame = tools.timeframe
    for record in talks.load(tools, "calls"):
        yield "połączenie", [entry("Połączenie " + talks.line(record, tools, True)[2:], record["time_utc"], (record["sender"][0], record["receiver"][0]))]
    for item in analysis.text_items(tools.phones):
        if item["kind"] == "nagranie" or item["kind"] == "tekst na obrazie" and threats.readable(item["text"]):
            yield item["kind"], [entry(f"{frame.text(item['time_utc'])}: {item['kind']} {item['who']} [{item['phone']}], autor nieustalony: „{item['text']}”",
                                       item["time_utc"], (), item["translated_text"] if trusted(item["text"], item.get("translated_text")) else None)]
    for phone in tools.phones:
        owner, keys = tools.owner_name(phone["name"]), tuple(tools.owner_of(phone["name"])["numbers"])
        for image in analysis.images(phone["db_path"]):
            description = image["translated_text"] or image["description"]
            if description and USER_IMAGES.search(f"{image['app']} {image['path']}") and "sticker" not in (image["path"] or "").lower() and max(image["width"] or 0, image["height"] or 0) >= MIN_IMAGE_PX:
                yield "zdjęcie", [entry(f"{frame.text(image['time_utc'])}: zdjęcie {image['name']} w telefonie {phone['name']} ({image['app']}), opis automatyczny: "
                                        f"{description}" + (f"; obiekty: {image['labels']}" if image["labels"] else ""), image["time_utc"])]
        rows, _ = places.load(tools, phone)
        for row in places.distinct([row for row in rows if row["category"] in places.TITLES]):
            yield "miejsce", [entry(f"{places.SHORT[row['category']]}, telefon {phone['name']} ({owner}): {places.line(row, tools)[2:]}", row["time_utc"], keys)]
        with analysis.open_ro(phone["db_path"]) as db:
            for table, label, query in (
                    ("browser_history", "odwiedzona strona", "SELECT DISTINCT time_utc, COALESCE(title, '') || ' ' || COALESCE(url, '') AS text FROM browser_history"),
                    ("searches", "wyszukiwana fraza", "SELECT DISTINCT time_utc, term AS text FROM searches"),
                    ("calendar_events", "wydarzenie w kalendarzu", "SELECT start_utc AS time_utc, COALESCE(title, '') || ' ' || COALESCE(location, '') || ' ' "
                     "|| COALESCE(description, '') AS text FROM calendar_events")):
                if analysis.has_table(db, table):
                    for row in db.execute(query):
                        if (row["text"] or "").strip():
                            yield label, [entry(f"{frame.text(row['time_utc'])}: {label}, telefon {phone['name']} ({owner}): {analysis.clip(row['text'], 300)}",
                                                row["time_utc"], keys)]
            if analysis.has_table(db, "bluetooth_devices"):
                for row in db.execute("SELECT name FROM bluetooth_devices" if "name" in analysis.columns(db, "bluetooth_devices")
                                      else "SELECT mac_address AS name FROM bluetooth_devices"):
                    yield "urządzenie Bluetooth", [entry(f"Z telefonem {phone['name']} ({owner}) sparowano urządzenie Bluetooth: {row['name']}", None, keys)]


class Index:
    def __init__(self, tools, emit):
        self.documents = []
        for kind, entries in [*conversations(tools), *other_documents(tools)]:
            text = "\n".join(item["text"] + (f" [tłumaczenie: {item['translated']}]" if item["translated"] else "") for item in entries)
            self.documents.append({"kind": kind, "entries": entries, "text": text, "keys": set().union(*(item["keys"] for item in entries))})
        self.fts = sqlite3.connect(":memory:", check_same_thread=False)
        self.fts.execute("CREATE VIRTUAL TABLE documents USING fts5(text, tokenize = 'unicode61 remove_diacritics 2')")
        self.fts.executemany("INSERT INTO documents (rowid, text) VALUES (?, ?)",
                             [(number, analysis.strip_pl(document["text"])) for number, document in enumerate(self.documents, 1)])
        self.vectors = None
        if tools.endpoint and embeddings.available(tools.endpoint):
            texts, self.owners = [], []
            for number, document in enumerate(self.documents):
                parts = [item["text"].split(": ", 1)[-1] + (f" {item['translated']}" if item["translated"] else "") for item in document["entries"]]
                for text in [document["text"], *(parts if len(parts) > 1 else [])]:
                    texts.append(text[:embeddings.EMBED_CHARS * 2])
                    self.owners.append(number)
            self.vectors = embeddings.embed_texts(texts, tools.endpoint,
                                                  lambda done, total: emit(status=f"Buduję indeks sprawy (jednorazowo): {done}/{total}…"))

    def similarities(self, question, endpoint):
        scores = self.vectors @ embeddings.embed_texts([question], endpoint)[0]
        best = numpy.full(len(self.documents), -1.0)
        numpy.maximum.at(best, self.owners, scores)
        return best


def index_for(tools, emit):
    key = tuple((phone["db_path"], os.path.getmtime(phone["db_path"])) for phone in tools.phones)
    with LOCK:
        if key not in INDEXES:
            emit(status="Buduję indeks sprawy…")
            INDEXES[key] = Index(tools, emit)
        return INDEXES[key]


def in_time(document, frame):
    timed = [item for item in document["entries"] if item["time_utc"]]
    return any(frame.contains(item["time_utc"]) for item in timed) if timed else not (frame.period or frame.hours)


def search(question, tools, emit):
    index, frame = index_for(tools, emit), tools.timeframe
    allowed = [number for number, document in enumerate(index.documents) if in_time(document, frame)]
    if not allowed:
        return [], 0.0
    ranks, best = {}, 0.0
    if index.vectors is not None:
        scores = index.similarities(question, tools.endpoint)[allowed]
        best = float(scores.max())
        for rank, position in enumerate(numpy.argsort(-scores)[:TOP_EACH]):
            ranks[allowed[position]] = 1 / (FUSION + rank)
    stems, numbers = analysis.keywords(question)
    terms = [f'"{stem}"*' for stem in stems] + [f'"{number}"' for number in numbers]
    if terms:
        permitted = set(allowed)
        hits = [row[0] - 1 for row in index.fts.execute("SELECT rowid FROM documents WHERE documents MATCH ? ORDER BY bm25(documents) LIMIT 400",
                                                        (" OR ".join(terms),)) if row[0] - 1 in permitted]
        for rank, number in enumerate(hits[:TOP_EACH]):
            ranks[number] = ranks.get(number, 0) + 1 / (FUSION + rank)
    for person in people.mentioned(question, tools.phones, tools.owner_list()):
        for number in ranks:
            if person["keys"] & index.documents[number]["keys"]:
                ranks[number] += PERSON_BONUS
    ordered = sorted(ranks, key=lambda number: -ranks[number])
    return [index.documents[number] for number in ordered], best


def evidence(documents, frame, budget):
    chosen, used, seen = [], 0, set()
    for document in documents:
        items = [item for item in document["entries"] if item["text"] not in seen and (frame.contains(item["time_utc"]) if item["time_utc"] else True)]
        cost = sum(estimate_tokens(item["text"]) + estimate_tokens(item["translated"] or "") for item in items)
        if not items or used + cost > budget:
            continue
        used += cost
        seen.update(item["text"] for item in items)
        chosen.append(items)
    chosen.sort(key=lambda items: items[0]["time_utc"] or "")
    numbered, blocks = {}, []
    for items in chosen:
        lines = []
        for item in items:
            numbered[len(numbered) + 1] = item
            lines.append(f"[{len(numbered)}] {item['text']}" + (f" [tłumaczenie: {analysis.clip(item['translated'], 300)}]" if item["translated"] else ""))
        blocks.append("\n".join(lines))
    return numbered, "\n\n".join(blocks)


def quoted(quote, item):
    wanted = normalized(re.sub(r"[„”\"'…]", "", quote or ""))
    haystack = normalized(re.sub(r"[„”\"'…]", "", item["text"]))
    return len(wanted) >= MIN_QUOTE and wanted in haystack


def answer(question, tools, header, rules, dialog, ask_model, emit):
    documents, best = search(f"{question} {dialog[-300:]}" if dialog and len(question) < 30 else question, tools, emit)
    numbered, text = evidence(documents, tools.timeframe, EVIDENCE_TOKENS)
    scope = f"{len(documents)} trafień{tools.timeframe.describe()}, do modelu {len(numbered)} wpisów"
    nothing = f"W danych nie znalazłem odpowiedzi na to pytanie ({scope}). To nie dowód, że czegoś nie było."
    if not numbered or (best and best < MIN_SIMILARITY and not analysis.keywords(question)[0]):
        return nothing
    emit(status=f"Znaleziono {len(documents)} fragmentów – Bielik pisze odpowiedź…")
    prompt = (f"{rules}\n\n{header}\n\n" + (f"DOTYCHCZASOWA ROZMOWA:\n{dialog}\n\n" if dialog else "")
              + f"WPISY Z TELEFONÓW (numer w nawiasie to źródło):\n{text}\n\nPYTANIE: {question}")
    result = ask_model(prompt, SCHEMA)
    kept, dropped = [], 0
    for sentence in result.get("zdania", []):
        item = numbered.get(sentence.get("zrodlo"))
        if item is None or not quoted(sentence.get("cytat"), item):
            item = next((other for other in numbered.values() if quoted(sentence.get("cytat"), other)), None)
        if item is None:
            dropped += 1
        else:
            kept.append((sentence["tekst"].strip(), item))
    if kept and embeddings.available(tools.endpoint):
        left = embeddings.embed_texts([text for text, _ in kept], tools.endpoint)
        right = embeddings.embed_texts([item["text"].split(": ", 1)[-1] for _, item in kept], tools.endpoint)
        matching = [pair for pair, score in zip(kept, (left * right).sum(axis=1)) if score >= MIN_SUPPORT]
        dropped += len(kept) - len(matching)
        kept = list(dict(((normalized(text), item["text"]), (text, item)) for text, item in matching).values())
    removed = f"\n\nUsunięto {dropped} zdań bez pokrycia w danych." if dropped else ""
    if not kept or not result.get("jest_odpowiedz", True):
        return nothing + removed
    sources = list(dict.fromkeys(item["text"] for _, item in kept))
    body = "\n".join(f"- {re.sub(r'^[^„\"]{0,60}→[^„\"]{0,40}: ?', '', text)} [#{sources.index(item['text']) + 1}]" for text, item in kept)
    listing = "\n".join(f"#{number} {source}" for number, source in enumerate(sources, 1))
    return (f"{body}\n\nŹródła (dosłownie z bazy):\n{listing}{removed}\n\nZdania napisał Bielik; cytat każdego sprawdzono z bazą, sensu nie. "
            f"Przeszukano cały indeks: {scope}. Godziny w czasie telefonu ({tools.timeframe.zone}).")
