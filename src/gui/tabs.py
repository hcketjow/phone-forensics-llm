import json
import os
import re

from contact_names import number_key
from enums import AccountKind, Direction, Method, PlaceCategory, Reliability
from geo import haversine_km
from gui import analysis, records
from gui.periods import in_period
from gui.timeframe import phone_frame

APP_NAMES = {"com.whatsapp": "WhatsApp", "com.samsung.android.messaging": "SMS", "com.android.providers.telephony": "SMS",
             "com.samsung.android.providers.contacts": "SMS"}
RELIABILITY = {PlaceCategory.DEVICE: Reliability.HIGH, PlaceCategory.UNTIMED: Reliability.HIGH, PlaceCategory.BUFFER: Reliability.LOW,
               PlaceCategory.SEARCHED: Reliability.MEDIUM, PlaceCategory.ROUTE: Reliability.LOW, PlaceCategory.SUGGESTED: Reliability.LOW}
RELIABILITY_RANK = {Reliability.HIGH: 0, Reliability.MEDIUM: 1, Reliability.LOW: 2}
KIND = {PlaceCategory.DEVICE: "pozycja urządzenia", PlaceCategory.UNTIMED: "pozycja urządzenia bez czasu", PlaceCategory.BUFFER: "bufor Map (czas zapisu pliku)",
        PlaceCategory.SEARCHED: "wyszukane w Mapach", PlaceCategory.ROUTE: "cel trasy", PlaceCategory.SUGGESTED: "inne dane Map"}
FILE_COLUMNS = ("path", "exported_path", "path_in_extraction")


def local_times(db_path, rows, *columns):
    frame = phone_frame(db_path)
    for row in rows:
        row["time"] = frame.text(row["time_utc"]) if row.get("time_utc") else None
        for column in columns:
            row[column] = frame.text(row[column]) if row.get(column) else None
    return rows


def overview(db_path):
    messages = records.messages(db_path)
    times = sorted(row["time_utc"] for row in local_times(db_path, messages) if row["time_utc"])
    return {"messages": len(messages), "calls": len(records.calls(db_path)), "persons": len(persons(db_path)), "locations": len(locations(db_path)),
            "transcriptions": len(recordings(db_path)), "images": len(images(db_path)),
            "messages_range": [times[0], times[-1]] if times else [None, None]}


def app_name(row):
    return APP_NAMES.get(row["source"], row["source"] or "")


def contact_id(contact, lids):
    return number_key(contact, lids) or contact or ""


def conversations(db_path):
    lids, found = records.lids(db_path), {}
    rows = local_times(db_path, records.messages(db_path))
    for row in sorted(rows, key=lambda message: message["time_utc"] or ""):
        key = (app_name(row), contact_id(row["contact"], lids))
        item = found.setdefault(key, {"source": key[0], "contact": row["contact"] or "", "name": None, "count": 0, "first": row["time"], "last": None, "preview": ""})
        item["count"] += 1
        item["name"] = item["name"] or row["contact_name"]
        item["last"] = row["time"] or item["last"]
        text = row["body"] or (f"[{row['type']}]" if row["type"] and row["type"] != "text" else "")
        if text:
            item["preview"] = ("→ " if row["direction"] == Direction.SENT else "") + text[:90]
    return sorted(found.values(), key=lambda conversation: conversation["last"] or "", reverse=True)


def messages(db_path, source, contact):
    lids = records.lids(db_path)
    wanted = (source, contact_id(contact, lids))
    voices = {row["nazwa"]: row for row in records.recordings(db_path)}
    found = [row for row in records.messages(db_path) if (app_name(row), contact_id(row["contact"], lids)) == wanted]
    for row in found:
        voice = voices.get(os.path.basename(row["attachment"] or row["attachment_in_extraction"] or ""))
        if voice:
            row["transcription"], row["transcription_translated"] = voice["tekst"], voice["tlumaczenie"]
    return local_times(db_path, sorted(found, key=lambda row: row["time_utc"] or ""), "read_utc")


def calls(db_path):
    return local_times(db_path, sorted(records.calls(db_path), key=lambda row: row["time_utc"] or "", reverse=True))


def persons(db_path):
    grouped = {}
    for row in records.read(db_path, "osoby", f"COALESCE(rodzaj, '') != '{AccountKind.LID}'", agent_only=True):
        key = (analysis.strip_pl(row["nazwa"]).strip(), number_key(row["telefon"]) or row["telefon"], (row["email"] or "").lower(), row["login"])
        item = grouped.setdefault(key, {"name": row["nazwa"], "phone": row["telefon"], "email": row["email"], "handle": row["login"], "reliability": None,
                                        "sources": set(), "methods": set()})
        if item["reliability"] is None or RELIABILITY_RANK.get(row["wiarygodnosc"], 3) < RELIABILITY_RANK[item["reliability"]]:
            item["reliability"] = row["wiarygodnosc"] or item["reliability"]
        item["sources"].add(row["zrodlo"] or row["aplikacja"] or row["artifact"] or "")
        item["methods"].update(row["metoda"].split("+"))
    found = [{**person, "sources": sorted(person["sources"]), "methods": ", ".join(sorted(person["methods"]))} for person in grouped.values()]
    return sorted(found, key=lambda person: (-len(person["sources"]), person["name"] or person["phone"] or person["handle"] or ""))


def agent_detail(row, column):
    return records.detail(row, column, ("agent_lokalizacje",))


def locations(db_path):
    found = []
    for row in records.read(db_path, "miejsca", "COALESCE(wiarygodnosc, '') != 'szum dekodera'"):
        mention = row["metoda"] in (Method.AGENT, Method.AGENT_TEXT)
        category = None if mention else records.place_category(row)
        chosen = agent_detail(row, "category") or agent_detail(row, "reason")
        if category == PlaceCategory.SUGGESTED and not chosen:
            continue
        if category is None:
            kind = "wzmianka w tekście" if row["metoda"] == Method.AGENT_TEXT else "tabela aplikacji"
            reliability = row["wiarygodnosc"]
        else:
            kind, reliability = KIND[category], RELIABILITY[category]
        found.append({"time_utc": row["time_utc"], "latitude": row["latitude"], "longitude": row["longitude"], "place": row["nazwa"], "address": row["adres"],
                      "reliability": reliability, "found_by": kind,
                      "quote": agent_detail(row, "quote"), "reason": agent_detail(row, "reason"), "source": row["zrodlo"], "artifact": row["artifact"]})
    found.sort(key=lambda row: (RELIABILITY_RANK.get(row["reliability"], 3), row["time_utc"] is None, row["time_utc"] or ""))
    return local_times(db_path, found)


def recordings(db_path):
    media = ("transcriptions",)
    found = [{"time_utc": row["time_utc"], "app": row["aplikacja"], "name": row["nazwa"], "language": records.detail(row, "language", media), "text": row["tekst"],
              "translated_text": row["tlumaczenie"], "duration_s": records.detail(row, "duration_s", media), "path": records.file_path(row),
              "error": records.detail(row, "error", media)} for row in records.read(db_path, "media", "metoda LIKE '%whisper%'")]
    return local_times(db_path, sorted(found, key=lambda row: row["time_utc"] or ""))


def images(db_path):
    found = [{"time_utc": row["time_utc"], "taken_utc": row["taken_utc"], "app": row["aplikacja"], "name": row["nazwa"], "path": records.file_path(row),
              "width": row["width"], "height": row["height"], "description": row["opis"], "translated_text": row["tlumaczenie"], "labels": row["obiekty"],
              "ocr_text": row["tekst"] or ("" if records.detail(row, "ocr_model") else None), "latitude": row["latitude"], "longitude": row["longitude"]}
             for row in records.images(db_path)]
    return local_times(db_path, sorted(found, key=lambda row: row["time_utc"] or ""))


def traces(db_path, owner):
    found = []
    for row in records.read(db_path, "schowek"):
        found.append({"time_utc": row["time_utc"], "kind": "schowek", "who": None, "text": row["tresc"] or f"[{row['rodzaj'] or 'bez tekstu'}]", "source": row["pakiet"]})
    for row in records.read(db_path, "zmiany"):
        found.append({"time_utc": row["time_utc"], "kind": f"{row['zdarzenie']} wiadomości", "who": owner if row["kierunek"] == Direction.SENT else row["nazwa_kontaktu"] or row["kontakt"],
                      "text": row["tresc"] or "[treść usunięta]", "source": "WhatsApp"})
    for row in records.read(db_path, "reakcje"):
        found.append({"time_utc": row["time_utc"], "kind": "reakcja", "who": owner if row["kierunek"] == Direction.SENT else row["nazwa_kontaktu"] or row["kontakt"],
                      "text": f"{row['reakcja'] or 'cofnięta'} na: {row['tresc'] or ''}", "source": "WhatsApp"})
    for row in records.read(db_path, "poczta"):
        found.append({"time_utc": row["time_utc"], "kind": "poczta", "who": row["nadawca"], "text": f"{row['temat'] or ''} – {analysis.clip(row['tresc'], 300)}", "source": f"Gmail, {row['konto']}"})
    for row in records.read(db_path, "przegladanie", "rodzaj = 'wyszukiwanie' AND fraza IS NOT NULL"):
        found.append({"time_utc": row["time_utc"], "kind": "wyszukiwanie", "who": None, "text": row["fraza"], "source": row["aplikacja"]})
    return local_times(db_path, sorted(found, key=lambda row: row["time_utc"] or "", reverse=True))


def listed_file(db_path, path):
    quoted = json.dumps(path, ensure_ascii=False)
    with analysis.open_ro(db_path) as database:
        if database.execute("SELECT 1 FROM dane_media WHERE sciezka = ? LIMIT 1", (path,)).fetchone():
            return True
        rows = database.execute("SELECT szczegoly FROM dane_media WHERE instr(szczegoly, ?)", (quoted,)).fetchall()
    return any(entry.get(column) == path for row in rows for entries in json.loads(row[0]).values() for entry in entries for column in FILE_COLUMNS)


def normalized_place(text):
    return re.sub(r"[^\w]+", " ", str(text or "").casefold()).strip()


def shared_identifiers(phones):
    lids = {}
    for phone in phones:
        lids.update(records.lids(phone["db_path"]))
    found = {phone["id"]: records.identifiers(phone["db_path"], lids) for phone in phones}
    names = {phone["id"]: phone["name"] for phone in phones}
    shared = []
    for key in set().union(*found.values()):
        present = {phone_id: known[key] for phone_id, known in found.items() if key in known}
        if len(present) < 2:
            continue
        shared.append({"key": key, "labels": sorted(set().union(*[info["labels"] for info in present.values()]))[:5],
                       "raw": sorted(set().union(*[info["raw"] for info in present.values()]))[:4],
                       "phones": [{"phone_id": phone_id, "phone": names[phone_id], "messages": info["messages"], "calls": info["calls"],
                                   "in_contacts": info["contact"]} for phone_id, info in present.items()],
                       "score": sum(info["messages"] + info["calls"] * 3 for info in present.values())})
    return sorted(shared, key=lambda entry: (-len(entry["phones"]), -entry["score"]))


def shared_places(phones):
    points = {phone["id"]: locations(phone["db_path"]) for phone in phones}
    names = {phone["id"]: phone["name"] for phone in phones}
    found, seen, ids = [], set(), list(points)
    for index, phone_a in enumerate(ids):
        for phone_b in ids[index + 1:]:
            for point_a in points[phone_a]:
                for point_b in points[phone_b]:
                    located = point_a["latitude"] is not None and point_b["latitude"] is not None
                    distance = haversine_km(point_a["latitude"], point_a["longitude"], point_b["latitude"], point_b["longitude"]) if located else None
                    distance_km = round(distance, 2) if distance is not None and distance <= 1 else None
                    close = distance_km is not None
                    same_name = normalized_place(point_a["place"]) not in records.OWN_POSITION | {""} and normalized_place(point_a["place"]) == normalized_place(point_b["place"])
                    key = (phone_a, phone_b, normalized_place(point_a["place"]) or round(point_a["latitude"] or 0, 3),
                           normalized_place(point_b["place"]) or round(point_b["latitude"] or 0, 3))
                    if not (same_name or close) or key in seen:
                        continue
                    seen.add(key)
                    found.append({"phone_a": names[phone_a], "phone_b": names[phone_b], "point_a": point_a, "point_b": point_b, "same_name": same_name,
                                  "distance_km": distance_km})
    return sorted(found, key=lambda entry: (not entry["same_name"], entry["distance_km"] if entry["distance_km"] is not None else 99))


def links(phones):
    ready = records.ready_phones(phones)
    return {"shared_identifiers": shared_identifiers(ready)[:200] if ready else [], "shared_places": shared_places(ready)[:200],
            "phones": [{"id": phone["id"], "name": phone["name"], "relation": phone.get("relation_label")} for phone in phones]}


def text_items(phone, period=None):
    items = [{"phone": phone["name"], "kind": "wiadomość", "time_utc": row["time_utc"], "who": row["contact_name"] or row["contact"], "direction": row["direction"],
              "text": row["body"], "translated_text": row["translated_text"], "source": row["source"], "artifact": row["artifact"]}
             for row in records.messages(phone["db_path"]) if (row["body"] or "").strip()]
    return [item for item in items + list(records.texts([phone])) if in_period(item.get("time_utc"), period)]


def case_range(phones):
    first, last = records.span(records.ready_phones(phones))
    return {"first": first, "last": last}
