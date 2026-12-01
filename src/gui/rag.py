import os
import re
import sqlite3
import threading

import numpy

from agent_fields import normalized
from gui import analysis, embeddings, people, pictures, places, records, talks, threats
from ollama_env import estimate_tokens

CHUNK_MESSAGES, CHUNK_OVERLAP, CHUNK_GAP_S = 8, 2, 6 * 3600
TOP_EACH, FUSION, PERSON_BONUS = 40, 60, 0.012
EVIDENCE_TOKENS, MIN_IMAGE_PX, MAX_SENTENCES = 3600, 200, 6
MIN_SIMILARITY, MIN_QUOTE, MIN_SUPPORT = 0.42, 6, 0.45
USER_IMAGES = re.compile(r"/(?:media|storage/emulated)/\d+/(?!Android/(?:data|obb)/)|/Photos/(?!other/)[^/]+/|/app_parts/|/com\.whatsapp/files/(?:\.Shared/|me\.jpg)|/org\.telegram[^/]*/")
NOT_PHOTOS = re.compile(r"(?i)sticker|/\.thumbnails/")
INFERENCE_CLAUSE = re.compile(r"(?i),?\s*co\s+(?:potwierdza|wskazuje|sugeruje|oznacza|świadczy)[^.]*")
INFERENCE = re.compile(r"mozna (?:stwierdzic|wnioskowac|uznac|przypuszczac)|na podstawie|swiadcz\w*|suger\w*|prawdopodobnie|zapewne|wskazuj\w*|potwierdz\w*|moze byc|moga byc|byc moze|wszystkie \w+ sa\b|wynika z")
DETAIL = re.compile(r"\w+\.(?:jpe?g|png|webp|opus|mp4|pdf)\b|\b\d{7,}\b|\b\d{1,2}:\d{2}\b")
PROPER_NAME = re.compile(r"(?<![.!?:„\"'(] )(?<!^)\b[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]{3,}")
SIDES = re.compile(r"(?:Połączenie )?(?:[\d-]{10} [\d:]{8}|bez czasu): ([^:„]+?) → ([^:„]+?): ")
RECEIVING = re.compile(r"\b(?:dosta[lw]|otrzym|odebra|odbier|zosta[lw])\w*")
DEVICE_EVENTS = "rodzaj IS NULL AND (zdarzenie LIKE 'phone started%' OR zdarzenie LIKE 'SIM%' OR zdarzenie LIKE 'device s%' OR zdarzenie LIKE '%airplane%')"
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
    for exchange in talk.values():
        part, previous = [], None
        for record in exchange:
            moment = tools.timeframe.local(record["time_utc"])
            gap = previous and moment and (moment - previous).total_seconds() > CHUNK_GAP_S
            if part and (gap or len(part) >= CHUNK_MESSAGES):
                yield "rozmowa", [message_entry(item, tools) for item in part]
                part = [] if gap else part[-CHUNK_OVERLAP:]
            part.append(record)
            previous = moment or previous
        if part:
            yield "rozmowa", [message_entry(item, tools) for item in part]


def user_image(image):
    paths = " ".join(path for path in (image["sciezka"], records.file_path(image), records.detail(image, "path", ("photos",))) if path)
    return bool(USER_IMAGES.search(paths)) and not NOT_PHOTOS.search(paths) and max(image["width"] or 0, image["height"] or 0) >= MIN_IMAGE_PX


def other_documents(tools):
    frame, senders = tools.timeframe, pictures.origins(tools)
    for record in talks.load(tools, "calls"):
        yield "połączenie", [entry("Połączenie " + talks.line(record, tools, True)[2:], record["time_utc"], (record["sender"][0], record["receiver"][0]))]
    for item in records.texts(tools.phones):
        if item["kind"] == "nagranie" or threats.readable(item["text"]):
            yield item["kind"], [entry(f"{frame.text(item['time_utc'])}: {item['kind']} {item['who']} [{item['phone']}], autor nieustalony: „{item['text']}”",
                                       item["time_utc"], (), item["translated_text"] if trusted(item["text"], item.get("translated_text")) else None)]
    for phone in tools.phones:
        owner, keys = tools.owner_name(phone["name"]), tuple(tools.owner_of(phone["name"])["numbers"])
        for image in records.images(phone["db_path"]):
            description = image["tlumaczenie"] or image["opis"]
            key = (phone["name"], image["nazwa"])
            if description and user_image(image) and senders.get(key, True) is not None:
                time_utc, sender = senders.get(key) or (image["time_utc"], None)
                yield "zdjęcie", [entry(f"{frame.text(time_utc)}: zdjęcie {image['nazwa']} w telefonie {phone['name']} ({'zrobione aparatem telefonu' if records.camera_image(image) else sender or 'nadawca i autor nieustaleni'}), opis automatyczny: "
                                        f"{description}" + (f"; obiekty: {image['obiekty']}" if image["obiekty"] else ""), time_utc)]
        rows, _ = places.load(tools, phone)
        for row in places.distinct([row for row in rows if row["category"] in places.TITLES]):
            yield "miejsce", [entry(f"{places.SHORT[row['category']]}, telefon {phone['name']} ({owner}): {places.line(row, tools)[2:]}", row["time_utc"], keys)]
        for label, rows in (("odwiedzona strona", records.read(phone["db_path"], "przegladanie", "rodzaj = 'odwiedziny'")),
                            ("wyszukiwana fraza", records.read(phone["db_path"], "przegladanie", "rodzaj = 'wyszukiwanie'")),
                            ("wpisany adres", records.read(phone["db_path"], "przegladanie", "rodzaj = 'wpisany adres'")),
                            ("wydarzenie w kalendarzu", records.read(phone["db_path"], "kalendarz")),
                            ("zdarzenie urządzenia", records.read(phone["db_path"], "urzadzenie", DEVICE_EVENTS))):
            for text in dict.fromkeys(describe(label, row, phone, owner, frame) for row in rows):
                if text[1].strip():
                    yield label, [entry(f"{frame.text(text[0])}: {label}, telefon {phone['name']} ({owner}): {analysis.clip(text[1], 300)}", text[0], keys)]
        for row in records.read(phone["db_path"], "urzadzenie", "rodzaj = 'Bluetooth' AND mac LIKE '__:__:__:__:__:__'"):
            yield "urządzenie Bluetooth", [entry(f"Z telefonem {phone['name']} ({owner}) sparowano urządzenie Bluetooth: {row['nazwa'] or row['mac']}", None, keys)]
        usage = {}
        for row in records.read(phone["db_path"], "aktywnosc", "rodzaj = 'użycie aplikacji' AND zdarzenie IN ('foreground', 'launch')"):
            moment = frame.local(row["time_utc"])
            if moment:
                names = usage.setdefault(moment.date().isoformat(), {})
                name = row["nazwa"] or row["pakiet"]
                names[name] = names.get(name, 0) + 1
                usage[moment.date().isoformat()].setdefault("", row["time_utc"])
        for day, names in usage.items():
            first = names.pop("")
            top = sorted(names.items(), key=lambda item: -item[1])[:12]
            yield "użycie aplikacji", [entry(f"{day}: aplikacje używane w telefonie {phone['name']} ({owner}), najczęściej otwierane: "
                                             + ", ".join(f"{name} ({number})" for name, number in top), first, keys)]


def describe(label, row, phone, owner, frame):
    columns = {"odwiedzona strona": ("tytul", "url"), "wyszukiwana fraza": ("fraza",), "wpisany adres": ("fraza", "url"),
               "wydarzenie w kalendarzu": ("tytul", "miejsce", "opis"), "zdarzenie urządzenia": ("zdarzenie", "opis")}[label]
    return row["time_utc"], " ".join(str(row[column]) for column in columns if row[column])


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
    return len(wanted) >= MIN_QUOTE and any(wanted in normalized(re.sub(r"[„”\"'…]", "", text or "")) for text in (item["text"], item["translated"]))


def without_inference(text, item):
    text = INFERENCE_CLAUSE.sub("", text).strip()
    known = analysis.strip_pl(f"{item['text']} {item['translated'] or ''}")
    return None if any(match.group(0) not in known for match in INFERENCE.finditer(analysis.strip_pl(text))) else text


def names_present(text, item, tools, known):
    source = people.NAME_WORD.findall(f"{item['text']} {item['translated'] or ''}")
    source += [part for phone in tools.phones if phone["name"] in item["text"] for part in people.NAME_WORD.findall(tools.owner_name(phone["name"]))]
    words = people.NAME_WORD.findall(text)
    for labels in known.values():
        parts = {part for label in labels for part in people.NAME_WORD.findall(label)}
        if any(people.same_name(word, part) for word in words for part in parts) and not any(people.same_name(word, part) for word in source for part in parts):
            return False
    return True


def details_present(text, item, tools):
    source = f"{item['text']} {item['translated'] or ''}".lower()
    plain = analysis.strip_pl(source) + " " + analysis.strip_pl(" ".join(tools.owner_name(phone["name"]) for phone in tools.phones))
    return all(detail.lower() in source for detail in DETAIL.findall(text)) and all(
        analysis.strip_pl(name)[:4] in plain for name in PROPER_NAME.findall(text))


def author_matches(text, item, known):
    sides = SIDES.match(item["text"])
    words = people.NAME_WORD.findall(text)
    if not sides or not words or RECEIVING.search(analysis.strip_pl(text)):
        return True
    sender, receiver = (people.NAME_WORD.findall(side) for side in sides.groups())
    subject = [part for labels in known.values() for label in labels for part in people.NAME_WORD.findall(label)
               if analysis.strip_pl(part) == analysis.strip_pl(words[0])]
    if not subject:
        return True
    return any(people.same_name(part, name) for part in subject for name in sender) or not any(people.same_name(part, name) for part in subject for name in receiver)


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
    kept, dropped, known = [], 0, people.known_people(tools.phones, tools.owner_list())
    for sentence in result.get("zdania", []):
        item = numbered.get(sentence.get("zrodlo"))
        if item is None or not quoted(sentence.get("cytat"), item):
            item = next((other for other in numbered.values() if quoted(sentence.get("cytat"), other)), None)
        text = without_inference(re.sub(r"\s*\(źródł[oa]:?[^)]*\)", "", sentence["tekst"]).strip(), item) if item else None
        if not text or not names_present(text, item, tools, known) or not details_present(text, item, tools) or not author_matches(text, item, known):
            dropped += 1
        else:
            kept.append((text, item))
    if kept and embeddings.available(tools.endpoint):
        left = embeddings.embed_texts([text for text, _ in kept], tools.endpoint)
        right = embeddings.embed_texts([item["text"].split(": ", 1)[-1] + (f" {item['translated']}" if item["translated"] else "") for _, item in kept], tools.endpoint)
        matching = [pair for pair, score in zip(kept, (left * right).sum(axis=1)) if score >= MIN_SUPPORT]
        dropped += len(kept) - len(matching)
        kept = list({normalized(text): (text, item) for text, item in reversed(matching)}.values())[::-1]
    removed = f"\n\nUsunięto {dropped} zdań bez pokrycia w danych." if dropped else ""
    if not kept or not result.get("jest_odpowiedz", True):
        return nothing + removed
    sources = list(dict.fromkeys(item["text"] for _, item in kept))
    body = "\n".join(f"- {re.sub(r'^[^„\"]{0,60}→[^„\"]{0,40}: ?', '', text)} [#{sources.index(item['text']) + 1}]" for text, item in kept)
    listing = "\n".join(f"#{number} {source}" for number, source in enumerate(sources, 1))
    return (f"{body}\n\nŹródła (dosłownie z bazy):\n{listing}{removed}\n\nZdania napisał Bielik; cytat każdego sprawdzono z bazą, sensu nie. "
            f"Przeszukano cały indeks: {scope}. Godziny w czasie telefonu ({tools.timeframe.zone}).")
