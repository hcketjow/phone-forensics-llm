import json
import os
import re
import sqlite3
import threading
from datetime import datetime

import numpy

from agent_fields import normalized
from agents import token_batches
from gui import analysis, embeddings, people, pictures, places, records, talks, threats, traces
from ollama_env import estimate_tokens

CHUNK_MESSAGES, CHUNK_OVERLAP, CHUNK_GAP_S = 8, 2, 6 * 3600
TOP_EACH, FUSION, PERSON_BONUS = 40, 60, 0.012
EVIDENCE_TOKENS, MIN_IMAGE_PX, MAX_SENTENCES = 3600, 200, 6
MIN_SIMILARITY, MIN_QUOTE, MIN_SUPPORT, MIN_PREFIX = 0.42, 6, 0.45, 40
USER_IMAGES = re.compile(r"/(?:media|storage/emulated)/\d+/(?!Android/(?:data|obb)/)|/Photos/(?!other/)[^/]+/|/app_parts/|/com\.whatsapp/files/(?:\.Shared/|me\.jpg)|/org\.telegram[^/]*/")
NOT_PHOTOS = re.compile(r"(?i)sticker|/\.thumbnails/")
INFERENCE_CLAUSE = re.compile(r"(?i),?\s*co\s+(?:potwierdza|wskazuje|sugeruje|oznacza|świadczy)[^.]*")
INFERENCE = re.compile(r"mozna (?:stwierdzic|wnioskowac|uznac|przypuszczac)|na podstawie|swiadcz\w*|suger\w*|prawdopodobnie|zapewne|wskazuj\w*|potwierdz\w*|moze byc|moga byc|byc moze|wszystkie \w+ sa\b|wynika z")
ABSENCE = re.compile(r"\bnie ma (?:w tym|w nich|tu|tam|zadn|slad|oznak|mowy|nic)|\bbrak (?:w tym|oznak|slad|dowod|informacj|wzmian)|\bnic nie (?:wskazuje|swiadczy|sugeruje|mowi)"
                     r"|\bnie (?:wynika|wspomina|pojawia sie|widac|wyraza|okazuje)|\bzaden (?:wpis|z wpisow)|\bnie znaleziono|\bnie dotycz")
META_STEMS = ("rozmo", "wiado", "pisa", "napis", "mowi", "powie", "kiedyk", "wynik", "takie", "whats", "messe", "teleg", "signa", "czate", "sms")
DETAIL = re.compile(r"\w+\.(?:jpe?g|png|webp|opus|mp4|pdf)\b|\b\d{7,}\b|\b\d{1,2}:\d{2}\b|\b\d{4}-\d{2}-\d{2}\b")
WEEKDAYS = (("poniedzial", "monday"), ("wtor", "tuesday"), ("srod", "wednesday"), ("czwart", "thursday"), ("piat", "friday"), ("sobot", "saturday"), ("niedziel", "sunday"))
PROPER_NAME = re.compile(r"(?<![.!?:„\"'(] )(?<!^)\b[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]{3,}")
NUMBER = re.compile(r"\d+")
FOOTER = re.compile(r"Odpowiedź złożona przez kod|^Relację poznasz pytaniem|^Godziny w czasie telefonu")
MAX_PART_ITEMS, MAX_FOUND_PARTS, MAX_MISSED = 60, 4, 12
FOUND_RULES = ("Poniższe wpisy wyszukano w bazie dokładnie dla tego pytania i są kompletne. Odpowiedz na pytanie, korzystając z nich: pierwsze zdanie odpowiada wprost, "
               "kolejne podają najważniejsze szczegóły. Liczby podane we wpisach są policzone z całej bazy – przepisuj je, nie licz samodzielnie. "
               "Jeśli pytanie prosi o listę osób, numerów albo zdarzeń, napisz osobne zdanie o każdym. Do 10 zdań. Każde zdanie jest pełne i samodzielne: zawiera imię lub numer osoby i nie zapowiada listy. Wiadomość to nie połączenie – nie zamieniaj ich. Tekst ze schowka nazywaj tekstem ze schowka, nie wiadomością. Nie pisz o wpisach usługowych, jeśli pytanie dotyczy osób. "
               "Jeśli wpisy mówią, że czegoś jest 0 albo brak, napisz to wprost.")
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
    for label, text, time_utc, keys in traces.documents(tools):
        yield label, [entry(text, time_utc, keys)]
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
    wanted = wanted[:max(MIN_PREFIX, len(wanted) * 2 // 3)] if len(wanted) > MIN_PREFIX else wanted
    return len(wanted) >= MIN_QUOTE and any(wanted in normalized(re.sub(r"[„”\"'…]", "", text or "")) for text in (item["text"], item["translated"], item.get("shown")))


def without_inference(text, item):
    text = INFERENCE_CLAUSE.sub("", text).strip()
    known = analysis.strip_pl(f"{item['text']} {item['translated'] or ''}")
    return None if any(match.group(0) not in known for match in INFERENCE.finditer(analysis.strip_pl(text))) else text


def claims_absence(text, item):
    known = analysis.strip_pl(f"{item['text']} {item['translated'] or ''}")
    return any(match.group(0) not in known for match in ABSENCE.finditer(analysis.strip_pl(text)))


def off_topic(text, item, question, known):
    """Zdanie używa słowa z pytania (np. „zazdrość”), którego nie ma w cytowanym wpisie – to ocena modelu, nie treść wpisu."""
    names = {analysis.strip_pl(part)[:4] for labels in known.values() for label in labels for part in people.NAME_WORD.findall(label)}
    source, words = analysis.strip_pl(f"{item['text']} {item['translated'] or ''}"), people.NAME_WORD.findall(analysis.strip_pl(text))
    for stem in analysis.keywords(question)[0]:
        if stem[:4] in names or stem.startswith(META_STEMS):
            continue
        if any(word.startswith(stem[:5]) for word in words) and stem[:5] not in source:
            return True
    return False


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
    moment, spoken = item.get("moment") or tools.timeframe.local(item["time_utc"]), analysis.strip_pl(text)
    for number, (polish, english) in enumerate(WEEKDAYS):
        if re.search(rf"\b{polish}\w*", spoken) and not re.search(rf"\b(?:{polish}|{english})", plain) and not (moment and moment.weekday() == number):
            return False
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


def reason_to_reject(text, item, tools, known, scope):
    heading = item.get("heading")
    wide = {**item, "text": f"{item['text']} {scope}"} if heading and scope else item
    if not names_present(text, wide, tools, known):
        return "wymienia osobę, której nie ma w tym wpisie"
    if not details_present(text, wide, tools):
        return "podaje godzinę, datę, dzień, numer lub nazwę, których nie ma w tym wpisie; jedno zdanie może dotyczyć tylko jednego wpisu"
    if not author_matches(text, item, known):
        return "myli nadawcę z odbiorcą"
    if scope is not None and not set(NUMBER.findall(text)) <= set(NUMBER.findall(f"{item['text']} {scope if heading else ''}")):
        return "podaje liczbę, której nie ma w tym wpisie"
    return None


def checked(result, numbered, tools, scope=None, question=None):
    kept, rejected, known = [], [], people.known_people(tools.phones, tools.owner_list())
    for sentence in result.get("zdania", []):
        item = numbered.get(sentence.get("zrodlo"))
        if item is None or not quoted(sentence.get("cytat"), item):
            item = next((other for other in numbered.values() if quoted(sentence.get("cytat"), other)), None)
        written_text = re.sub(r"^\d+[.)]\s+|\s*\(źródł[oa]:?[^)]*\)", "", sentence["tekst"]).strip()
        if written_text.endswith(":"):
            continue
        if item is None:
            rejected.append((written_text, None, "cytatu nie ma we wpisach"))
            continue
        text = without_inference(written_text, item)
        reason = (reason_to_reject(text, item, tools, known, scope) if text else "zawiera przypuszczenie lub wniosek") or (
            "twierdzi, że czegoś nie ma – jeden wpis tego nie dowodzi" if claims_absence(text, item) else None) or (
            "ocenia wpis słowem z pytania, którego we wpisie nie ma" if question and off_topic(text, item, question, known) else None)
        if reason:
            rejected.append((written_text, item, reason))
        else:
            kept.append((text, item))
    if kept and embeddings.available(tools.endpoint):
        left = embeddings.embed_texts([text for text, _ in kept], tools.endpoint)
        right = embeddings.embed_texts([item["text"].split(": ", 1)[-1] + (f" {item['translated']}" if item["translated"] else "") for _, item in kept], tools.endpoint)
        scores = (left * right).sum(axis=1)
        rejected += [(text, item, "znaczy coś innego niż wpis") for (text, item), score in zip(kept, scores) if score < MIN_SUPPORT and not item.get("heading")]
        kept = [pair for pair, score in zip(kept, scores) if score >= MIN_SUPPORT or pair[1].get("heading")]
    return list({normalized(text): (text, item) for text, item in reversed(kept)}.values())[::-1], rejected


def written(kept, dropped):
    sources = list(dict.fromkeys(item["text"] for _, item in kept))
    body = "\n".join(f"- {re.sub(r'^[^„\"]{0,60}→[^„\"]{0,40}: ?', '', text)} [#{sources.index(item['text']) + 1}]" for text, item in kept)
    listing = "\n".join(f"#{number} {source}" for number, source in enumerate(sources, 1))
    return f"{body}\n\nŹródła (dosłownie z bazy):\n{listing}" + (f"\n\nUsunięto {dropped} zdań bez pokrycia w danych." if dropped else "")


def spoken(text):
    match = SIDES.match(text)
    return f"{text[:match.start(1)]}nadawca (autor): {match[1]}; odbiorca: {match[2]}; treść: {text[match.end():]}" if match else text


def found_items(found, tools):
    items, phone, group = [], "", ""
    for raw in found.split("\n"):
        line = raw.strip()
        if not line or FOOTER.search(line):
            continue
        if not line.startswith("- "):
            named = next((entry["name"] for entry in tools.phones if entry["name"] in line), None)
            phone, group = (named, "") if named and len(line) < 120 else (phone, line if len(line) < 100 else group)
            items.append({**entry(line), "heading": True, "shown": line, "extra": line.startswith("ODRZUCONE")})
            continue
        text = line[2:]
        where = "; ".join(part for part in (group, phone if phone not in text and phone not in group else "") if part)
        moment = re.match(r"(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})", text)
        items.append({**entry(f"{text} [{where}]" if where else text), "heading": False, "shown": spoken(text) + (f" [{where}]" if where else ""),
                      "extra": group.startswith("ODRZUCONE"),
                      "moment": datetime.strptime(" ".join(moment.groups()), "%Y-%m-%d %H:%M") if moment else None})
    return items


def limited(number):
    schema = json.loads(json.dumps(SCHEMA))
    schema["properties"]["zdania"].update(minItems=1, maxItems=number)
    return schema


def ask_checked(prompt, numbered, tools, scope, ask_model, emit):
    kept, rejected = checked(ask_model(prompt, limited(min(10, len(numbered) + 1))), numbered, tools, scope)
    if rejected:
        emit(status=f"Bielik poprawia {len(rejected)} zdań…")
        positions = {id(item): index for index, item in numbered.items()}
        wrong = "\n".join(f"- „{text}” – błąd: {reason}" + (f". Wpis [{positions[id(item)]}]: {item['shown']}" if item else "") for text, item, reason in rejected)
        done = {id(item) for _, item in kept}
        fixed, still = checked(ask_model(f"{prompt}\n\nTWOJE POPRZEDNIE ZDANIA Z BŁĘDAMI:\n{wrong}\n\nNapisz poprawione wersje tylko tych zdań, każde do jednego wpisu, zgodnie z jego treścią.",
                                         limited(min(5, len(rejected)))), numbered, tools, scope)
        kept, rejected = kept + [(text, item) for text, item in fixed if id(item) not in done], still
    return kept, rejected


def answer_found(question, found, tools, header, rules, dialog, ask_model, emit):
    items = found_items(found, tools)
    sent = [item for item in items if not item["extra"]]
    scope = question
    parts = token_batches(sent, lambda item: item["shown"], MAX_PART_ITEMS, EVIDENCE_TOKENS) or [sent]
    kept, rejected = [], []
    for number, part in enumerate(parts[:MAX_FOUND_PARTS], 1):
        emit(status=f"Znaleziono {len(items)} wpisów – Bielik pisze odpowiedź" + (f" ({number}/{min(len(parts), MAX_FOUND_PARTS)})…" if len(parts) > 1 else "…"))
        numbered = dict(enumerate(part, 1))
        prompt = (f"{rules}\n\n{FOUND_RULES}\n\n{header}\n\n" + (f"DOTYCHCZASOWA ROZMOWA:\n{dialog}\n\n" if dialog else "")
                  + "WPISY ZNALEZIONE W BAZIE DLA TEGO PYTANIA (numer w nawiasie to źródło):\n" + "\n".join(f"[{index}] {item['shown']}" for index, item in numbered.items())
                  + f"\n\nPYTANIE: {question}")
        new, lost = ask_checked(prompt, numbered, tools, scope, ask_model, emit)
        kept += new
        rejected += lost
    kept = list({normalized(text): (text, item) for text, item in reversed(kept)}.values())[::-1]
    used = {id(item) for _, item in kept}
    entries = [item for item in sent if not item["heading"]]
    missed = [item for item in entries if id(item) not in used]
    body = written(kept, len(rejected)) if kept else ("Bielik nie napisał zdania zgodnego z danymi. Wpisy z bazy:\n" + "\n".join(f"- {item['text']}" for item in (entries or sent)[:8]))
    if kept and missed:
        shown = missed[:MAX_MISSED]
        body += (f"\n\nZnalezione, nieopisane przez Bielika ({len(missed)} z {len(entries)}):\n" + "\n".join(f"- {item['text']}" for item in shown)
                 + ("\nPozostałe są na liście znalezionych wpisów." if len(missed) > len(shown) else ""))
    unread = f" Bielik przeczytał pierwsze {sum(len(part) for part in parts[:MAX_FOUND_PARTS])} z {len(sent)}." if len(parts) > MAX_FOUND_PARTS else ""
    return (f"{body}\n\nZnalezione wpisy ({len(items)}):\n" + "\n".join(f"· {item['text']}" for item in items)
            + f"\n\nZdania napisał Bielik; cytat każdego sprawdzono z bazą, sensu nie. Wpisy wyszukano w bazie.{unread} Godziny w czasie telefonu ({tools.timeframe.zone}).")


def answer(question, tools, header, rules, dialog, ask_model, emit):
    documents, best = search(f"{question} {dialog[-300:]}" if dialog and len(question) < 30 else question, tools, emit)
    numbered, text = evidence(documents, tools.timeframe, EVIDENCE_TOKENS)
    scope = f"{len(documents)} trafień{tools.timeframe.describe()}, do modelu {len(numbered)} wpisów"
    nothing = f"Nie wiem. W danych nie znalazłem odpowiedzi na to pytanie ({scope}). To nie dowód, że czegoś nie było."
    if not numbered or (best and best < MIN_SIMILARITY and not analysis.keywords(question)[0]):
        return nothing
    emit(status=f"Znaleziono {len(documents)} fragmentów – Bielik pisze odpowiedź…")
    prompt = (f"{rules}\n\n{header}\n\n" + (f"DOTYCHCZASOWA ROZMOWA:\n{dialog}\n\n" if dialog else "")
              + f"WPISY Z TELEFONÓW (numer w nawiasie to źródło):\n{text}\n\nPYTANIE: {question}")
    result = ask_model(prompt, SCHEMA)
    kept, rejected = checked(result, numbered, tools, question=question)
    if kept and len(rejected) >= len(kept):
        rejected += [(text, item, "większość odpowiedzi była bez pokrycia") for text, item in kept]
        kept = []
    dropped, pointed = len(rejected), list({id(item): item for _, item, _ in rejected if item}.values())
    removed = f"\n\nUsunięto {dropped} zdań bez pokrycia w danych." if dropped else ""
    if not result.get("jest_odpowiedz", True) or not kept and not pointed:
        return nothing + removed
    if not kept:
        return ("Nie wiem – Bielik nie napisał odpowiedzi zgodnej z danymi. Te wpisy Bielik wskazał jako związane z pytaniem (dosłownie z bazy):\n"
                + "\n".join(f"- {item['text']}" for item in pointed) + f"{removed}\n\nOceń je samodzielnie. Przeszukano cały indeks: {scope}. "
                f"Godziny w czasie telefonu ({tools.timeframe.zone}).")
    return (f"{written(kept, dropped)}\n\nZdania napisał Bielik; cytat każdego sprawdzono z bazą, sensu nie. "
            f"Przeszukano cały indeks: {scope}. Godziny w czasie telefonu ({tools.timeframe.zone}).")
