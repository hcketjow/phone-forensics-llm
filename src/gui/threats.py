import hashlib
import os
import re
import sqlite3

import requests

from agent_fields import normalized
from agents import system_sender, token_batches
from gui import analysis, people, talks
from gui import records as records_module
from gui.store import APP_DIR

QUESTION = re.compile(r"\bgroz[iy]\w*|\bgrozb\w*|zastrasz\w*|szanta\w*|\bneka\w*|obelg\w*|obraza\w*|wyzywa\w*|wulgar\w*|przemoc\w*")
LEXICON = re.compile(r"\bzabij\w*|\bzajeb\w*|\bpozalujesz|\bdopadne|\bpobije|\bpolamie|\budusz|\bzniszcze ci\w*|\bspale ci\w*|poderzn\w*"
                     r"|\bkill (you|her|him|them)|\bhurt you|\byou.ll regret|\bi.ll destroy you")
KINDS = {"groźba": "zapowiedź krzywdy: śmierci, pobicia, zniszczenia, zemsty",
         "nacisk": "zastraszanie, żądanie pod presją, szantaż, uporczywe narzucanie się",
         "obelga": "wyzwiska lub poniżanie drugiej osoby",
         "brak": "zwykła wiadomość, także żart, ciekawostka, troska lub opowieść o kimś innym"}
TITLES = {"groźba": "GROŹBY", "nacisk": "NACISK I ZASTRASZANIE", "obelga": "OBELGI"}
CACHE_PATH, VERSION, BATCH_ITEMS, BATCH_TOKENS = os.path.join(APP_DIR, "assessments.db"), "2", 20, 2200
CONTEXT_MESSAGES = 3


def cache():
    os.makedirs(APP_DIR, exist_ok=True)
    database = sqlite3.connect(CACHE_PATH, timeout=30)
    database.execute("CREATE TABLE IF NOT EXISTS assessment (hash TEXT PRIMARY KEY, kind TEXT)")
    return database


def text_hash(record):
    return hashlib.sha1(f"{VERSION}|{record['sender'][0]}|{record['receiver'][0]}|{record['time_utc']}|{record['body']}".encode("utf-8")).hexdigest()


def readable(text):
    words = re.findall(r"\S+", text or "")
    real = [word for word in words if re.fullmatch(r"[^\W\d_]{4,}[.,!?:;]*", word) and re.search(r"[aeiouyąęó]", word.lower())
            and not word.isupper()]
    return len(real) >= 4 and len(real) / len(words) >= 0.4


def records(tools):
    found, skipped = [], 0
    for record in talks.load(tools, "messages"):
        if not record["body"]:
            continue
        if record["direction"] == "received" and "@lid" not in str(record["contact"]) and system_sender(record["contact"]):
            skipped += 1
            continue
        found.append(record)
    for item in records_module.texts(tools.phones):
        if (item["kind"] == "nagranie" or readable(item["text"])):
            unknown = (f"{item['kind']}:{item['who']}", f"autor nieustalony ({item['kind']}: {item['who']})")
            found.append({**item, "body": item["text"], "sender": unknown, "receiver": ("", tools.owner_name(item["phone"])),
                          "phones": [item["phone"]], "attachment": None})
    return found, skipped


def role(person, question):
    if re.search(r"\bkto\b", analysis.strip_pl(question)) and person["role"] not in ("od", "przez"):
        return "receiver"
    written = question[person["start"]:person["end"]].split()[0]
    nominative = any(analysis.strip_pl(written) == analysis.strip_pl(part) for part in people.NAME_WORD.findall(person["name"]))
    return "sender" if nominative or re.match(r"(?i)w[lł]a[sś]ciciel(ka)?$", written) or person["role"] in ("od", "przez") else "receiver"


def render(item):
    return f"{item['sender'][1]} → {item['receiver'][1]}: {analysis.clip(item['body'], 500)}"


def remembered():
    with cache() as database:
        return dict(database.execute("SELECT hash, kind FROM assessment"))


def remember(rated):
    with cache() as database:
        database.executemany("INSERT OR REPLACE INTO assessment VALUES (?, ?)", rated.items())


def first_look(items, ask_model, emit):
    kinds = remembered()
    waiting = sorted((item for item in items if text_hash(item) not in kinds),
                     key=lambda item: (tuple(sorted((item["sender"][0], item["receiver"][0]))), item["time_utc"] or ""))
    batches = token_batches(waiting, render, BATCH_ITEMS, BATCH_TOKENS)
    definitions = "\n".join(f"- {kind}: {meaning}" for kind, meaning in KINDS.items())
    for number, batch in enumerate(batches, 1):
        emit(status=f"Bielik ocenia każdą wiadomość: partia {number}/{len(batches)} (wynik zostanie zapamiętany)…")
        names = [f"t{index}" for index in range(1, len(batch) + 1)]
        schema = {"type": "object", "required": names, "properties": {name: {"type": "string", "enum": list(KINDS)} for name in names}}
        prompt = (f"Oceń każdą wiadomość osobno i przypisz jedną kategorię:\n{definitions}\nAutorem jest osoba przed strzałką.\n\n"
                  + "\n".join(f"{name}. {render(item)}" for name, item in zip(names, batch)))
        try:
            answer = ask_model(prompt, schema)
        except (requests.RequestException, ValueError, KeyError):
            continue
        rated = {text_hash(item): answer.get(name) for name, item in zip(names, batch) if answer.get(name) in KINDS}
        kinds.update(rated)
        remember(rated)
    return kinds


def second_look(flagged, everything, kinds, ask_model, emit):
    checked = remembered()
    definitions = "\n".join(f"- {kind}: {meaning}" for kind, meaning in KINDS.items())
    schema = {"type": "object", "required": ["wyjasnienie", "cytat", "kategoria"], "properties": {
        "wyjasnienie": {"type": "string", "maxLength": 200}, "cytat": {"type": "string", "maxLength": 160},
        "kategoria": {"type": "string", "enum": list(KINDS)}}}
    for number, item in enumerate(flagged, 1):
        key = "2:" + text_hash(item)
        if key not in checked:
            emit(status=f"Bielik sprawdza ponownie wskazane wiadomości: {number}/{len(flagged)}…")
            sides = {item["sender"][0], item["receiver"][0]}
            talk = [other for other in everything if {other["sender"][0], other["receiver"][0]} == sides
                    and (other["time_utc"] or "") < (item["time_utc"] or "")][-CONTEXT_MESSAGES:]
            before = "\n".join(render(other) for other in talk) or "(brak)"
            prompt = (f"Oceniasz JEDNĄ wiadomość w sprawie karnej. Kategorie:\n{definitions}\n\nWcześniejsze wiadomości (tylko kontekst):\n{before}\n\n"
                      f"OCENIANA WIADOMOŚĆ:\n{render(item)}\n\nNajpierw wyjaśnij jednym zdaniem, co autor chce powiedzieć odbiorcy. Potem przepisz "
                      "dosłownie fragment ocenianej wiadomości, który jest groźbą, naciskiem lub obelgą (pusty, jeśli go nie ma). Na końcu podaj "
                      "kategorię. Zaproszenie, pytanie, prośba, troska, flirt, żart i relacja o innych osobach to „brak”.")
            try:
                answer = ask_model(prompt, schema)
            except (requests.RequestException, ValueError, KeyError):
                continue
            quote = normalized(answer.get("cytat"))
            kind = answer.get("kategoria") if quote and quote in normalized(item["body"]) else "brak"
            checked[key] = kind
            remember({key: kind})
        kinds[text_hash(item)] = checked[key]
    return kinds


def answer(question, tools, ask_model, emit):
    if not QUESTION.search(analysis.strip_pl(question)):
        return None
    missing = talks.unknown_names(question, tools)
    if missing:
        return f"W kontaktach i rozmowach telefonów w sprawie nie ma osoby o nazwie: {', '.join(missing)}."
    persons = people.mentioned(question, tools.phones, tools.owner_list())
    everything, skipped = records(tools)
    codes = tools.codes_in(question) if not persons else set()
    items = [record for record in everything if tools.timeframe.contains(record["time_utc"])
             and (not codes or any(codes & tools.codes_in(name) for name in record["phones"]))]
    unknown = [item for item in items if item["sender"][1].startswith("autor nieustalony")]
    written = [item for item in items if not item["sender"][1].startswith("autor nieustalony")]
    for person in persons:
        side = role(person, question)
        written = [item for item in written if item[side][0] in person["keys"]]
    wanted = {record["phones"][0] for record in everything if any(record["receiver"][0] in person["keys"] for person in persons)}
    if persons:
        unknown = [item for item in unknown if item["phones"][0] in wanted]
    chosen = written + unknown
    kinds = first_look(chosen, ask_model, emit)
    flagged = [item for item in chosen if kinds.get(text_hash(item)) in TITLES]
    kinds = second_look(flagged, everything, kinds, ask_model, emit)
    groups = {kind: [] for kind in TITLES}
    unrated = 0
    for item in sorted(chosen, key=lambda record: record["time_utc"] or ""):
        kind = kinds.get(text_hash(item))
        unrated += kind is None
        by_word = bool(LEXICON.search(analysis.strip_pl(item["body"])))
        if by_word and kind != "groźba":
            groups["groźba"].append(talks.line(item, tools) + " [wskazane przez słownik; ocena Bielika: " + (kind or "brak oceny") + "]")
        elif kind in groups:
            groups[kind].append(talks.line(item, tools) + (" [wskazane też przez słownik]" if by_word else ""))
    scope = "".join(f", {'autor' if role(person, question) == 'sender' else 'odbiorca'}: {person['name']}" for person in persons)
    total = sum(len(lines) for lines in groups.values())
    parts = [f"Przejrzano {len(written)} wiadomości i {len(unknown)} nagrań/tekstów z obrazów{scope}{tools.timeframe.describe()}. "
             f"Wskazane do sprawdzenia: {total} (Bielik wstępnie wskazał {len(flagged)}, resztę odrzucił przy drugiej ocenie)."]
    parts += [f"{TITLES[kind]} ({len(lines)})\n" + ("\n".join(lines) or "- nie wskazano") for kind, lines in groups.items()]
    rejected = [talks.line(item, tools) for item in sorted(flagged, key=lambda record: record["time_utc"] or "")
                if kinds.get(text_hash(item)) == "brak" and not LEXICON.search(analysis.strip_pl(item["body"]))]
    if rejected:
        parts.append(f"ODRZUCONE PRZY DRUGIEJ OCENIE ({len(rejected)}) – przejrzyj, jeśli ważny jest kontekst\n" + "\n".join(rejected))
    if unrated:
        parts.append(f"Uwaga: {unrated} tekstów nie udało się ocenić – sprawdzono je tylko słownikiem.")
    parts.append(f"Treść, autora i czas podaje baza; kategorię przypisał Bielik i może się mylić w obie strony. Pominięto {skipped} wiadomości "
                 f"od nadawców systemowych. Godziny w czasie telefonu ({tools.timeframe.zone}).")
    return "\n\n".join(parts)
