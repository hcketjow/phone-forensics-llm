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
AGENT_TABLES = ("agent_lokalizacje", "agent_osoby")


def fix(database_path):
    db = sqlite3.connect(database_path)
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    targets = [(table, column) for table, cols in COLUMNS.items() if table in tables for column in cols]
    targets += [(table, "time_utc") for table in AGENT_TABLES if table in tables]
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
