import argparse
import json
import sqlite3

import agent_clusters
from contact_names import assign_contact_names
from databases import table_exists
from geo import device_zone, plausible_point
from timeutil import WEBKIT_EPOCH_OFFSET_S
from unified import build_or_warn

CHROME_TIMES = {"browser_history": ("time_utc",), "searches": ("time_utc",), "downloads": ("time_utc",),
                "saved_logins": ("created_utc",), "cookies": ("created_utc", "last_access_utc"),
                "agent_lokalizacje": ("time_utc",), "agent_osoby": ("time_utc",)}
GPS_SOURCE = "GPS HAL - MediaTek last known fix (data/vendor/gps/mtkgps.dat), bez znacznika czasu"
MESSAGE_LOG_TYPES = (200, 300)


def fix_chrome_times(db):
    return sum(db.execute(f"UPDATE {table} SET {column} = datetime(strftime('%s', {column}) - ?, 'unixepoch') "
                          f"WHERE {column} > '2200'", (WEBKIT_EPOCH_OFFSET_S,)).rowcount
               for table, columns in CHROME_TIMES.items() if table_exists(db, table) for column in columns)


def fix_gps_noise(db):
    reference = device_zone(db)
    evidence = db.execute("SELECT latitude, longitude FROM locations WHERE latitude IS NOT NULL AND source NOT LIKE 'GPS HAL%' "
                          "AND reliability IN ('fizyczna', 'aktywność użytkownika')").fetchall()
    rejected = 0
    for rowid, latitude, longitude in db.execute(
            "SELECT rowid, latitude, longitude FROM locations WHERE source = ?", (GPS_SOURCE,)).fetchall():
        plausible, why = plausible_point(latitude, longitude, reference, evidence)
        db.execute("UPDATE locations SET source = source || '; ' || ? WHERE rowid = ?", (why, rowid))
        if not plausible:
            db.execute("UPDATE locations SET reliability = 'szum dekodera', place = 'odrzucone trafienie dekodera' "
                       "WHERE rowid = ?", (rowid,))
            rejected += 1
    return rejected


def fix_sms_calls(db):
    artifacts = set()
    for table in ("app_data", "events"):
        for artifact, data in db.execute(f"SELECT artifact, data FROM {table} WHERE artifact LIKE '%calllog_db__calls:%'"):
            try:
                if json.loads(data).get("logtype") in MESSAGE_LOG_TYPES:
                    artifacts.add((artifact,))
            except (TypeError, ValueError, AttributeError):
                continue
    return sum(db.executemany(f"DELETE FROM {table} WHERE artifact = ?", artifacts).rowcount
               for table in ("calls", "agent_polaczenia") if table_exists(db, table) and artifacts)


def fix(database_path):
    db = sqlite3.connect(database_path, timeout=30)
    try:
        with db:
            results = {"daty Chrome": fix_chrome_times(db), "szum GPS": fix_gps_noise(db),
                       "SMS wśród połączeń": fix_sms_calls(db), "nazwy kontaktów": assign_contact_names(db)}
        clustered = table_exists(db, "agent_tozsamosci")
    finally:
        db.close()
    if clustered:
        agent_clusters.run(database_path)
        build_or_warn(database_path)
    print(f"{database_path}: {results}")


def main():
    parser = argparse.ArgumentParser(description="Naprawia istniejące bazy bez ponownej ekstrakcji (można uruchamiać wielokrotnie)")
    parser.add_argument("db", nargs="+", help="data.db zmieniana w miejscu – zrób kopię")
    for path in parser.parse_args().db:
        fix(path)


if __name__ == "__main__":
    main()
