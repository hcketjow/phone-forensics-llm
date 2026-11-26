import math
import os
import re
import sqlite3
from pathlib import Path

from gui.periods import in_period
from ollama_env import estimate_tokens

MAX_ROWS = 20000


def open_ro(db_path):
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    db.text_factory = lambda raw: raw.decode("utf-8", "replace")
    return db


def has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
                      (name,)).fetchone() is not None


def columns(db, table):
    return {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}


def col(db, table, name, fallback="NULL"):
    return name if name in columns(db, table) else f"{fallback} AS {name}"


def number_key(text):
    digits = re.sub(r"\D", "", str(text or "").split("@")[0])
    return digits[-9:] if 7 <= len(digits) <= 15 else None


def overview(db_path):
    with open_ro(db_path) as db:
        info = {}
        for table in ("messages", "calls", "contacts", "agent_osoby", "agent_lokalizacje", "transcriptions", "photos"):
            info[table] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] if has_table(db, table) else 0
        if has_table(db, "messages"):
            first, last = db.execute("SELECT MIN(time_utc), MAX(time_utc) FROM messages").fetchone()
            info["messages_range"] = [first, last]
        return info


def conversations(db_path):
    with open_ro(db_path) as db:
        if not has_table(db, "messages"):
            return []
        translated = col(db, "messages", "translated_text")
        result = {}
        for row in db.execute(f"""SELECT source, COALESCE(contact, '') AS contact, contact_name, time_utc, body,
                                       {translated}, type, direction FROM messages ORDER BY time_utc LIMIT ?""",
                            (MAX_ROWS,)):
            key = (row["source"] or "", row["contact"])
            item = result.setdefault(key, {"source": key[0], "contact": key[1], "name": None, "count": 0,
                                           "first": row["time_utc"], "last": None, "preview": ""})
            item["count"] += 1
            item["name"] = item["name"] or row["contact_name"]
            item["last"] = row["time_utc"] or item["last"]
            text = row["body"] or (f"[{row['type']}]" if row["type"] and row["type"] != "text" else "")
            if text:
                item["preview"] = ("→ " if row["direction"] == "sent" else "") + text[:90]
        return sorted(result.values(), key=lambda conversation: conversation["last"] or "", reverse=True)


def transcription_by_name(db):
    if not has_table(db, "transcriptions"):
        return {}
    translated = col(db, "transcriptions", "translated_text")
    return {row["name"]: (row["text"], row["translated_text"])
            for row in db.execute(f"SELECT name, text, {translated} FROM transcriptions WHERE text IS NOT NULL")}


def messages(db_path, source, contact):
    with open_ro(db_path) as db:
        if not has_table(db, "messages"):
            return []
        translated = col(db, "messages", "translated_text")
        attachment_local = col(db, "messages", "attachment_in_extraction")
        voices = transcription_by_name(db)
        found = []
        for row in db.execute(f"""SELECT time_utc, direction, contact_name, body, {translated}, type, attachment,
                                       {attachment_local}, notes, delivered_utc, read_utc, artifact
                                FROM messages WHERE COALESCE(source, '') = ? AND COALESCE(contact, '') = ?
                                ORDER BY time_utc, rowid LIMIT ?""", (source, contact, MAX_ROWS)):
            item = dict(row)
            name = os.path.basename(row["attachment"] or row["attachment_in_extraction"] or "")
            if name in voices:
                item["transcription"], item["transcription_translated"] = voices[name]
            found.append(item)
        return found


def calls(db_path):
    with open_ro(db_path) as db:
        if not has_table(db, "calls"):
            return []
        return [dict(row) for row in db.execute(
            "SELECT time_utc, direction, number, contact_name, duration_s, source, artifact FROM calls "
            "ORDER BY time_utc DESC LIMIT ?", (MAX_ROWS,))]


def persons(db_path):
    with open_ro(db_path) as db:
        if has_table(db, "agent_osoby"):
            grouped = {}
            for row in db.execute("SELECT name, phone, email, handle, reliability, source, found_by, quote "
                                "FROM agent_osoby LIMIT ?", (MAX_ROWS,)):
                key = (row["name"], row["phone"], row["email"], row["handle"])
                item = grouped.setdefault(key, {"name": row["name"], "phone": row["phone"], "email": row["email"],
                                                "handle": row["handle"], "reliability": row["reliability"],
                                                "sources": set(), "quote": row["quote"]})
                item["sources"].add(row["source"])
            result = [{**person, "sources": sorted(person["sources"])} for person in grouped.values()]
            return sorted(result, key=lambda person: (-len(person["sources"]), person["name"] or person["phone"] or person["handle"] or ""))
        if has_table(db, "contacts"):
            return [{"name": row["name"], "phone": row["value"] if row["type"] == "phone" else None,
                     "email": row["value"] if row["type"] == "email" else None, "handle": None,
                     "reliability": None, "sources": [row["source"]], "quote": None}
                    for row in db.execute("SELECT name, value, type, source FROM contacts LIMIT ?", (MAX_ROWS,))]
        return []


def locations(db_path):
    with open_ro(db_path) as db:
        if has_table(db, "agent_lokalizacje"):
            return [dict(row) for row in db.execute(
                """SELECT time_utc, latitude, longitude, place, address, reliability, found_by, category, reason,
                          quote, source, artifact FROM agent_lokalizacje
                   ORDER BY CASE reliability WHEN 'wysoka' THEN 0 WHEN 'średnia' THEN 1 ELSE 2 END,
                            time_utc IS NULL, time_utc LIMIT ?""", (MAX_ROWS,))]
        if has_table(db, "locations"):
            return [dict(row) for row in db.execute(
                "SELECT time_utc, latitude, longitude, place, NULL AS address, reliability, 'locations' AS found_by, "
                "source AS category, NULL AS reason, NULL AS quote, source, artifact FROM locations "
                "WHERE reliability IN ('fizyczna', 'aktywność użytkownika') LIMIT ?", (MAX_ROWS,))]
        return []


def recordings(db_path):
    with open_ro(db_path) as db:
        if not has_table(db, "transcriptions"):
            return []
        translated = col(db, "transcriptions", "translated_text")
        return [dict(row) for row in db.execute(
            f"""SELECT file_time_utc AS time_utc, app, name, language, text, {translated}, duration_s, path, error
                FROM transcriptions ORDER BY file_time_utc""")]


def images(db_path):
    with open_ro(db_path) as db:
        if not has_table(db, "image_analysis"):
            return []
        fields = [col(db, "image_analysis", name) for name in ("translated_text", "ocr_text", "labels", "error")]
        gps = ("photo.latitude, photo.longitude" if has_table(db, "photos")
               else "NULL AS latitude, NULL AS longitude")
        join = "LEFT JOIN photos photo ON photo.artifact = image.artifact" if has_table(db, "photos") else ""
        return [dict(row) for row in db.execute(
            f"""SELECT COALESCE(image.taken_utc, image.file_time_utc) AS time_utc, image.taken_utc, image.app, image.name,
                       image.path, image.img_w AS width, image.img_h AS height, image.description,
                       {", ".join("image." + field if " AS " not in field else field for field in fields)}, {gps}
                FROM image_analysis image {join} WHERE image.img_w IS NOT NULL
                GROUP BY image.rowid ORDER BY time_utc""")]


LISTED_FILE_COLUMNS = (("image_analysis", "path"), ("photos", "path"), ("photos", "exported_path"),
                       ("transcriptions", "path"), ("media", "path_in_extraction"))


def listed_file(db_path, path):
    with open_ro(db_path) as db:
        for table, column in LISTED_FILE_COLUMNS:
            if has_table(db, table) and column in columns(db, table) and \
                    db.execute(f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (path,)).fetchone():
                return True
    return False


def image_text(row):
    description = row.get("translated_text") or row.get("description") or row.get("text")
    parts = [f"opis: {description}" if description else "",
             f"obiekty: {row['labels']}" if row.get("labels") else "",
             f"tekst na obrazie: {row['ocr_text']}" if row.get("ocr_text") else ""]
    return "; ".join(part for part in parts if part)


def haversine_km(lat1, lon1, lat2, lon2):
    first_latitude, second_latitude = math.radians(lat1), math.radians(lat2)
    haversine_term = (math.sin((second_latitude - first_latitude) / 2) ** 2
         + math.cos(first_latitude) * math.cos(second_latitude) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(haversine_term))


def identifiers(db_path):
    found = {}

    def add(key_source, label, kind):
        key = number_key(key_source)
        if not key:
            return
        item = found.setdefault(key, {"labels": set(), "messages": 0, "calls": 0, "contact": False, "raw": set()})
        item["raw"].add(str(key_source))
        if label:
            item["labels"].add(str(label))
        if kind == "message":
            item["messages"] += 1
        elif kind == "call":
            item["calls"] += 1
        else:
            item["contact"] = True

    with open_ro(db_path) as db:
        if has_table(db, "messages"):
            for row in db.execute("SELECT contact, contact_name FROM messages LIMIT ?", (MAX_ROWS,)):
                add(row[0], row[1], "message")
        if has_table(db, "calls"):
            for row in db.execute("SELECT number, contact_name FROM calls LIMIT ?", (MAX_ROWS,)):
                add(row[0], row[1], "call")
        if has_table(db, "contacts"):
            for row in db.execute("SELECT value, name FROM contacts LIMIT ?", (MAX_ROWS,)):
                add(row[0], row[1], "contact")
        if has_table(db, "agent_osoby"):
            for row in db.execute("SELECT phone, handle, name FROM agent_osoby LIMIT ?", (MAX_ROWS,)):
                add(row[0] or row[1], row[2], "contact")
    return found


def place_points(db_path):
    with open_ro(db_path) as db:
        if not has_table(db, "agent_lokalizacje"):
            return []
        return [dict(row) for row in db.execute(
            "SELECT time_utc, latitude, longitude, place, reliability, source FROM agent_lokalizacje")]


def normalized_place(text):
    return re.sub(r"[^\w]+", " ", str(text or "").casefold()).strip()


def links(phones):
    ready = [phone for phone in phones if phone.get("db_path") and os.path.exists(phone["db_path"])]
    ids = {phone["id"]: identifiers(phone["db_path"]) for phone in ready}
    names = {phone["id"]: phone["name"] for phone in ready}
    shared = []
    all_keys = set().union(*[set(found) for found in ids.values()]) if ids else set()
    for key in all_keys:
        present = {pid: ids[pid][key] for pid in ids if key in ids[pid]}
        if len(present) < 2:
            continue
        shared.append({
            "key": key,
            "labels": sorted(set().union(*[found["labels"] for found in present.values()]))[:5],
            "raw": sorted(set().union(*[found["raw"] for found in present.values()]))[:4],
            "phones": [{"phone_id": pid, "phone": names[pid], "messages": found["messages"], "calls": found["calls"],
                        "in_contacts": found["contact"]} for pid, found in present.items()],
            "score": sum(found["messages"] + found["calls"] * 3 for found in present.values()),
        })
    shared.sort(key=lambda entry: (-len(entry["phones"]), -entry["score"]))

    points = {phone["id"]: place_points(phone["db_path"]) for phone in ready}
    places, seen = [], set()
    pids = list(points)
    for index, phone_a in enumerate(pids):
        for phone_b in pids[index + 1:]:
            for point_a in points[phone_a]:
                for point_b in points[phone_b]:
                    same_name = (point_a["place"] and normalized_place(point_a["place"]) == normalized_place(point_b["place"]))
                    close = (point_a["latitude"] is not None and point_b["latitude"] is not None
                             and haversine_km(point_a["latitude"], point_a["longitude"], point_b["latitude"], point_b["longitude"]) <= 1)
                    if not (same_name or close):
                        continue
                    key = (phone_a, phone_b, normalized_place(point_a["place"]) or round(point_a["latitude"] or 0, 3),
                           normalized_place(point_b["place"]) or round(point_b["latitude"] or 0, 3))
                    if key in seen:
                        continue
                    seen.add(key)
                    distance = (round(haversine_km(point_a["latitude"], point_a["longitude"], point_b["latitude"], point_b["longitude"]), 2)
                                if close else None)
                    places.append({"phone_a": names[phone_a], "phone_b": names[phone_b], "point_a": point_a, "point_b": point_b,
                                   "same_name": bool(same_name), "distance_km": distance})
    places.sort(key=lambda entry: (not entry["same_name"], entry["distance_km"] if entry["distance_km"] is not None else 99))
    return {"shared_identifiers": shared[:200], "shared_places": places[:200],
            "phones": [{"id": phone["id"], "name": phone["name"], "relation": phone.get("relation_label")} for phone in phones]}


STOPWORDS = set("""czy jest jaki jaka jakie które który która tego temu oraz albo jest są było była były będzie
mieć miał miała mają może mogą tylko także żeby jeśli gdzie kiedy dlaczego który telefon telefony telefonu
telefonów sprawa sprawy sprawie powiązania powiązanie powiązane między między wszystkie wszystko jakieś
proszę powiedz opisz pokaż what where when which phone phones with have does about there this that from""".split())


PL_LETTERS = str.maketrans("ąćęłńóśźż", "acelnoszz")


def strip_pl(text):
    return str(text or "").casefold().translate(PL_LETTERS)


STOPWORDS_ASCII = {strip_pl(word) for word in STOPWORDS}


def keywords(question):
    words = re.findall(r"[^\W\d_]{4,}", strip_pl(question))
    stems = []
    for word in words:
        if word in STOPWORDS or word in STOPWORDS_ASCII:
            continue
        stem = word[:max(4, min(7, len(word) - 2))]
        if stem not in stems:
            stems.append(stem)
    numbers = [number for number in (number_key(candidate) for candidate in re.findall(r"[\d+][\d\s\-]{6,}", question)) if number]
    return stems[:12], numbers


def snippets(phones, question, limit=20, period=None):
    stems, numbers = keywords(question)
    if not stems and not numbers:
        return []
    found = []
    for phone in phones:
        if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
            continue
        with open_ro(phone["db_path"]) as db:
            sources = []
            if has_table(db, "messages"):
                translated = col(db, "messages", "translated_text")
                sources.append(("wiadomość", f"""SELECT time_utc, COALESCE(contact_name, contact) AS who,
                    direction, body AS text, {translated}, source, artifact FROM messages LIMIT {MAX_ROWS}"""))
            if has_table(db, "transcriptions"):
                translated = col(db, "transcriptions", "translated_text")
                sources.append(("nagranie", f"""SELECT file_time_utc AS time_utc, name AS who, NULL AS direction,
                    text, {translated}, app AS source, artifact FROM transcriptions"""))
            if has_table(db, "calls"):
                sources.append(("połączenie", """SELECT time_utc, COALESCE(contact_name, number) AS who, direction,
                    number || ' (' || COALESCE(duration_s, 0) || ' s)' AS text, NULL AS translated_text, source,
                    artifact FROM calls"""))
            if has_table(db, "image_analysis"):
                fields = ", ".join(col(db, "image_analysis", name) for name in ("translated_text", "ocr_text", "labels"))
                sources.append(("obraz", f"""SELECT COALESCE(taken_utc, file_time_utc) AS time_utc, name AS who,
                    NULL AS direction, description AS text, {fields}, app AS source, artifact FROM image_analysis"""))
            for kind, query in sources:
                for row in db.execute(query):
                    if kind == "obraz":
                        row = {**dict(row), "text": image_text(dict(row)), "translated_text": None}
                    haystack = strip_pl(" ".join(str(value) for value in (row["text"], row["translated_text"], row["who"]) if value))
                    score = sum(stem in haystack for stem in stems)
                    if numbers:
                        digits = re.sub(r"\D", "", haystack)
                        score += sum(2 for number in numbers if number in digits)
                    if score and in_period(row["time_utc"], period):
                        found.append((score, {"phone": phone["name"], "kind": kind, **dict(row)}))
    found.sort(key=lambda entry: (-entry[0], entry[1]["time_utc"] or ""))
    return [item for _, item in found[:limit]]


def text_items(phones, period=None):
    items = []
    for phone in phones:
        if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
            continue
        with open_ro(phone["db_path"]) as db:
            if has_table(db, "messages"):
                translated = col(db, "messages", "translated_text")
                for row in db.execute(f"""SELECT time_utc, COALESCE(contact_name, contact) AS who, direction,
                        body AS text, {translated}, source, artifact FROM messages
                        WHERE body IS NOT NULL AND TRIM(body) != '' ORDER BY time_utc LIMIT {MAX_ROWS}"""):
                    items.append({"phone": phone["name"], "kind": "wiadomość", **dict(row)})
            if has_table(db, "transcriptions"):
                translated = col(db, "transcriptions", "translated_text")
                for row in db.execute(f"""SELECT file_time_utc AS time_utc, name AS who, NULL AS direction, text,
                        {translated}, app AS source, artifact FROM transcriptions
                        WHERE text IS NOT NULL AND TRIM(text) != ''"""):
                    items.append({"phone": phone["name"], "kind": "nagranie", **dict(row)})
            if has_table(db, "image_analysis") and "ocr_text" in columns(db, "image_analysis"):
                for row in db.execute("""SELECT COALESCE(taken_utc, file_time_utc) AS time_utc, name AS who,
                        NULL AS direction, ocr_text AS text, NULL AS translated_text, app AS source, artifact
                        FROM image_analysis WHERE ocr_text IS NOT NULL AND TRIM(ocr_text) != ''"""):
                    items.append({"phone": phone["name"], "kind": "tekst na obrazie", **dict(row)})
    return [item for item in items if in_period(item.get("time_utc"), period)]


def case_range(phones):
    times = []
    for phone in phones:
        if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
            continue
        with open_ro(phone["db_path"]) as db:
            for table, column in (("messages", "time_utc"), ("calls", "time_utc"), ("transcriptions", "file_time_utc")):
                if has_table(db, table):
                    times += [timestamp for timestamp in db.execute(f"SELECT MIN({column}), MAX({column}) FROM {table}").fetchone() if timestamp]
    times = [timestamp for timestamp in times if timestamp[:4].isdigit() and "1980" < timestamp[:4] < "2100"]
    return {"first": min(times)[:10] if times else None, "last": max(times)[:10] if times else None}


DIRECTIONS = {"sent": "wysłana do", "received": "od", "outgoing": "wychodzące do", "incoming": "przychodzące od"}


INDEX_TABLE = "agent_indeks"
DOMAIN_LABELS = {"lokalizacje": "miejsce", "osoby": "osoba", "konta": "konto", "wiadomosci": "wiadomość",
                 "polaczenia": "połączenie", "przegladanie": "internet", "aktywnosc": "aplikacja",
                 "urzadzenie": "urządzenie", "kalendarz": "kalendarz", "media": "plik"}


def index_query(question):
    stems, numbers = keywords(question)
    terms = [f'"{stem}"*' for stem in stems] + [f'"{number[-9:]}"' for number in numbers]
    return " OR ".join(terms)


def index_hits(phones, question, period=None, limit=30):
    query = index_query(question)
    if not query:
        return []
    found = []
    for phone in phones:
        if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
            continue
        with open_ro(phone["db_path"]) as db:
            if not has_table(db, INDEX_TABLE):
                continue
            try:
                rows = db.execute(f"SELECT domain, time_utc, text, bm25({INDEX_TABLE}) AS score FROM {INDEX_TABLE} "
                                  f"WHERE {INDEX_TABLE} MATCH ? ORDER BY score LIMIT ?", (query, limit * 4)).fetchall()
            except sqlite3.OperationalError:
                continue
        for row in rows:
            if period and row["time_utc"] and not in_period(row["time_utc"], period):
                continue
            found.append({"phone": phone["name"], "domain": row["domain"], "time_utc": row["time_utc"],
                          "text": row["text"], "score": row["score"]})
    found.sort(key=lambda entry: entry["score"])
    return found[:limit]


def agent_summary(db_path, limit=8):
    with open_ro(db_path) as db:
        identities = (db.execute("SELECT label, phones, emails, messages, calls, first_utc, last_utc FROM agent_tozsamosci "
                                 "ORDER BY COALESCE(messages, 0) + 3 * COALESCE(calls, 0) DESC, records DESC LIMIT ?",
                                 (limit,)).fetchall() if has_table(db, "agent_tozsamosci") else [])
        places = (db.execute("SELECT label, latitude, longitude, records, days, first_utc, last_utc, reliability "
                             "FROM agent_miejsca ORDER BY records DESC LIMIT ?", (limit,)).fetchall()
                  if has_table(db, "agent_miejsca") else [])
    return [dict(row) for row in identities], [dict(row) for row in places]


def format_item(item, limit=260):
    text = item.get("text") or ""
    if item.get("translated_text") and item["translated_text"] != text:
        text = f"{text} [tłumaczenie: {item['translated_text']}]"
    direction = DIRECTIONS.get(item.get("direction") or "", "")
    return (f"[{item['phone']} | {item.get('time_utc') or 'bez czasu'} | {item['kind']} {direction} {item.get('who') or ''}] "
            f"{clip(text, limit)}")


def clip(text, limit):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def chat_context(case, phones, question, screened=None, screened_total=None, budget_tokens=5000,
                 screened_method=None, extra_sections=(), period=None, period_note=None):
    parts, used, skipped = [], 0, 0

    def add(line, force=False):
        nonlocal used, skipped
        tokens = estimate_tokens(line)
        if not force and used + tokens > budget_tokens:
            skipped += 1
            return False
        parts.append(line)
        used += tokens
        return True

    add(f"SPRAWA: {case['name']}", True)
    add(f"Opis: {clip(case.get('description') or '(brak)', 600)}", True)
    add("TELEFONY W SPRAWIE:", True)
    for phone in phones:
        line = f"- {phone['name']}: {phone['relation_label']}"
        if phone.get("note"):
            line += f"; notatka śledczego: {clip(phone['note'], 300)}"
        if phone.get("db_path") and os.path.exists(phone["db_path"]):
            summary = overview(phone["db_path"])
            line += (f"; wiadomości {summary['messages']}, połączenia {summary['calls']}, kontakty {summary['contacts']}, "
                     f"osoby (agent) {summary['agent_osoby']}, miejsca (agent) {summary['agent_lokalizacje']}")
            if summary.get("messages_range") and summary["messages_range"][0]:
                line += f"; wiadomości od {summary['messages_range'][0]} do {summary['messages_range'][1]}"
        else:
            line += f"; dane jeszcze nieprzetworzone (status: {phone['status']})"
        add(line, True)

    if period:
        add(f"OKRES ANALIZY: {period[0]} – {period[1]} ({period_note or 'wybrany'}). Przeczytano i dopasowano tylko "
            "wiadomości, nagrania i połączenia z tego okresu; podsumowania (skupiska, tematy, kontakty) obejmują "
            "cały zakres danych.", True)
    shown = set()
    if screened is not None:
        how = screened_method or f"model przejrzał WSZYSTKIE {screened_total} wiadomości i transkrypcji nagrań w sprawie"
        add(f"WYNIK PRZESZUKANIA: {how}; wskazane jako istotne dla pytania ({len(screened)}):", True)
        if not screened:
            add("- żaden tekst nie został wskazany jako istotny", True)
        for entry in screened:
            if add("- " + format_item(entry, 220)):
                shown.add((entry["phone"], entry.get("artifact")))
    hits = index_hits(phones, question, period)
    if hits:
        add("ZNALEZISKA AGENTÓW PASUJĄCE DO PYTANIA (indeks tabel agent_*, dane z całego telefonu):")
        for entry in hits:
            add(f"- [{entry['phone']} | {entry['time_utc'] or 'bez czasu'} | {DOMAIN_LABELS.get(entry['domain'], entry['domain'])}] "
                f"{clip(entry['text'], 240)}")
    found = [snippet for snippet in snippets(phones, question, period=period) if (snippet["phone"], snippet.get("artifact")) not in shown]
    if found:
        add("FRAGMENTY ZAWIERAJĄCE SŁOWA Z PYTANIA:")
        for entry in found[:15]:
            add("- " + format_item(entry, 220))

    link = links(phones)
    add("WSPÓLNE NUMERY / IDENTYFIKATORY MIĘDZY TELEFONAMI (wyliczone automatycznie):")
    shared_ids = link["shared_identifiers"][:15]
    for entry in shared_ids:
        per_phone = "; ".join(f"{phone_info['phone']}: {phone_info['messages']} wiad., {phone_info['calls']} poł."
                              f"{', w kontaktach' if phone_info['in_contacts'] else ''}" for phone_info in entry["phones"])
        add(f"- numer …{entry['key']} ({', '.join(entry['labels']) or 'bez nazwy'}): {per_phone}")
    if not link["shared_identifiers"]:
        add("- brak wspólnych numerów")
    add("WSPÓLNE MIEJSCA MIĘDZY TELEFONAMI:")
    for entry in link["shared_places"][:10]:
        how = "ta sama nazwa" if entry["same_name"] else f"{entry['distance_km']} km od siebie"
        add(f"- {entry['phone_a']}: {entry['point_a']['place'] or 'pozycja'} ({entry['point_a']['time_utc'] or 'bez czasu'}) | "
            f"{entry['phone_b']}: {entry['point_b']['place'] or 'pozycja'} ({entry['point_b']['time_utc'] or 'bez czasu'}) – {how}")
    if not link["shared_places"]:
        add("- brak wspólnych miejsc")

    for title, lines in extra_sections:
        if add(title):
            for line in lines:
                add(line)

    for phone in phones:
        if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
            continue
        identities, places = agent_summary(phone["db_path"])
        if identities:
            add(f"TELEFON {phone['name']} – osoby połączone przez agentów (numer, e-mail, nazwa = jedna osoba):")
            for person in identities:
                add(f"- {person['label']} (tel. {person['phones'] or '-'}; e-mail {person['emails'] or '-'}): "
                    f"{person['messages'] or 0} wiad., {person['calls'] or 0} poł., "
                    f"{(person['first_utc'] or '?')[:10]} – {(person['last_utc'] or '?')[:10]}")
        if places:
            add(f"TELEFON {phone['name']} – miejsca połączone przez agentów (wszystkie źródła):")
            for place in places:
                coords = f" [{place['latitude']:.4f}, {place['longitude']:.4f}]" if place["latitude"] is not None else ""
                add(f"- {place['label']}{coords}: {place['records']} wpisów, {place['days']} dni, "
                    f"{(place['first_utc'] or 'bez czasu')[:16]} – {(place['last_utc'] or '')[:16]}, wiarygodność {place['reliability']}")
    for phone in phones:
        if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
            continue
        add(f"TELEFON {phone['name']} – najczęstsze kontakty:")
        ids = identifiers(phone["db_path"])
        for key, counts in sorted(ids.items(), key=lambda entry: -(entry[1]["messages"] + 3 * entry[1]["calls"]))[:8]:
            add(f"- …{key} ({', '.join(sorted(counts['labels'])[:2]) or 'bez nazwy'}): {counts['messages']} wiad., {counts['calls']} poł.")
    for phone in phones:
        if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
            continue
        add(f"TELEFON {phone['name']} – miejsca:")
        for location in locations(phone["db_path"])[:12]:
            coords = (f" [{location['latitude']:.4f}, {location['longitude']:.4f}]" if location["latitude"] is not None else "")
            add(f"- {location['time_utc'] or 'bez czasu'}: {location['place'] or location['address'] or 'pozycja'}{coords}, "
                f"wiarygodność {location['reliability']}")
    if skipped:
        parts.append(f"[Z braku miejsca w oknie modelu pominięto {skipped} pozycji – to wybór, nie pełne dane.]")
    return "\n".join(parts)
