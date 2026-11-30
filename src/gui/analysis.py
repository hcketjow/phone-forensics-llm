import os
import re
import sqlite3
from functools import lru_cache
from pathlib import Path

from contact_names import lid_numbers, number_key
from geo import haversine_km
from gui.periods import in_period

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


@lru_cache(maxsize=64)
def lid_map_at(db_path, modified):
    with open_ro(db_path) as db:
        return lid_numbers(db)


def lid_map(db_path):
    return lid_map_at(db_path, os.path.getmtime(db_path))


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


def identifiers(db_path, extra_lids=None):
    found = {}
    lids = {**(extra_lids or {}), **lid_map(db_path)}

    def add(key_source, label, kind):
        key = number_key(key_source, lids)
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


INDEX_TABLE = "agent_indeks"


def clip(text, limit):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"
