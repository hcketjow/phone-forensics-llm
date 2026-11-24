"""Odczyt danych telefonów do GUI (bazy data.db z pipeline'u, tylko do odczytu), powiązania między
telefonami w sprawie i kontekst rozmowy z Bielikiem."""
import math
import os
import re
import sqlite3
from pathlib import Path

from ollama_env import estimate_tokens

MAX_ROWS = 20000


def open_ro(db_path):
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    db.text_factory = lambda b: b.decode("utf-8", "replace")
    return db


def has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
                      (name,)).fetchone() is not None


def columns(db, table):
    return {r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}


def col(db, table, name, fallback="NULL"):
    return name if name in columns(db, table) else f"{fallback} AS {name}"


def number_key(text):
    """Klucz numeru do porównań między telefonami: ostatnie 9 cyfr części przed '@'
    ('+48 601 234 567', '48601234567@s.whatsapp.net' -> '601234567'). None, gdy to nie numer."""
    digits = re.sub(r"\D", "", str(text or "").split("@")[0])
    return digits[-9:] if 7 <= len(digits) <= 15 else None


# ---------- widoki jednego telefonu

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
        for r in db.execute(f"""SELECT source, COALESCE(contact, '') AS contact, contact_name, time_utc, body,
                                       {translated}, type, direction FROM messages ORDER BY time_utc LIMIT ?""",
                            (MAX_ROWS,)):
            key = (r["source"] or "", r["contact"])
            item = result.setdefault(key, {"source": key[0], "contact": key[1], "name": None, "count": 0,
                                           "first": r["time_utc"], "last": None, "preview": ""})
            item["count"] += 1
            item["name"] = item["name"] or r["contact_name"]
            item["last"] = r["time_utc"] or item["last"]
            text = r["body"] or (f"[{r['type']}]" if r["type"] and r["type"] != "text" else "")
            if text:
                item["preview"] = ("→ " if r["direction"] == "sent" else "") + text[:90]
        return sorted(result.values(), key=lambda c: c["last"] or "", reverse=True)


def transcription_by_name(db):
    if not has_table(db, "transcriptions"):
        return {}
    translated = col(db, "transcriptions", "translated_text")
    return {r["name"]: (r["text"], r["translated_text"])
            for r in db.execute(f"SELECT name, text, {translated} FROM transcriptions WHERE text IS NOT NULL")}


def messages(db_path, source, contact):
    with open_ro(db_path) as db:
        if not has_table(db, "messages"):
            return []
        translated = col(db, "messages", "translated_text")
        attachment_local = col(db, "messages", "attachment_in_extraction")
        voices = transcription_by_name(db)
        found = []
        for r in db.execute(f"""SELECT time_utc, direction, contact_name, body, {translated}, type, attachment,
                                       {attachment_local}, notes, delivered_utc, read_utc, artifact
                                FROM messages WHERE COALESCE(source, '') = ? AND COALESCE(contact, '') = ?
                                ORDER BY time_utc, rowid LIMIT ?""", (source, contact, MAX_ROWS)):
            item = dict(r)
            name = os.path.basename(r["attachment"] or r["attachment_in_extraction"] or "")
            if name in voices:
                item["transcription"], item["transcription_translated"] = voices[name]
            found.append(item)
        return found


def calls(db_path):
    with open_ro(db_path) as db:
        if not has_table(db, "calls"):
            return []
        return [dict(r) for r in db.execute(
            "SELECT time_utc, direction, number, contact_name, duration_s, source, artifact FROM calls "
            "ORDER BY time_utc DESC LIMIT ?", (MAX_ROWS,))]


def persons(db_path):
    with open_ro(db_path) as db:
        if has_table(db, "agent_osoby"):
            grouped = {}
            for r in db.execute("SELECT name, phone, email, handle, reliability, source, found_by, quote "
                                "FROM agent_osoby LIMIT ?", (MAX_ROWS,)):
                key = (r["name"], r["phone"], r["email"], r["handle"])
                item = grouped.setdefault(key, {"name": r["name"], "phone": r["phone"], "email": r["email"],
                                                "handle": r["handle"], "reliability": r["reliability"],
                                                "sources": set(), "quote": r["quote"]})
                item["sources"].add(r["source"])
            result = [{**v, "sources": sorted(v["sources"])} for v in grouped.values()]
            return sorted(result, key=lambda p: (-len(p["sources"]), p["name"] or p["phone"] or p["handle"] or ""))
        if has_table(db, "contacts"):
            return [{"name": r["name"], "phone": r["value"] if r["type"] == "phone" else None,
                     "email": r["value"] if r["type"] == "email" else None, "handle": None,
                     "reliability": None, "sources": [r["source"]], "quote": None}
                    for r in db.execute("SELECT name, value, type, source FROM contacts LIMIT ?", (MAX_ROWS,))]
        return []


def locations(db_path):
    with open_ro(db_path) as db:
        if has_table(db, "agent_lokalizacje"):
            return [dict(r) for r in db.execute(
                """SELECT time_utc, latitude, longitude, place, address, reliability, found_by, category, reason,
                          quote, source, artifact FROM agent_lokalizacje
                   ORDER BY CASE reliability WHEN 'wysoka' THEN 0 WHEN 'średnia' THEN 1 ELSE 2 END,
                            time_utc IS NULL, time_utc LIMIT ?""", (MAX_ROWS,))]
        if has_table(db, "locations"):
            return [dict(r) for r in db.execute(
                "SELECT time_utc, latitude, longitude, place, NULL AS address, reliability, 'locations' AS found_by, "
                "source AS category, NULL AS reason, NULL AS quote, source, artifact FROM locations "
                "WHERE reliability IN ('fizyczna', 'aktywność użytkownika') LIMIT ?", (MAX_ROWS,))]
        return []


def recordings(db_path):
    with open_ro(db_path) as db:
        if not has_table(db, "transcriptions"):
            return []
        translated = col(db, "transcriptions", "translated_text")
        return [dict(r) for r in db.execute(
            f"""SELECT file_time_utc AS time_utc, app, name, language, text, {translated}, duration_s, path, error
                FROM transcriptions ORDER BY file_time_utc""")]


# ---------- powiązania między telefonami

def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(a))


def identifiers(db_path):
    """Numery i identyfikatory komunikatorów, z którymi telefon miał styczność, z licznikami."""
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
            for r in db.execute("SELECT contact, contact_name FROM messages LIMIT ?", (MAX_ROWS,)):
                add(r[0], r[1], "message")
        if has_table(db, "calls"):
            for r in db.execute("SELECT number, contact_name FROM calls LIMIT ?", (MAX_ROWS,)):
                add(r[0], r[1], "call")
        if has_table(db, "contacts"):
            for r in db.execute("SELECT value, name FROM contacts LIMIT ?", (MAX_ROWS,)):
                add(r[0], r[1], "contact")
        if has_table(db, "agent_osoby"):
            for r in db.execute("SELECT phone, handle, name FROM agent_osoby LIMIT ?", (MAX_ROWS,)):
                add(r[0] or r[1], r[2], "contact")
    return found


def place_points(db_path):
    with open_ro(db_path) as db:
        if not has_table(db, "agent_lokalizacje"):
            return []
        return [dict(r) for r in db.execute(
            "SELECT time_utc, latitude, longitude, place, reliability, source FROM agent_lokalizacje")]


def normalized_place(text):
    return re.sub(r"[^\w]+", " ", str(text or "").casefold()).strip()


def links(phones):
    """Powiązania między telefonami w sprawie (deterministycznie, bez modelu):
    wspólne numery / identyfikatory oraz wspólne miejsca (ta sama nazwa albo do 1 km)."""
    ready = [p for p in phones if p.get("db_path") and os.path.exists(p["db_path"])]
    ids = {p["id"]: identifiers(p["db_path"]) for p in ready}
    names = {p["id"]: p["name"] for p in ready}
    shared = []
    all_keys = set().union(*[set(v) for v in ids.values()]) if ids else set()
    for key in all_keys:
        present = {pid: ids[pid][key] for pid in ids if key in ids[pid]}
        if len(present) < 2:
            continue
        shared.append({
            "key": key,
            "labels": sorted(set().union(*[v["labels"] for v in present.values()]))[:5],
            "raw": sorted(set().union(*[v["raw"] for v in present.values()]))[:4],
            "phones": [{"phone_id": pid, "phone": names[pid], "messages": v["messages"], "calls": v["calls"],
                        "in_contacts": v["contact"]} for pid, v in present.items()],
            "score": sum(v["messages"] + v["calls"] * 3 for v in present.values()),
        })
    shared.sort(key=lambda s: (-len(s["phones"]), -s["score"]))

    points = {p["id"]: place_points(p["db_path"]) for p in ready}
    places, seen = [], set()
    pids = list(points)
    for i, a in enumerate(pids):
        for b in pids[i + 1:]:
            for pa in points[a]:
                for pb in points[b]:
                    same_name = (pa["place"] and normalized_place(pa["place"]) == normalized_place(pb["place"]))
                    close = (pa["latitude"] is not None and pb["latitude"] is not None
                             and haversine_km(pa["latitude"], pa["longitude"], pb["latitude"], pb["longitude"]) <= 1)
                    if not (same_name or close):
                        continue
                    key = (a, b, normalized_place(pa["place"]) or round(pa["latitude"] or 0, 3),
                           normalized_place(pb["place"]) or round(pb["latitude"] or 0, 3))
                    if key in seen:
                        continue
                    seen.add(key)
                    distance = (round(haversine_km(pa["latitude"], pa["longitude"], pb["latitude"], pb["longitude"]), 2)
                                if close else None)
                    places.append({"phone_a": names[a], "phone_b": names[b], "a": pa, "b": pb,
                                   "same_name": bool(same_name), "distance_km": distance})
    places.sort(key=lambda x: (not x["same_name"], x["distance_km"] if x["distance_km"] is not None else 99))
    return {"shared_identifiers": shared[:200], "shared_places": places[:200],
            "phones": [{"id": p["id"], "name": p["name"], "relation": p.get("relation_label")} for p in phones]}


# ---------- kontekst rozmowy z Bielikiem

STOPWORDS = set("""czy jest jaki jaka jakie które który która tego temu oraz albo jest są było była były będzie
mieć miał miała mają może mogą tylko także żeby jeśli gdzie kiedy dlaczego który telefon telefony telefonu
telefonów sprawa sprawy sprawie powiązania powiązanie powiązane między między wszystkie wszystko jakieś
proszę powiedz opisz pokaż what where when which phone phones with have does about there this that from""".split())


PL_LETTERS = str.maketrans("ąćęłńóśźż", "acelnoszz")


def strip_pl(text):
    """Porównania bez polskich znaków: "grozby" i "groźby" to to samo słowo."""
    return str(text or "").casefold().translate(PL_LETTERS)


STOPWORDS_ASCII = {strip_pl(w) for w in STOPWORDS}


def keywords(question):
    words = re.findall(r"[^\W\d_]{4,}", strip_pl(question))
    stems = []
    for w in words:
        if w in STOPWORDS or w in STOPWORDS_ASCII:
            continue
        stem = w[:max(4, min(7, len(w) - 2))]
        if stem not in stems:
            stems.append(stem)
    numbers = [n for n in (number_key(m) for m in re.findall(r"[\d+][\d\s\-]{6,}", question)) if n]
    return stems[:12], numbers


def snippets(phones, question, limit=20):
    """Fragmenty wiadomości, transkrypcji i wzmianek pasujące do słów z pytania (dopasowanie po rdzeniu,
    z polskimi literami i bez rozróżniania wielkości liter)."""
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
            for kind, query in sources:
                for r in db.execute(query):
                    haystack = strip_pl(" ".join(str(v) for v in (r["text"], r["translated_text"], r["who"]) if v))
                    score = sum(stem in haystack for stem in stems)
                    if numbers:
                        digits = re.sub(r"\D", "", haystack)
                        score += sum(2 for n in numbers if n in digits)
                    if score:
                        found.append((score, {"phone": phone["name"], "kind": kind, **dict(r)}))
    found.sort(key=lambda x: (-x[0], x[1]["time_utc"] or ""))
    return [item for _, item in found[:limit]]


def text_items(phones):
    """Wszystkie wiadomości i transkrypcje nagrań telefonów w sprawie – do przejrzenia przez model."""
    items = []
    for phone in phones:
        if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
            continue
        with open_ro(phone["db_path"]) as db:
            if has_table(db, "messages"):
                translated = col(db, "messages", "translated_text")
                for r in db.execute(f"""SELECT time_utc, COALESCE(contact_name, contact) AS who, direction,
                        body AS text, {translated}, source, artifact FROM messages
                        WHERE body IS NOT NULL AND TRIM(body) != '' ORDER BY time_utc LIMIT {MAX_ROWS}"""):
                    items.append({"phone": phone["name"], "kind": "wiadomość", **dict(r)})
            if has_table(db, "transcriptions"):
                translated = col(db, "transcriptions", "translated_text")
                for r in db.execute(f"""SELECT file_time_utc AS time_utc, name AS who, NULL AS direction, text,
                        {translated}, app AS source, artifact FROM transcriptions
                        WHERE text IS NOT NULL AND TRIM(text) != ''"""):
                    items.append({"phone": phone["name"], "kind": "nagranie", **dict(r)})
    return items


DIRECTIONS = {"sent": "wysłana do", "received": "od", "outgoing": "wychodzące do", "incoming": "przychodzące od"}


def format_item(s, limit=260):
    text = s.get("text") or ""
    if s.get("translated_text") and s["translated_text"] != text:
        text = f"{text} [tłumaczenie: {s['translated_text']}]"
    direction = DIRECTIONS.get(s.get("direction") or "", "")
    return (f"[{s['phone']} | {s.get('time_utc') or 'bez czasu'} | {s['kind']} {direction} {s.get('who') or ''}] "
            f"{clip(text, limit)}")


def clip(text, limit):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def chat_context(case, phones, question, screened=None, screened_total=None, budget_tokens=5000):
    """Fakty o sprawie dla Bielika, mieszczące się w budget_tokens. Sekcje są dokładane według ważności,
    aż skończy się miejsce: telefony w sprawie -> teksty wskazane przy przeszukaniu wszystkich wiadomości
    -> teksty ze słowami z pytania -> wspólne numery i miejsca -> najczęstsze kontakty -> miejsca.
    Pominięte z braku miejsca pozycje są policzone na końcu, żeby model wiedział, że widzi wybór."""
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
    for p in phones:
        line = f"- {p['name']}: {p['relation_label']}"
        if p.get("note"):
            line += f"; notatka śledczego: {clip(p['note'], 300)}"
        if p.get("db_path") and os.path.exists(p["db_path"]):
            o = overview(p["db_path"])
            line += (f"; wiadomości {o['messages']}, połączenia {o['calls']}, kontakty {o['contacts']}, "
                     f"osoby (agent) {o['agent_osoby']}, miejsca (agent) {o['agent_lokalizacje']}")
            if o.get("messages_range") and o["messages_range"][0]:
                line += f"; wiadomości od {o['messages_range'][0]} do {o['messages_range'][1]}"
        else:
            line += f"; dane jeszcze nieprzetworzone (status: {p['status']})"
        add(line, True)

    shown = set()
    if screened is not None:
        add(f"WYNIK PRZESZUKANIA: model przejrzał WSZYSTKIE {screened_total} wiadomości i transkrypcji nagrań "
            f"w sprawie i wskazał {len(screened)} istotnych dla pytania:", True)
        if not screened:
            add("- żaden tekst nie został wskazany jako istotny", True)
        for s in screened:
            if add("- " + format_item(s, 220)):
                shown.add((s["phone"], s.get("artifact")))
    found = [s for s in snippets(phones, question) if (s["phone"], s.get("artifact")) not in shown]
    if found:
        add("FRAGMENTY ZAWIERAJĄCE SŁOWA Z PYTANIA:")
        for s in found[:15]:
            add("- " + format_item(s, 220))

    link = links(phones)
    add("WSPÓLNE NUMERY / IDENTYFIKATORY MIĘDZY TELEFONAMI (wyliczone automatycznie):")
    for s in link["shared_identifiers"][:15]:
        per_phone = "; ".join(f"{x['phone']}: {x['messages']} wiad., {x['calls']} poł."
                              f"{', w kontaktach' if x['in_contacts'] else ''}" for x in s["phones"])
        add(f"- numer …{s['key']} ({', '.join(s['labels']) or 'bez nazwy'}): {per_phone}")
    if not link["shared_identifiers"]:
        add("- brak wspólnych numerów")
    add("WSPÓLNE MIEJSCA MIĘDZY TELEFONAMI:")
    for s in link["shared_places"][:10]:
        how = "ta sama nazwa" if s["same_name"] else f"{s['distance_km']} km od siebie"
        add(f"- {s['phone_a']}: {s['a']['place'] or 'pozycja'} ({s['a']['time_utc'] or 'bez czasu'}) | "
            f"{s['phone_b']}: {s['b']['place'] or 'pozycja'} ({s['b']['time_utc'] or 'bez czasu'}) – {how}")
    if not link["shared_places"]:
        add("- brak wspólnych miejsc")

    for p in phones:
        if not p.get("db_path") or not os.path.exists(p["db_path"]):
            continue
        add(f"TELEFON {p['name']} – najczęstsze kontakty:")
        ids = identifiers(p["db_path"])
        for key, v in sorted(ids.items(), key=lambda kv: -(kv[1]["messages"] + 3 * kv[1]["calls"]))[:8]:
            add(f"- …{key} ({', '.join(sorted(v['labels'])[:2]) or 'bez nazwy'}): {v['messages']} wiad., {v['calls']} poł.")
    for p in phones:
        if not p.get("db_path") or not os.path.exists(p["db_path"]):
            continue
        add(f"TELEFON {p['name']} – miejsca:")
        for loc in locations(p["db_path"])[:12]:
            coords = (f" [{loc['latitude']:.4f}, {loc['longitude']:.4f}]" if loc["latitude"] is not None else "")
            add(f"- {loc['time_utc'] or 'bez czasu'}: {loc['place'] or loc['address'] or 'pozycja'}{coords}, "
                f"wiarygodność {loc['reliability']}")
    if skipped:
        parts.append(f"[Z braku miejsca w oknie modelu pominięto {skipped} pozycji – to wybór, nie pełne dane.]")
    return "\n".join(parts)
