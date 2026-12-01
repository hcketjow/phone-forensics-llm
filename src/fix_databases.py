import argparse
import json
import os
import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import agent_clusters
from adapters import PROJECT_DIR
from collect_extracted_data import exif_gps
from contact_names import assign_contact_names
from databases import table_columns, table_exists
from file_times import correct_file_times
from geo import device_zone, plausible_point
from timeutil import WEBKIT_EPOCH_OFFSET_S
from translation import TlumaczLLM, suspicious, translate_table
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


def fix_photo_times(db):
    reference = device_zone(db)
    zone, fixed = ZoneInfo(reference["zone"]) if reference else timezone.utc, 0
    tables = [name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND (name IN ('photos', 'image_analysis', 'detections') OR name LIKE 'agent_%')")]
    for artifact, path, stored in db.execute("SELECT artifact, path, taken_utc FROM photos WHERE taken_utc IS NOT NULL").fetchall():
        taken = exif_gps(path if os.path.isabs(path) else os.path.join(PROJECT_DIR, path))[2]
        if not taken:
            continue
        correct = datetime.strptime(taken[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=zone).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        if stored == correct:
            continue
        for table in tables:
            columns = table_columns(db, table)
            column = "taken_utc" if "taken_utc" in columns else "time_utc"
            if column in columns and "artifact" in columns:
                fixed += db.execute(f"UPDATE {table} SET {column} = ? WHERE artifact = ? AND {column} = ?", (correct, artifact, stored)).rowcount
    return fixed


def fix_translations(db):
    fixed = 0
    for table, column in (("messages", "body"), ("transcriptions", "text"), ("image_analysis", "description")):
        if table_exists(db, table) and "translation_status" in table_columns(db, table):
            for rowid, original, translated in db.execute(f"SELECT rowid, {column}, translated_text FROM {table} "
                                                           "WHERE translated_text IS NOT NULL OR translation_status = 'odrzucone: wstawiony znacznik'").fetchall():
                if translated is None or suspicious(original, translated):
                    db.execute(f"UPDATE {table} SET translated_text = NULL, translation_model = NULL, translation_status = NULL WHERE rowid = ?", (rowid,))
                    fixed += 1
    return fixed


def fix(database_path):
    db = sqlite3.connect(database_path, timeout=30)
    try:
        with db:
            results = {"daty Chrome": fix_chrome_times(db), "szum GPS": fix_gps_noise(db),
                       "SMS wśród połączeń": fix_sms_calls(db), "nazwy kontaktów": assign_contact_names(db),
                       "czas zdjęć": fix_photo_times(db), "czas plików": correct_file_times(db), "przekłady do powtórzenia": fix_translations(db)}
        if results["przekłady do powtórzenia"]:
            translator = TlumaczLLM()
            for table, column in (("messages", "body"), ("transcriptions", "text"), ("image_analysis", "description")):
                translate_table(db, translator, table, column)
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
