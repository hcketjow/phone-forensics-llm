import json
import os
from functools import lru_cache

from contact_names import number_key
from databases import table_exists
from enums import AccountKind, LocationTier, PlaceCategory
from gui import analysis

AGENT_ONLY_DOMAINS = ("wiadomosci", "polaczenia", "miejsca", "aktywnosc", "urzadzenie")
OWN_POSITION = {"twoja lokalizacja", "your location", "moja lokalizacja"}
MEDIA_TABLES = ("image_analysis", "transcriptions", "photos", "voices", "media")


def ready(db_path):
    with analysis.open_ro(db_path) as database:
        return all(table_exists(database, f"dane_{domain}") for domain in ("wiadomosci", "media", "miejsca", "konta"))


def ready_phones(phones):
    return [phone for phone in phones if phone.get("db_path") and os.path.exists(phone["db_path"]) and ready(phone["db_path"])]


def read(db_path, domain, where="1", agent_only=None):
    agent_only = domain in AGENT_ONLY_DOMAINS if agent_only is None else agent_only
    limit = "" if agent_only else " AND metoda NOT IN ('agent', 'agent (tekst)')"
    with analysis.open_ro(db_path) as database:
        if not table_exists(database, f"dane_{domain}"):
            return []
        return [dict(row) for row in database.execute(f"SELECT * FROM dane_{domain} WHERE duplikat_id IS NULL AND ({where}){limit} ORDER BY id")]


def detail(row, column, tables=MEDIA_TABLES):
    details = json.loads(row["szczegoly"] or "{}")
    return next((entry[column] for table in tables for entry in details.get(table, ()) if entry.get(column) not in (None, "")), None)


def file_path(row):
    return detail(row, "path", ("image_analysis", "transcriptions")) or row["sciezka"]


def camera_image(image):
    return "/DCIM/Camera/" in (image["sciezka"] or "")


def place_category(row):
    source, place = row["zrodlo"] or "", analysis.strip_pl(row["nazwa"] if row["nazwa"] != row["miejscowosc"] else "").strip()
    if row["wiarygodnosc"] == LocationTier.PHYSICAL:
        return PlaceCategory.DEVICE if row["time_utc"] else PlaceCategory.UNTIMED
    if "cache " in source and "place cache" not in source and place in OWN_POSITION:
        return PlaceCategory.BUFFER
    if "search history" in source:
        return PlaceCategory.SEARCHED
    return PlaceCategory.ROUTE if "route" in source else PlaceCategory.SUGGESTED


@lru_cache(maxsize=64)
def lids_at(db_path, modified):
    return {row["login"].split("@")[0]: number_key(row["telefon"]) for row in read(db_path, "osoby", f"rodzaj = '{AccountKind.LID}'")}


def lids(db_path):
    return lids_at(db_path, os.path.getmtime(db_path))


def messages(db_path):
    return [{"time_utc": row["time_utc"], "direction": row["kierunek"], "contact": row["kontakt"], "contact_name": row["nazwa_kontaktu"], "body": row["tresc"],
             "translated_text": row["tlumaczenie"], "attachment": row["zalacznik"], "duration_s": None,
             "source": row["aplikacja"], "artifact": row["artifact"], "type": row["rodzaj"], "method": row["metoda"],
             **{column: detail(row, column, ("messages",)) for column in ("attachment_in_extraction", "notes", "read_utc")}} for row in read(db_path, "wiadomosci")]


def calls(db_path):
    return [{"time_utc": row["time_utc"], "direction": row["kierunek"], "contact": row["numer"], "contact_name": row["nazwa_kontaktu"], "body": None,
             "translated_text": None, "attachment": None, "duration_s": row["czas_s"],
             "number": row["numer"], "method": row["metoda"]} for row in read(db_path, "polaczenia")]


def contacts(db_path):
    return [(row["nazwa"], row["telefon"] or row["email"] or row["login"]) for row in read(db_path, "osoby", f"COALESCE(rodzaj, '') != '{AccountKind.LID}'")]


def identifiers(db_path, extra_lids=None):
    known, found = {**(extra_lids or {}), **lids(db_path)}, {}

    def add(value, label, kind):
        key = number_key(value, known)
        if not key:
            return
        item = found.setdefault(key, {"labels": set(), "messages": 0, "calls": 0, "contact": False, "raw": set()})
        item["raw"].add(str(value))
        if label:
            item["labels"].add(str(label))
        item[kind] = True if kind == "contact" else item[kind] + 1

    for row in messages(db_path):
        add(row["contact"], row["contact_name"], "messages")
    for row in calls(db_path):
        add(row["contact"], row["contact_name"], "calls")
    for name, value in contacts(db_path):
        add(value, name, "contact")
    return found


def recordings(db_path):
    return [row for row in read(db_path, "media", "metoda LIKE '%whisper%'") if (row["tekst"] or "").strip()]


def images(db_path):
    found = []
    for row in read(db_path, "media", "metoda LIKE '%blip%' OR metoda LIKE '%yolo%' OR metoda LIKE '%ocr%' OR metoda LIKE '%analiza obrazu%'"):
        width, height = detail(row, "img_w"), detail(row, "img_h")
        if width:
            found.append({**row, "taken_utc": row["time_utc"], "time_utc": row["time_utc"] or detail(row, "file_time_utc"), "width": width, "height": height})
    return found


def texts(phones):
    for phone in phones:
        for row in recordings(phone["db_path"]):
            yield {"kind": "nagranie", "phone": phone["name"], "who": row["nazwa"], "time_utc": row["time_utc"], "text": row["tekst"],
                   "translated_text": row["tlumaczenie"], "direction": None, "artifact": row["artifact"], "source": row["aplikacja"]}
        for row in images(phone["db_path"]):
            if (row["tekst"] or "").strip():
                yield {"kind": "tekst na obrazie", "phone": phone["name"], "who": row["nazwa"], "time_utc": row["time_utc"], "text": row["tekst"],
                       "translated_text": None, "direction": None, "artifact": row["artifact"], "source": row["aplikacja"]}


def span(phones):
    times = sorted(row["time_utc"] for phone in phones for row in [*messages(phone["db_path"]), *calls(phone["db_path"]), *recordings(phone["db_path"])]
                   if row["time_utc"] and "1980" < row["time_utc"][:4] < "2100")
    return (times[0][:10], times[-1][:10]) if times else (None, None)


def count(db_path, domain, where="1"):
    return len(read(db_path, domain, where))
