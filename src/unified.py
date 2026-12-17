import argparse
import json
import os
import sqlite3
from collections import Counter
from xml.etree import ElementTree

from agent_domains import DOMAINS as AGENT_DOMAINS
from config import project_path
from contact_names import lid_numbers, number_key
from databases import table_columns, table_exists
from enums import AccountKind, FoundBy, Method
from text_keys import plain, seconds
from timeutil import now

RAW = {"events", "app_data", "settings", "files", "sources", "table_catalog", "aleapp_kontrola"}
DERIVED = {"agent_decisions", "agent_pokrycie", "agent_miejsca", "agent_tozsamosci", "agent_indeks"}
ORIGINS, CONTROL, AGREEMENT = "dane_pochodzenie", "dane_kontrola", "dane_zgodnosc_aleapp"
SHARED_DOMAINS = ("wiadomosci", "polaczenia", "osoby", "konta", "przegladanie")
ALEAPP_TABLES = ("aleapp_messages", "aleapp_calls", "aleapp_contacts", "aleapp_accounts", "aleapp_history", "aleapp_searches")
COMMON = ("metoda", "rodzaj", "wiarygodnosc", "aplikacja", "zrodlo", "artifact", "duplikat_id INTEGER", "szczegoly")
AGENT = {"time_utc": "time_utc", "reliability": "wiarygodnosc", "app": "aplikacja", "source": "zrodlo", "artifact": "artifact"}
PREFERENCES = {"registration_jid": "numer rejestracji WhatsApp", "ph": "numer w ustawieniach WhatsApp", "push_name": "nazwa własnego profilu WhatsApp"}
DOMAINS = {
    "wiadomosci": ("time_utc", "kierunek", "kontakt", "nazwa_kontaktu", "tresc", "tlumaczenie", "zalacznik"),
    "polaczenia": ("time_utc", "kierunek", "numer", "nazwa_kontaktu", "czas_s"),
    "osoby": ("time_utc", "nazwa", "telefon", "email", "login"),
    "konta": ("time_utc", "login", "usluga", "nazwa"),
    "miejsca": ("time_utc", "latitude", "longitude", "dokladnosc_m", "nazwa", "adres", "miejscowosc", "siec"),
    "przegladanie": ("time_utc", "url", "tytul", "fraza"),
    "aktywnosc": ("time_utc", "koniec_utc", "pakiet", "nazwa", "zdarzenie", "opis"),
    "urzadzenie": ("time_utc", "zdarzenie", "opis", "nazwa", "mac"),
    "kalendarz": ("time_utc", "koniec_utc", "tytul", "miejsce", "opis"),
    "reakcje": ("time_utc", "kierunek", "kontakt", "nazwa_kontaktu", "reakcja", "tresc"),
    "zmiany": ("time_utc", "kierunek", "kontakt", "nazwa_kontaktu", "zdarzenie", "tresc", "wyslano_utc"),
    "schowek": ("time_utc", "tresc", "pakiet"),
    "poczta": ("time_utc", "konto", "nadawca", "odbiorca", "temat", "tresc"),
    "media": ("time_utc", "nazwa", "sciezka", "typ", "rozmiar", "latitude", "longitude", "opis", "obiekty", "tekst", "tlumaczenie"),
}
KINDS = {"browser_history": "odwiedziny", "searches": "wyszukiwanie", "typed_urls": "wpisany adres", "cookies": "ciasteczko", "downloads": "pobranie", "autofill": "autouzupełnianie",
         "app_usage": "użycie aplikacji", "permission_access": "użycie uprawnienia", "installed_apps": "zainstalowana aplikacja", "routines": "rutyna", "messengers": "komunikator",
         "aleapp_history": "odwiedziny", "aleapp_searches": "wyszukiwanie", "photos": "zdjęcie", "voices": "nagranie", "media": "plik", "bluetooth_devices": "Bluetooth", "device_info": "informacja", "saved_logins": "zapisany login"}


def contact(row):
    kind = str(row.get("type") or "")
    target = "email" if kind == "email" or "@" in str(row.get("value") or "") and "whatsapp" not in kind else "login" if kind == "whatsapp" else "telefon"
    return {"name": "nazwa", "value": target, "source": "aplikacja", "artifact": "artifact"}


def aleapp_contact(row):
    value = str(row.get("value") or "")
    return {"name": "nazwa", "value": "login" if "@lid" in value or "@s.whatsapp" in value else "email" if "@" in value else "telefon", "source": "aplikacja", "artifact": "artifact"}


def found_by(row):
    return {FoundBy.TEXT: Method.AGENT_TEXT, FoundBy.ARTIFACT: Method.DECODER}.get(row.get("found_by"), Method.AGENT)


def location_method(row):
    return Method.DECODER if any(name in str(row.get("source") or "") for name in ("GPS HAL", "Google Maps", "EXIF", "Video GPS")) else Method.ADAPTER


def image_method(row):
    return "+".join(([Method.BLIP] if row.get("description") else []) + ([Method.YOLO] if row.get("labels") else []) + ([Method.OCR] if row.get("ocr_text") else [])) or Method.IMAGE_ANALYSIS


ADAPTER_SOURCES = (
    ("wiadomosci", "messages", Method.ADAPTER, {"time_utc": "time_utc", "source": "aplikacja", "direction": "kierunek", "contact": "kontakt", "contact_name": "nazwa_kontaktu",
                                           "body": "tresc", "attachment": "zalacznik", "translated_text": "tlumaczenie", "artifact": "artifact", "type": "rodzaj"}),
    ("wiadomosci", "aleapp_messages", Method.ALEAPP, {"time_utc": "time_utc", "source": "aplikacja", "direction": "kierunek", "contact": "kontakt",
                                                 "contact_name": "nazwa_kontaktu", "body": "tresc", "attachment": "zalacznik", "type": "rodzaj", "artifact": "artifact"}),
    ("polaczenia", "calls", Method.ADAPTER, {"time_utc": "time_utc", "source": "aplikacja", "direction": "kierunek", "number": "numer", "contact_name": "nazwa_kontaktu",
                                        "duration_s": "czas_s", "artifact": "artifact"}),
    ("polaczenia", "aleapp_calls", Method.ALEAPP, {"time_utc": "time_utc", "direction": "kierunek", "number": "numer", "duration_s": "czas_s", "artifact": "artifact"}),
    ("osoby", "contacts", Method.ADAPTER, contact),
    ("osoby", "aleapp_contacts", Method.ALEAPP, aleapp_contact),
    ("konta", "accounts", Method.ADAPTER, {"name": "login", "type": "usluga", "source": "zrodlo", "artifact": "artifact"}),
    ("konta", "saved_logins", Method.ADAPTER, {"created_utc": "time_utc", "browser": "aplikacja", "url": "usluga", "username": "login", "artifact": "artifact"}),
    ("konta", "aleapp_accounts", Method.ALEAPP, {"login": "login", "service": "usluga", "name": "nazwa", "artifact": "artifact"}),
    ("miejsca", "locations", location_method, {"time_utc": "time_utc", "latitude": "latitude", "longitude": "longitude", "app": "aplikacja", "artifact": "artifact",
                                               "place": "nazwa", "source": "zrodlo", "reliability": "wiarygodnosc", "locality": "miejscowosc"}),
    ("przegladanie", "browser_history", Method.ADAPTER, {"time_utc": "time_utc", "browser": "aplikacja", "url": "url", "title": "tytul", "artifact": "artifact"}),
    ("przegladanie", "searches", Method.ADAPTER, {"time_utc": "time_utc", "browser": "aplikacja", "term": "fraza", "url": "url", "artifact": "artifact"}),
    ("przegladanie", "typed_urls", Method.ADAPTER, {"browser": "aplikacja", "typed_text": "fraza", "url": "url", "artifact": "artifact"}),
    ("przegladanie", "cookies", Method.ADAPTER, {"created_utc": "time_utc", "browser": "aplikacja", "host": "url", "name": "tytul", "artifact": "artifact"}),
    ("przegladanie", "downloads", Method.ADAPTER, {"time_utc": "time_utc", "browser": "aplikacja", "path": "tytul", "page_url": "url", "artifact": "artifact"}),
    ("przegladanie", "autofill", Method.ADAPTER, {"last_used_utc": "time_utc", "browser": "aplikacja", "field": "tytul", "value": "fraza", "artifact": "artifact"}),
    ("przegladanie", "aleapp_history", Method.ALEAPP, {"time_utc": "time_utc", "browser": "aplikacja", "url": "url", "title": "tytul", "artifact": "artifact"}),
    ("przegladanie", "aleapp_searches", Method.ALEAPP, {"time_utc": "time_utc", "source": "aplikacja", "term": "fraza", "url": "url", "artifact": "artifact"}),
    ("aktywnosc", "app_usage", Method.ADAPTER, {"time_utc": "time_utc", "end_utc": "koniec_utc", "package": "pakiet", "app_name": "nazwa", "event": "zdarzenie",
                                           "details": "opis", "source": "zrodlo", "artifact": "artifact"}),
    ("aktywnosc", "permission_access", Method.ADAPTER, {"time_utc": "time_utc", "package": "pakiet", "app_name": "nazwa", "permission": "zdarzenie",
                                                   "source": "zrodlo", "artifact": "artifact"}),
    ("aktywnosc", "installed_apps", Method.ADAPTER, {"package": "pakiet", "name": "nazwa", "source_file": "zrodlo"}),
    ("aktywnosc", "routines", Method.ADAPTER, {"time_utc": "time_utc", "name": "nazwa", "state": "zdarzenie", "artifact": "artifact"}),
    ("aktywnosc", "messengers", Method.ADAPTER, {"package": "pakiet", "name": "nazwa"}),
    ("urzadzenie", "device_state", Method.ADAPTER, {"time_utc": "time_utc", "event": "zdarzenie", "details": "opis", "source": "zrodlo", "artifact": "artifact"}),
    ("urzadzenie", "bluetooth_devices", Method.ADAPTER, {"paired_utc": "time_utc", "name": "nazwa", "mac_address": "mac", "device_type": "opis", "source_file": "zrodlo"}),
    ("urzadzenie", "device_info", Method.ADAPTER, {"key": "zdarzenie", "value": "opis", "source": "zrodlo"}),
    ("kalendarz", "calendar_events", Method.ADAPTER, {"start_utc": "time_utc", "end_utc": "koniec_utc", "title": "tytul", "location": "miejsce", "description": "opis",
                                                 "calendar": "zrodlo", "artifact": "artifact"}),
    ("reakcje", "aleapp_reactions", Method.ALEAPP, {"time_utc": "time_utc", "direction": "kierunek", "contact": "kontakt", "contact_name": "nazwa_kontaktu", "reaction": "reakcja",
                                               "body": "tresc", "artifact": "artifact"}),
    ("zmiany", "aleapp_changes", Method.ALEAPP, {"time_utc": "time_utc", "event": "zdarzenie", "direction": "kierunek", "contact": "kontakt", "contact_name": "nazwa_kontaktu",
                                            "body": "tresc", "message_utc": "wyslano_utc", "artifact": "artifact"}),
    ("schowek", "aleapp_clipboard", Method.ALEAPP, {"time_utc": "time_utc", "kind": "rodzaj", "body": "tresc", "app": "pakiet", "artifact": "artifact"}),
    ("poczta", "aleapp_mail", Method.ALEAPP, {"time_utc": "time_utc", "account": "konto", "sender": "nadawca", "recipient": "odbiorca", "subject": "temat", "body": "tresc",
                                         "artifact": "artifact"}),
    ("media", "media", Method.ADAPTER, {"taken_utc": "time_utc", "name": "nazwa", "device_path": "sciezka", "mime_type": "typ", "size": "rozmiar", "latitude": "latitude",
                                   "longitude": "longitude", "source": "zrodlo", "artifact": "artifact"}),
    ("media", "photos", Method.ADAPTER, {"taken_utc": "time_utc", "app": "aplikacja", "name": "nazwa", "path": "sciezka", "size": "rozmiar", "latitude": "latitude",
                                    "longitude": "longitude", "artifact": "artifact"}),
    ("media", "voices", Method.ADAPTER, {"file_time_utc": "time_utc", "app": "aplikacja", "name": "nazwa", "path": "sciezka", "size": "rozmiar", "artifact": "artifact"}),
    ("media", "image_analysis", image_method, {"taken_utc": "time_utc", "app": "aplikacja", "name": "nazwa", "path": "sciezka", "description": "opis", "labels": "obiekty",
                                               "ocr_text": "tekst", "translated_text": "tlumaczenie", "artifact": "artifact"}),
    ("media", "detections", Method.YOLO, {"app": "aplikacja", "name": "nazwa", "path": "sciezka", "taken_utc": "time_utc", "artifact": "artifact"}),
    ("media", "transcriptions", Method.WHISPER, {"file_time_utc": "time_utc", "app": "aplikacja", "name": "nazwa", "path": "sciezka", "text": "tekst",
                                            "translated_text": "tlumaczenie", "artifact": "artifact"}),
)
AGENT_SOURCES = tuple(
    (domain.unified_domain or domain.name, domain.table, found_by,
     {**AGENT, **{field.name: field.column for field in domain.output_fields if field.column}})
    for domain in AGENT_DOMAINS.values())
SOURCES = ADAPTER_SOURCES + AGENT_SOURCES


def sources_for(domain):
    return [entry for entry in SOURCES if entry[0] == domain]


def resolved(value, row):
    return value(row) if callable(value) else value


def filled(value):
    return value is not None and value != ""


def encode(value):
    return {"hex": value.hex()} if isinstance(value, bytes) else value


def pair_key(domain, table, values):
    moment = values.get("time_utc")
    if domain == "wiadomosci":
        content = plain(values.get("tresc")) or os.path.basename(str(values.get("zalacznik") or ""))
        return moment, values.get("kierunek"), content
    if domain == "polaczenia":
        return moment, number_key(values.get("numer"))
    if domain == "przegladanie":
        return (moment, "fraza", plain(values.get("fraza"))) if table in ("searches", "aleapp_searches") else (moment, "url", str(values.get("url") or "").split("://", 1)[-1].rstrip("/"))
    if domain == "osoby":
        return number_key(values.get("telefon")) or values.get("email") or values.get("login")
    return plain(values.get("login")), str(values.get("usluga") or "").lower()


def load(database, domain):
    records, by_artifact, origins, pairs = [], {}, [], {}
    for _, table, method, mapping in sources_for(domain):
        if not table_exists(database, table):
            continue
        names = table_columns(database, table)
        agent = table.startswith("agent_")
        for rowid, *values in database.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid"):
            row = dict(zip(names, values))
            targets = resolved(mapping, row)
            used = resolved(method, row)
            artifact = row.get("artifact")
            record = by_artifact.get(artifact) if filled(artifact) else None
            if table.startswith("aleapp_"):
                mapped = {target: row[column] for column, target in targets.items() if filled(row.get(column))}
                waiting = pairs.get(pair_key(domain, table, mapped), [])
                record = next((candidate for candidate in waiting if domain in ("osoby", "konta") or table not in candidate["details_from"]), None)
            elif record is not None and (agent and not record["agent_free"] or not agent and table not in ("image_analysis", "detections", "transcriptions")):
                record = None
            if record is None:
                record = {"values": {}, "methods": [], "details": {}, "agent_free": not agent, "details_from": set()}
                records.append(record)
                if filled(artifact) and not agent:
                    by_artifact.setdefault(artifact, record)
                record["values"]["rodzaj"] = KINDS.get(table)
            elif agent:
                record["agent_free"] = False
            for name in used.split("+"):
                if name not in record["methods"]:
                    record["methods"].append(name)
            rest = {}
            for column, value in row.items():
                if not filled(value):
                    continue
                target = targets.get(column)
                if target and not filled(record["values"].get(target)):
                    record["values"][target] = value
                elif not target or record["values"][target] != value:
                    rest[column] = encode(value)
            if rest:
                record["details"].setdefault(table, []).append(rest)
            record["details_from"].add(table)
            if not agent and not table.startswith("aleapp_"):
                waiting = pairs.setdefault(pair_key(domain, table, record["values"]), [])
                if not any(candidate is record for candidate in waiting):
                    waiting.append(record)
            origins.append((record, table, rowid))
    return records, origins


def whatsapp_preferences(database):
    row = database.execute("SELECT db_file FROM table_catalog WHERE app = 'com.whatsapp' AND db_file LIKE '%/databases/%' LIMIT 1").fetchone() if table_exists(database, "table_catalog") else None
    if not row:
        return
    path = project_path(row[0])
    folder = os.path.join(os.path.dirname(os.path.dirname(path)), "shared_prefs")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
        if name.endswith(".xml"):
            try:
                root = ElementTree.parse(os.path.join(folder, name)).getroot()
            except (ElementTree.ParseError, OSError):
                continue
            for element in root.iter("string"):
                key, text = element.get("name"), (element.text or "").strip()
                if key in PREFERENCES and text:
                    yield key, text, f"com.whatsapp/shared_prefs/{name}"


def derived(database, domain, lids):
    def record(**values):
        return {"values": values, "methods": [Method.DECODER], "details": {}, "agent_free": False}

    if domain == "osoby":
        return [record(login=f"{lid}@lid", telefon=number, rodzaj=AccountKind.LID, zrodlo="wa.db / wa_address_book, msgstore.db / jid_map", aplikacja="com.whatsapp")
                for lid, number in sorted(lids.items())]
    if domain != "konta":
        return []
    found = []
    for value, artifact in database.execute("SELECT value, artifact FROM settings WHERE key = 'MyContactId'").fetchall() if table_exists(database, "settings") else ():
        try:
            number = json.loads(value).get("value")
        except (TypeError, ValueError, AttributeError):
            continue
        if number_key(number):
            found.append(record(login=number, rodzaj=AccountKind.OWN_NUMBER, usluga="numer własny w ustawieniach RCS", zrodlo=artifact, artifact=artifact))
    for key, value, source in whatsapp_preferences(database):
        kind = AccountKind.OWN_PROFILE if key == "push_name" else AccountKind.OWN_NUMBER
        if kind == AccountKind.OWN_PROFILE or number_key(value):
            found.append(record(login=value, rodzaj=kind, usluga=PREFERENCES[key], zrodlo=source, aplikacja="com.whatsapp"))
    return found


def mark_duplicates(records, same, window, snippet=None):
    trusted = [(number, record["values"], seconds(record["values"].get("time_utc"))) for number, record in enumerate(records, 1)
               if Method.ADAPTER in record["methods"]]
    kept = []
    agent_only = [(number, record) for number, record in enumerate(records, 1) if not {Method.ADAPTER, Method.ALEAPP} & set(record["methods"])]
    for number, record in sorted(agent_only, key=lambda entry: not filled(entry[1]["values"].get("kierunek"))):
        values, moment = record["values"], seconds(record["values"].get("time_utc"))
        original = next((other for other, other_values, other_moment in trusted + kept
                         if same(values, other_values) and (moment is None or other_moment is None or abs(moment - other_moment) <= window
                                                            or snippet and snippet(values, other_values))), None)
        if original:
            values["duplikat_id"] = original
        else:
            kept.append((number, values, moment))


def same_message(first, second):
    text_a, text_b = plain(first.get("tresc")), plain(second.get("tresc"))
    if text_a and text_b:
        short, long = sorted((text_a, text_b), key=len)
        return short == long or len(short) >= 20 and long.startswith(short)
    return not text_a and filled(first.get("zalacznik")) and os.path.basename(str(first["zalacznik"])) == os.path.basename(str(second.get("zalacznik") or ""))


def thread_snippet(lids):
    def same_thread(values, other):
        if filled(values.get("kierunek")):
            return False
        own, known = number_key(values.get("kontakt"), lids), number_key(other.get("kontakt"), lids)
        return own == known if own else len(plain(values.get("tresc"))) >= 20

    return same_thread


def control(database, domain):
    names = table_columns(database, f"dane_{domain}")
    results = []
    for _, table, method, mapping in [entry for entry in sources_for(domain) if table_exists(database, entry[1])]:
        columns = table_columns(database, table)
        links = dict(database.execute(f"SELECT wiersz, rekord_id FROM {ORIGINS} WHERE domena = ? AND tabela = ?", (domain, table)))
        rows = missing_rows = cells = missing_cells = 0
        cache = {}
        for rowid, *values in database.execute(f"SELECT rowid, * FROM {table}"):
            rows += 1
            row = dict(zip(columns, values))
            target_id = links.get(rowid)
            if target_id not in cache:
                found = database.execute(f"SELECT * FROM dane_{domain} WHERE id = ?", (target_id,)).fetchone() if target_id else None
                cache = {target_id: (dict(zip(names, found)), json.loads(found[names.index("szczegoly")] or "{}")) if found else None}
            entry = cache[target_id]
            if entry is None:
                missing_rows += 1
                continue
            record, details = entry
            targets = resolved(mapping, row)
            rests = details.get(table, [])
            for column, value in row.items():
                if not filled(value):
                    continue
                cells += 1
                stored = record.get(targets.get(column))
                direct = filled(stored) and (stored == value or str(stored) == str(value))
                if not direct and not any(rest.get(column) == encode(value) for rest in rests):
                    missing_cells += 1
        results.append((domain, table, rows, missing_rows, cells, missing_cells))
    return results


def save_aleapp_agreement(database):
    database.execute(f"DROP TABLE IF EXISTS {AGREEMENT}")
    database.execute(f"CREATE TABLE {AGREEMENT} (domena, oba_zrodla INTEGER, tylko_adapter INTEGER, tylko_aleapp INTEGER, zgodnosc_procent REAL)")
    if not any(table_exists(database, table) for table in ALEAPP_TABLES):
        return []
    rows = []
    for domain in SHARED_DOMAINS:
        methods = [set(row[0].split("+")) for row in database.execute(f"SELECT metoda FROM dane_{domain}")]
        both = sum({Method.ADAPTER, Method.ALEAPP} <= method for method in methods)
        adapter_only = sum(Method.ADAPTER in method and Method.ALEAPP not in method for method in methods)
        aleapp_only = sum(Method.ALEAPP in method and Method.ADAPTER not in method for method in methods)
        total = both + adapter_only + aleapp_only
        rows.append((domain, both, adapter_only, aleapp_only, round(100 * both / total, 1) if total else None))
    database.executemany(f"INSERT INTO {AGREEMENT} VALUES (?, ?, ?, ?, ?)", rows)
    return rows


def print_aleapp_agreement(rows):
    if not rows:
        print("  zgodność z ALEAPP: brak danych z ALEAPP w tej bazie")
        return
    for domain, both, adapter_only, aleapp_only, percent in rows:
        print(f"  zgodność z ALEAPP – {domain}: oba źródła {both}, tylko adapter {adapter_only}, tylko ALEAPP {aleapp_only}"
              + (f" ({percent}% potwierdzone)" if percent is not None else ""))


def build(database_path):
    database = sqlite3.connect(database_path, timeout=60)
    try:
        with database:
            database.execute("BEGIN IMMEDIATE")
            known = {entry[1] for entry in SOURCES} | RAW | DERIVED
            tables = {row[0] for row in database.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                                                         "AND name NOT LIKE 'agent_indeks_%' AND name NOT LIKE 'dane_%'")}
            unknown = sorted(tables - known)
            lids = lid_numbers(database)
            database.execute(f"DROP TABLE IF EXISTS {ORIGINS}")
            database.execute(f"CREATE TABLE {ORIGINS} (domena, rekord_id INTEGER, tabela, wiersz INTEGER)")
            report = []
            for domain, fields in DOMAINS.items():
                records, origins = load(database, domain)
                records += derived(database, domain, lids)
                if domain == "wiadomosci":
                    mark_duplicates(records, same_message, 300, thread_snippet(lids))
                elif domain == "polaczenia":
                    mark_duplicates(records, lambda first, second: bool(number_key(first.get("numer"), lids))
                                    and number_key(first.get("numer"), lids) == number_key(second.get("numer"), lids), 90)
                names = [*fields, *(name.split()[0] for name in COMMON)]
                database.execute(f"DROP TABLE IF EXISTS dane_{domain}")
                database.execute(f"CREATE TABLE dane_{domain} (id INTEGER PRIMARY KEY, {', '.join([*fields, *COMMON])})")
                numbers = {}
                for number, record in enumerate(records, 1):
                    numbers[id(record)] = number
                    record["values"].update(metoda="+".join(record["methods"]),
                                            szczegoly=json.dumps(record["details"], ensure_ascii=False) if record["details"] else None)
                database.executemany(f"INSERT INTO dane_{domain} (id, {', '.join(names)}) VALUES ({', '.join('?' * (len(names) + 1))})",
                                     [(number, *(record["values"].get(name) for name in names)) for number, record in enumerate(records, 1)])
                database.executemany(f"INSERT INTO {ORIGINS} VALUES (?, ?, ?, ?)", [(domain, numbers[id(record)], table, rowid) for record, table, rowid in origins])
                for column in ("time_utc", "artifact", "metoda"):
                    database.execute(f"CREATE INDEX dane_{domain}_{column} ON dane_{domain} ({column})")
            database.execute(f"CREATE INDEX {ORIGINS}_zrodlo ON {ORIGINS} (domena, tabela, wiersz)")
            for domain in DOMAINS:
                report += control(database, domain)
            database.execute(f"DROP TABLE IF EXISTS {CONTROL}")
            database.execute(f"CREATE TABLE {CONTROL} (sprawdzono, domena, tabela, wiersze INTEGER, brak_wierszy INTEGER, wartosci INTEGER, brak_wartosci INTEGER)")
            checked = now()
            database.executemany(f"INSERT INTO {CONTROL} VALUES (?, ?, ?, ?, ?, ?, ?)", [(checked, *row) for row in report])
            lost = sum(row[3] + row[5] for row in report)
            if lost or unknown:
                raise RuntimeError(f"zjednoczenie wycofane: brakuje {lost} wierszy lub wartości, tabele bez przydziału: {unknown}; "
                                   f"{[row for row in report if row[3] or row[5]]}")
            agreement = save_aleapp_agreement(database)
        summary = {domain: (database.execute(f"SELECT COUNT(*) FROM dane_{domain}").fetchone()[0],
                            dict(Counter(row[0] for row in database.execute(f"SELECT metoda FROM dane_{domain}")))) for domain in DOMAINS}
    finally:
        database.close()
    print(f"  wspólne tabele: {sum(row[2] for row in report)} wierszy i {sum(row[4] for row in report)} wartości ze źródeł, brakujących: 0")
    print_aleapp_agreement(agreement)
    return report, summary


def build_or_warn(database_path):
    try:
        build(database_path)
    except (RuntimeError, sqlite3.Error) as error:
        print(f"  UWAGA: wspólne tabele nie zostały zbudowane – {error}")


def main():
    parser = argparse.ArgumentParser(description="Buduje jedną tabelę na rodzaj danych (dane_*) z adapterów, dekoderów, agentów i analizy mediów")
    parser.add_argument("db", nargs="+")
    for path in parser.parse_args().db:
        print(path)
        build(path)


if __name__ == "__main__":
    main()
