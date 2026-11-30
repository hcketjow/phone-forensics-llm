import json
import os
from functools import lru_cache

from contact_names import number_key
from gui import analysis

AGENT_ONLY_DOMAINS = ("wiadomosci", "polaczenia", "miejsca", "aktywnosc", "urzadzenie")
OWN_NUMBER, OWN_PROFILE, LID = "numer własny", "profil własny", "WhatsApp LID"
MEDIA_TABLES = ("image_analysis", "transcriptions", "photos", "voices", "media")


def ready(db_path):
    with analysis.open_ro(db_path) as db:
        return all(analysis.has_table(db, f"dane_{domain}") for domain in ("wiadomosci", "media", "miejsca", "konta"))


def read(db_path, domain, where="1", agent_only=None):
    agent_only = domain in AGENT_ONLY_DOMAINS if agent_only is None else agent_only
    limit = "" if agent_only else " AND metoda NOT IN ('agent', 'agent (tekst)')"
    with analysis.open_ro(db_path) as db:
        return [dict(row) for row in db.execute(f"SELECT * FROM dane_{domain} WHERE duplikat_id IS NULL AND ({where}){limit} ORDER BY id")]


def detail(row, column):
    details = json.loads(row["szczegoly"] or "{}")
    return next((entry[column] for table in MEDIA_TABLES for entry in details.get(table, ()) if entry.get(column) not in (None, "")), None)


@lru_cache(maxsize=64)
def lids_at(db_path, modified):
    return {row["login"].split("@")[0]: number_key(row["telefon"]) for row in read(db_path, "osoby", f"rodzaj = '{LID}'")}


def lids(db_path):
    return lids_at(db_path, os.path.getmtime(db_path))


def messages(db_path):
    return [{"time_utc": row["time_utc"], "direction": row["kierunek"], "contact": row["kontakt"], "contact_name": row["nazwa_kontaktu"], "body": row["tresc"],
             "translated_text": row["tlumaczenie"], "attachment": row["zalacznik"], "duration_s": None} for row in read(db_path, "wiadomosci")]


def calls(db_path):
    return [{"time_utc": row["time_utc"], "direction": row["kierunek"], "contact": row["numer"], "contact_name": row["nazwa_kontaktu"], "body": None,
             "translated_text": None, "attachment": None, "duration_s": row["czas_s"]} for row in read(db_path, "polaczenia")]


def contacts(db_path):
    return [(row["nazwa"], row["telefon"] or row["email"] or row["login"]) for row in read(db_path, "osoby", f"COALESCE(rodzaj, '') != '{LID}'")]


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
            found.append({**row, "time_utc": row["time_utc"] or detail(row, "file_time_utc"), "width": width, "height": height})
    return found


def texts(phones):
    for phone in phones:
        for row in recordings(phone["db_path"]):
            yield {"kind": "nagranie", "phone": phone["name"], "who": row["nazwa"], "time_utc": row["time_utc"], "text": row["tekst"],
                   "translated_text": row["tlumaczenie"], "direction": None}
        for row in images(phone["db_path"]):
            if (row["tekst"] or "").strip():
                yield {"kind": "tekst na obrazie", "phone": phone["name"], "who": row["nazwa"], "time_utc": row["time_utc"], "text": row["tekst"],
                       "translated_text": None, "direction": None}


def span(phones):
    times = sorted(row["time_utc"] for phone in phones for row in [*messages(phone["db_path"]), *calls(phone["db_path"]), *recordings(phone["db_path"])]
                   if row["time_utc"] and "1980" < row["time_utc"][:4] < "2100")
    return (times[0][:10], times[-1][:10]) if times else (None, None)


def count(db_path, domain, where="1"):
    return len(read(db_path, domain, where))
