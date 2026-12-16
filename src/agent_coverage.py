import argparse
import sqlite3
from datetime import datetime
from enums import FoundBy
from text_keys import phone_key, plain

COVERAGE_TABLE = "agent_pokrycie"


def message_key(body):
    text = plain(body)
    return text[:60] if len(text) >= 8 else None


def coordinate_key(latitude, longitude):
    return f"{round(latitude, 3)},{round(longitude, 3)}" if latitude is not None and longitude is not None else None


def text_key(value):
    text = plain(value)
    return text or None


def url_key(value):
    text = str(value or "").strip().lower().rstrip("/")
    return text.split("://", 1)[-1] or None


CHECKS = (
    ("lokalizacje", "SELECT latitude, longitude FROM locations WHERE reliability != 'szum dekodera' AND COALESCE(source, '') NOT LIKE '%place cache%'",
     f"SELECT latitude, longitude FROM agent_lokalizacje WHERE found_by != '{FoundBy.ARTIFACT}'", coordinate_key),
    ("lokalizacje (nazwy)", "SELECT place FROM locations WHERE place IS NOT NULL AND COALESCE(source, '') NOT LIKE '%place cache%'",
     f"SELECT place FROM agent_lokalizacje WHERE found_by != '{FoundBy.ARTIFACT}' UNION ALL SELECT address FROM agent_lokalizacje "
     f"WHERE found_by != '{FoundBy.ARTIFACT}'", text_key),
    ("osoby (numery)", "SELECT value FROM contacts", "SELECT phone FROM agent_osoby UNION ALL SELECT handle FROM agent_osoby",
     phone_key),
    ("osoby (nazwy)", "SELECT name FROM contacts", "SELECT name FROM agent_osoby", text_key),
    ("konta", "SELECT name FROM accounts", "SELECT login FROM agent_konta", text_key),
    ("wiadomosci", "SELECT body FROM messages", "SELECT body FROM agent_wiadomosci", message_key),
    ("polaczenia", "SELECT number FROM calls", "SELECT number FROM agent_polaczenia UNION ALL SELECT contact FROM agent_polaczenia",
     phone_key),
    ("przegladanie (strony)", "SELECT url FROM browser_history", "SELECT url FROM agent_przegladanie", url_key),
    ("przegladanie (frazy)", "SELECT term FROM searches", "SELECT search_term FROM agent_przegladanie", text_key),
    ("aktywnosc (aplikacje)", "SELECT package FROM app_usage UNION ALL SELECT package FROM permission_access",
     "SELECT package FROM agent_aktywnosc", text_key),
    ("urzadzenie (bluetooth)", "SELECT mac_address FROM bluetooth_devices", "SELECT mac FROM agent_urzadzenie", text_key),
    ("urzadzenie (zdarzenia)", "SELECT event FROM device_state", "SELECT event FROM agent_urzadzenie", text_key),
    ("kalendarz", "SELECT title FROM calendar_events", "SELECT title FROM agent_kalendarz", text_key),
    ("media", "SELECT name FROM media", "SELECT name FROM agent_media UNION ALL SELECT path FROM agent_media", text_key),
)


def keys(database, sql, key):
    try:
        return {value for value in (key(*row) for row in database.execute(sql)) if value}
    except sqlite3.OperationalError:
        return None


def media_names(values):
    return {value.rsplit("/", 1)[-1] for value in values} if values else values


def coverage(database_path):
    database = sqlite3.connect(database_path, timeout=30)
    rows = []
    try:
        for name, reference_sql, agent_sql, key in CHECKS:
            reference, found = keys(database, reference_sql, key), keys(database, agent_sql, key)
            if name == "media":
                reference, found = media_names(reference), media_names(found)
            if reference is None:
                continue
            found = found or set()
            matched = len(reference & found)
            rows.append((name, len(reference), matched, round(100 * matched / len(reference), 1) if reference else None,
                         len(found - reference)))
        database.execute(f"DROP TABLE IF EXISTS {COVERAGE_TABLE}")
        database.execute(f"""CREATE TABLE {COVERAGE_TABLE} (checked_at, area, adapter_values INTEGER, found_by_agents INTEGER,
            percent REAL, only_agents INTEGER)""")
        checked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        database.executemany(f"INSERT INTO {COVERAGE_TABLE} VALUES (?, ?, ?, ?, ?, ?)", [(checked_at, *row) for row in rows])
        database.commit()
    finally:
        database.close()
    return rows


def print_report(rows):
    print(f"\n  {'obszar':26} {'adaptery':>9} {'agenci':>7} {'pokrycie':>9} {'tylko agenci':>13}")
    for name, reference, matched, percent, extra in rows:
        print(f"  {name:26} {reference:9d} {matched:7d} {('-' if percent is None else f'{percent:.0f}%'):>9} {extra:13d}")


def main():
    parser = argparse.ArgumentParser(description="Porównuje wyniki agentów z tabelami adapterów")
    parser.add_argument("db", help="data.db z wynikami agentów")
    print_report(coverage(parser.parse_args().db))


if __name__ == "__main__":
    main()
