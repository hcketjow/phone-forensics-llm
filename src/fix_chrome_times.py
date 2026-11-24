"""Naprawa dat Chrome w istniejącej bazie data.db bez ponownej ekstrakcji.

Przed poprawką adapterów (webkit_utc) czas Chrome – mikrosekundy od 1601-01-01 – był liczony jak
czas Unixa, co dawało daty z roku ~2395. Błąd jest dokładnie odwracalny: zła data = poprawna data
+ 11 644 473 600 s. Skrypt poprawia tylko daty późniejsze niż rok 2200, więc można go uruchomić
wielokrotnie. Kolumny z błędem: historia, wyszukiwania, pobrania, zapisane loginy i ciasteczka
Chrome (wiersze innych przeglądarek mają poprawne daty i nie spełniają warunku).
"""
import argparse
import sqlite3

from timeutil import WEBKIT_EPOCH_OFFSET_S

COLUMNS = {
    "browser_history": ("time_utc",),
    "searches": ("time_utc",),
    "downloads": ("time_utc",),
    "saved_logins": ("created_utc",),
    "cookies": ("created_utc", "last_access_utc"),
}
# Wzmianki agentów z historii przeglądarki dziedziczą czas z browser_history.
AGENT_TABLES = ("agent_lokalizacje", "agent_osoby")


def fix(database_path):
    db = sqlite3.connect(database_path)
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    targets = [(t, c) for t, cols in COLUMNS.items() if t in tables for c in cols]
    targets += [(t, "time_utc") for t in AGENT_TABLES if t in tables]
    total = 0
    for table, column in targets:
        changed = db.execute(
            f"UPDATE {table} SET {column} = datetime(strftime('%s', {column}) - ?, 'unixepoch') "
            f"WHERE {column} > '2200'", (WEBKIT_EPOCH_OFFSET_S,)).rowcount
        total += changed
        print(f"  {table}.{column:16} {changed} dat poprawionych")
    db.commit()
    db.close()
    return total


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("db", help="baza data.db do naprawy (zmieniana w miejscu – zrób kopię)")
    args = parser.parse_args()
    print(f"Razem: {fix(args.db)}")


if __name__ == "__main__":
    main()
