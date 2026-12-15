import argparse
import configparser
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import av
import av.error
import magic
try:
    import reverse_geocoder
except ImportError:
    reverse_geocoder = None

from adapters import ADAPTERS, APP_NAMES, FINAL_ADAPTERS, MESSENGERS, OptionalTable, TABLES, VIEWS
from config import RESULTS_DIR
from databases import FTS_SUFFIXES
from file_artifacts import (
    TOKEN, cluster_times, image_gps, ims_log_events, maps_cache_points, maps_route_points,
    maps_storage_points, mtk_last_fix, service_start_times, video_gps,
)
from contact_names import assign_contact_names
from file_times import correct_file_times
from geo import plausible_point, zone_reference
from timeutil import to_utc, webkit_to_utc
from transcription import Transcriber
from translation import TRANSLATED_COLUMNS, Translator

APP_DIRS = ["data/data/", "data/user/0/", "data/user_de/0/", "Android/data/", "Android/media/"]
CATEGORIES = {
    "databases": ["application/vnd.sqlite3"],
    "images": ["image/"],
    "audio": ["audio/"],
    "videos": ["video/"],
    "documents": ["application/pdf", "application/msword", "application/vnd.openxmlformats-officedocument",
                  "application/vnd.oasis.opendocument"],
    "text": ["text/", "application/json", "application/xml"],
}
TECHNICAL_TABLES = {"android_metadata", "room_master_table"}
TECHNICAL_FILES = {"androidx.work.workdb"}
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
ANDROID_COLLATIONS = ("LOCALIZED", "UNICODE", "PHONEBOOK")
TIME_WORDS = ("time", "date", "timestamp", "created", "modified", "updated", "_at", "expir", "last_")
LATITUDE = ("latitude", "lat", "latitude_e6", "lat_e6", "latitude_e7", "lat_e7")
LONGITUDE = ("longitude", "lon", "lng", "longitude_e6", "lng_e6", "lon_e6", "longitude_e7", "lng_e7", "lon_e7")
MESSAGE_TABLES = {"message", "messages", "msg", "chat_messages", "message_table", "sms"}
CONVERSATION_TABLES = {"chat", "chats", "conversation", "conversations", "threads", "thread", "dialogs", "participants"}
MEDIA_JUNK = ("/faceeff/", "/thumbnails/", "/.thumbnails/", "/downloadable/", "/wallpaper",
              "/cache/", "/code_cache/", "/stickers", "/emoji", "/app_webview/",
              "/splashscreen", "/avatar")
VOICE_EXTENSIONS = (".opus", ".m4a", ".aac", ".amr", ".ogg", ".mp3", ".wav", ".3gp")
USER_STORAGE = ("/media/0/", "/emulated/0/", "/sdcard/")
NOT_USER = ("/Android/data/", "/Android/obb/", "/Music/Samsung/", "/hidden/")
LOCATION_RELIABILITY = (
    ("szum dekodera", ("fałszywe trafienie dekodera",)),
    ("fizyczna", ("Photo EXIF", "Video GPS", "media GPS", "GPS HAL", "device position")),
    ("aktywność użytkownika", ("search history",)),
    ("cache / sugestia", ("passive assist", "place cache", "route", "Maps – cache", "cache ")),
)
MAPS_PACKAGE = "com.google.android.apps.maps"
MAPS_CACHE_MAX_BYTES = 64 * 1024 * 1024


def text_or_bytes(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


def connect(database_path):
    connection = sqlite3.connect(database_path, timeout=30)
    connection.text_factory = text_or_bytes
    for collation_name in ANDROID_COLLATIONS:
        connection.create_collation(
            collation_name, lambda left_value, right_value: (left_value > right_value) - (left_value < right_value)
        )
    return connection


def app_from_path(file_path):
    for application_directory in APP_DIRS:
        if application_directory in file_path:
            return file_path.split(application_directory, 1)[1].split("/")[0]
    return ""


def category_of(mime_type):
    for category_name, mime_prefixes in CATEGORIES.items():
        if any(mime_type.startswith(prefix) for prefix in mime_prefixes):
            return category_name
    return "other"


class Collector:
    def __init__(self, extraction_dir, output_path, raw_path):
        self.extraction_dir, self.output_path = extraction_dir, output_path
        self.database = connect(output_path)
        self.database.execute("ATTACH DATABASE ? AS raw", (raw_path,))
        self.database.execute("CREATE TABLE files (path TEXT, size INTEGER, mime_type TEXT, app TEXT, category TEXT)")
        self.database.execute("CREATE TABLE sources (copy_table TEXT, db_file TEXT, app TEXT, original_table TEXT, "
                              "records INTEGER, error TEXT, recovered_rows INTEGER)")
        self.has_pre = False
        self.database.execute("CREATE TABLE device_info (key TEXT, value TEXT, source TEXT)")

    def run(self):
        print("Reading from:", self.extraction_dir)
        print("Writing to:  ", self.output_path)
        for directory, _, file_names in os.walk(self.extraction_dir, onerror=print):
            for name in file_names:
                path = os.path.join(directory, name)
                if not os.path.islink(path):
                    self.add_file(path)
        self.create_views()
        self.database.commit()
        self.database.close()

    def add_file(self, path):
        try:
            mime_type = magic.from_file(path, mime=True)
            size = os.path.getsize(path)
        except OSError as error:
            print("Skipped:", error)
            return
        app, category = app_from_path(path), category_of(mime_type)
        self.database.execute("INSERT INTO files VALUES (?, ?, ?, ?, ?)", (path, size, mime_type, app, category))
        if category == "databases" and not path.endswith(SQLITE_SIDECARS):
            self.copy_database(path, app)
            print("Database:", path)

    def add_source(self, copy_table, path, app, original, records, error, recovered=None):
        self.database.execute("INSERT INTO sources VALUES (?, ?, ?, ?, ?, ?, ?)",
                              (copy_table, path, app, original, records, error, recovered))

    def free_name(self, name):
        candidate, number = name, 2
        while self.database.execute("SELECT 1 FROM raw.sqlite_master WHERE name = ?", (candidate,)).fetchone():
            candidate, number = f"{name}_{number}", number + 1
        return candidate

    def copy_database(self, path, app):
        if os.path.basename(path) in TECHNICAL_FILES:
            return self.add_source(None, path, app, None, None, "technical database – skipped")
        with tempfile.TemporaryDirectory() as temp_dir:
            copy = os.path.join(temp_dir, "copy.db")
            shutil.copy(path, copy)
            has_wal = os.path.exists(path + "-wal")
            if has_wal:
                shutil.copy(path + "-wal", copy + "-wal")
                shutil.copyfile(path, os.path.join(temp_dir, "pre.db"))
            try:
                self.database.execute("ATTACH DATABASE ? AS src", (copy,))
                tables = [row[0] for row in self.database.execute(
                    "SELECT name FROM src.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
            except sqlite3.Error as error:
                self.add_source(None, path, app, None, None, str(error))
                try:
                    self.database.execute("DETACH DATABASE src")
                except sqlite3.Error:
                    pass
                return
            self.has_pre = False
            if has_wal:
                try:
                    self.database.execute("ATTACH DATABASE ? AS pre", (os.path.join(temp_dir, "pre.db"),))
                    self.database.execute("SELECT COUNT(*) FROM pre.sqlite_master").fetchone()
                    self.has_pre = True
                except sqlite3.Error:
                    pass
            for table in tables:
                self.copy_table(path, app, table)
            self.database.commit()
            self.database.execute("DETACH DATABASE src")
            if self.has_pre:
                self.database.execute("DETACH DATABASE pre")
                self.has_pre = False

    def pre_wal_records(self, table):
        if not self.has_pre:
            return 0
        try:
            if not self.database.execute("SELECT 1 FROM pre.sqlite_master WHERE type = 'table' AND name = ?",
                                         (table,)).fetchone():
                return 0
            return self.database.execute(f'SELECT COUNT(*) FROM pre."{table}"').fetchone()[0]
        except sqlite3.Error:
            return 0

    def copy_table(self, path, app, table):
        if table == "android_metadata" and not self.database.execute(
                "SELECT 1 FROM device_info WHERE key = 'language'").fetchone():
            language = self.database.execute("SELECT locale FROM src.android_metadata").fetchone()
            if language:
                self.database.execute("INSERT INTO device_info VALUES ('language', ?, ?)", (language[0], path))
        if table in TECHNICAL_TABLES:
            return self.add_source(None, path, app, table, None, "technical table – skipped")
        try:
            records = self.database.execute(f'SELECT COUNT(*) FROM src."{table}"').fetchone()[0]
            if records == 0 and not self.pre_wal_records(table):
                return self.add_source(None, path, app, table, 0, None)
            new = self.free_name(re.sub(r"\W", "_", f"{app or 'system'}__{os.path.basename(path)}__{table}"))
            self.database.execute(f'CREATE TABLE raw."{new}" AS SELECT * FROM src."{table}"')
            recovered = None
            if self.pre_wal_records(table):
                try:
                    recovered = self.database.execute(f'INSERT INTO raw."{new}" SELECT * FROM pre."{table}" '
                                                      f'EXCEPT SELECT * FROM raw."{new}"').rowcount
                except sqlite3.Error as error:
                    print(f"  pre-WAL rows of {table} not merged: {error}")
            if recovered:
                print(f"  {table}: {recovered} rows recovered from the main file (gone after WAL)")
            self.add_source(new, path, app, table, records + (recovered or 0), None, recovered)
        except sqlite3.Error as error:
            self.add_source(None, path, app, table, None, str(error))

    def create_views(self):
        for category in list(CATEGORIES) + ["other"]:
            self.database.execute(f"CREATE VIEW {category} AS SELECT * FROM files WHERE category = '{category}'")
        self.database.execute("""CREATE VIEW voice_notes AS SELECT * FROM files WHERE category = 'audio'
            AND (path LIKE '%Voice Notes%' OR path LIKE '%/PTT-%' OR path LIKE '%Telegram Audio%')""")
        self.database.execute("""CREATE VIEW apps_with_data AS SELECT app, COUNT(DISTINCT db_file) AS databases,
            COUNT(copy_table) AS tables, SUM(records) AS records
            FROM sources WHERE records > 0 GROUP BY app ORDER BY records DESC""")


def table_kind(name, columns, time_column):
    lower = {column.lower() for column in columns}
    if "fts" in name.lower() and name.lower().endswith(FTS_SUFFIXES):
        return "full-text index (FTS) – copy of text from another table, may contain deleted data"
    if len(lower) <= 3 and ({"key", "value"} <= lower or {"name", "value"} <= lower or {"key", "val"} <= lower):
        return "key-value (settings, metadata)"
    if time_column:
        return "timestamped events"
    return "data without timestamps"


def strings_in_bytes(data, minimum=6, limit=10):
    return [text.decode("utf-8", "replace")[:120]
            for text in re.findall(rb"[\x20-\x7e\xc2-\xf4\x80-\xbf]{%d,}" % minimum, data)[:limit]]


def to_json_value(value):
    if not isinstance(value, bytes):
        return value
    try:
        text = value.decode("utf-8")
        if text.isprintable() and len(text) <= 2000:
            return text
    except UnicodeDecodeError:
        pass
    return {"blob_bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()[:16],
            "strings": strings_in_bytes(value)}


def record_json(record):
    return json.dumps({key: to_json_value(value) for key, value in record.items()}, ensure_ascii=False, default=str)


def record_summary(record, limit=3):
    texts = [value for value in record.values() if isinstance(value, str) and 2 < len(value) <= 150
             and re.search(r"[^\W\d_]", value) and not TOKEN.fullmatch(value)]
    return " | ".join(texts[:limit]) or None


def find_column(columns, patterns):
    suffixes = tuple("_" + pattern for pattern in patterns)
    return next((column for column in columns if column.lower() in patterns or column.lower().endswith(suffixes)), None)


def location_reliability(source, time_column):
    if time_column == "WhatsApp message time":
        return "aktywność użytkownika"
    text = source or ""
    for tier, needles in LOCATION_RELIABILITY:
        if any(needle in text for needle in needles):
            return tier
    return "nieokreślona"


def media_app(path, app):
    if app:
        return app
    lowered_path = path.lower()
    if "/dcim/camera" in lowered_path:
        return "Camera (DCIM)"
    if "/screenshots" in lowered_path:
        return "Screenshots"
    if "/dcim/" in lowered_path:
        return "Camera (DCIM)"
    return "other"


def file_mtime_utc(path):
    try:
        return datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except OSError:
        return None


def exif_gps(path):
    try:
        out = subprocess.run(
            ["exiftool", "-n", "-s3", "-GPSLatitude", "-GPSLongitude", "-DateTimeOriginal", path],
            capture_output=True, text=True, timeout=20).stdout.splitlines()
    except FileNotFoundError:
        return image_gps(path)
    except subprocess.SubprocessError:
        return None, None, None
    out += [""] * (3 - len(out))
    try:
        latitude = float(out[0]) if out[0] else None
        longitude = float(out[1]) if out[1] else None
    except ValueError:
        latitude = longitude = None
    taken = out[2].replace(":", "-", 2) if out[2] else None
    return latitude, longitude, taken


def audio_duration(path):
    try:
        with av.open(path) as container:
            duration = getattr(container, "duration", None)
            return round(duration / av.time_base) if duration else None
    except (av.error.FFmpegError, OSError, ValueError):
        return None


def is_user_media(path):
    if not any(part in path for part in USER_STORAGE):
        return False
    return not any(part in path for part in NOT_USER) or app_from_path(path) in MESSENGERS


def export_copy(path, folder, used):
    os.makedirs(folder, exist_ok=True)
    stem, extension = os.path.splitext(os.path.basename(path))
    name, number = stem + extension, 2
    while name in used:
        name, number = f"{stem}_{number}{extension}", number + 1
    used.add(name)
    target = os.path.join(folder, name)
    shutil.copyfile(path, target)
    file_stat = os.stat(path)
    os.utime(target, (file_stat.st_atime, file_stat.st_mtime))
    return target


class Merger:
    def __init__(self, path, raw_path=None, export_dir=None):
        self.export_dir = export_dir
        self.database, self.source_schema = connect(path), "main"
        if raw_path:
            self.database.execute("ATTACH DATABASE ? AS raw", (raw_path,))
            self.source_schema = "raw"
        self.database.create_function("utc", 1, to_utc, deterministic=True)
        self.database.create_function("webkit_utc", 1, webkit_to_utc, deterministic=True)
        self.database.execute("CREATE INDEX IF NOT EXISTS files_path ON files (path)")
        for table, columns in TABLES.items():
            self.database.execute(f"DROP TABLE IF EXISTS {table}")
            self.database.execute(f"CREATE TABLE {table} ({columns})")
        self.used = {}
        self._record_ids = {}

    def mark_used(self, copy, common_table):
        self.used.setdefault(copy, set()).add(common_table)

    def run(self):
        for description, step in [("Installed apps", self.installed_apps),
                                  ("Messengers", self.find_messengers),
                                  ("Adapters", lambda: self.run_adapters(ADAPTERS)),
                                  ("Attachments", self.match_files),
                                  ("Locations", self.merge_locations),
                                  ("Google Maps caches", self.merge_maps_locations),
                                  ("Google Maps route requests", self.merge_maps_routes),
                                  ("Photos and voices", self.merge_photos_and_voices),
                                  ("File times", self.correct_times),
                                  ("GPS in photos, videos and MediaStore", self.merge_media_gps),
                                  ("GPS HAL last known fix", self.merge_gps_hal_fix),
                                  ("Device state (boots, network)", self.merge_device_state),
                                  ("Bluetooth", self.merge_bluetooth),
                                  ("Final adapters", lambda: self.run_adapters(FINAL_ADAPTERS)),
                                  ("Location reliability and locality", self.finalize_locations),
                                  ("App names and media files", self.fill_app_names_and_media),
                                  ("Table catalog", self.catalog_tables),
                                  ("Remaining data into catch-all tables", self.collect_remaining),
                                  ("Contact names", self.assign_contact_names)]:
            print(f"\n{description}:")
            step()
        prefix = self.extraction_prefix().replace("'", "''")
        for view, sql in VIEWS.items():
            self.database.execute(f"DROP VIEW IF EXISTS {view}")
            self.database.execute(f"CREATE VIEW {view} AS {sql.replace('{prefix}', prefix)}")
        self.database.commit()
        print("\nCommon tables:")
        for table in TABLES:
            print(f"  {table:25} {self.database.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]}")
        self.database.close()

    def record_id(self, copy):
        if copy not in self._record_ids:
            choice = "rowid"
            if not copy.startswith("missing_"):
                columns = self.columns(copy)
                for candidate in ("_id", "id"):
                    if candidate in columns and self.database.execute(
                            f'SELECT COUNT(DISTINCT "{candidate}") = COUNT(*) FROM {self.source_schema}."{copy}"').fetchone()[0]:
                        choice = candidate
                        break
            self._record_ids[copy] = choice
        return self._record_ids[copy]

    def columns(self, copy):
        return [row[1] for row in self.database.execute(f'PRAGMA {self.source_schema}.table_info("{copy}")')]

    def extraction_prefix(self):
        paths = [row[0] for row in self.database.execute("SELECT path FROM files")]
        return os.path.commonpath(paths).rstrip("/") + "/" if paths else ""

    def one(self, sql, *params):
        row = self.database.execute(sql, params).fetchone()
        return row[0] if row else None

    def copies(self, original_table, files):
        return [(copy_table, db_file, app) for copy_table, db_file, app in self.database.execute(
            "SELECT copy_table, db_file, app FROM sources WHERE copy_table IS NOT NULL AND original_table = ?",
            (original_table,)) if os.path.basename(db_file) in files]

    def copy_from_file(self, db_file, table):
        name = table.table if isinstance(table, OptionalTable) else table
        row = self.database.execute("SELECT copy_table FROM sources WHERE db_file = ? AND original_table = ? "
                                    "AND copy_table IS NOT NULL", (db_file, name)).fetchone()
        if row:
            return row[0]
        if isinstance(table, OptionalTable):
            self.database.execute(f"CREATE TEMP TABLE IF NOT EXISTS missing_{name} ({table.columns})")
            return f"missing_{name}"
        return None

    def execute(self, description, sql):
        try:
            print(f"  {description:45} {self.database.execute(sql).rowcount} records")
        except sqlite3.Error as error:
            print(f"  {description:45} ERROR: {error}")

    def run_adapters(self, adapters):
        for adapter in adapters:
            first, *others = adapter.tables
            for copy, db_file, app in self.copies(adapter.tables[first], adapter.files):
                names = {first: copy, "app": APP_NAMES.get(app, app),
                         "file": db_file.replace("'", "''"), "db": os.path.basename(db_file)}
                for alias in others:
                    names[alias] = self.copy_from_file(db_file, adapter.tables[alias])
                if None in names.values():
                    continue
                for alias in adapter.tables:
                    names[alias + "_id"] = self.record_id(names[alias])
                sql = adapter.sql.format(**names)
                if adapter.target:
                    target = adapter.target.split()[0]
                else:
                    match = re.search(r"(?:UPDATE|DELETE FROM) (\w+)", adapter.sql)
                    if match is None:
                        raise ValueError(f"Adapter SQL has no UPDATE or DELETE target: {adapter.sql}")
                    target = match.group(1)
                for alias in adapter.tables:
                    self.mark_used(names[alias], target)
                self.execute(f"{adapter.description} – {names['app']}",
                             f"INSERT INTO {adapter.target} {sql}" if adapter.target else sql)

    def fill_app_names_and_media(self):
        for table in ("app_usage", "permission_access"):
            updated = self.database.execute(f"""UPDATE {table} SET app_name = a.name FROM installed_apps a
                                    WHERE a.package = {table}.package AND a.name IS NOT NULL""").rowcount
            print(f"  {table + ' – app names':45} {updated} records")
        self.match_files("media", "device_path", "path_in_extraction")

    def collect_remaining(self):
        skipped, counts = 0, {"events": 0, "settings": 0, "app_data": 0}
        for copy, app, db_file, original, records, kind, time_col, used_in in self.database.execute(
                "SELECT copy_table, app, db_file, original_table, records, kind, time_column, used_in "
                "FROM table_catalog").fetchall():
            if kind.startswith("full-text") and not original.lower().endswith("_content"):
                skipped += records
                continue
            source, columns = f"{os.path.basename(db_file)} / {original}", self.columns(copy)
            key = next((column for column in columns if column.lower() in ("key", "name")), None)
            for record_id, *values in self.database.execute(f'SELECT {self.record_id(copy)}, * FROM {self.source_schema}."{copy}"'):
                record, artifact = dict(zip(columns, values)), f"{copy}:{record_id}"
                if kind.startswith("key-value"):
                    rest = {column_name: to_json_value(value) for column_name, value in record.items() if column_name != key}
                    value = next(iter(rest.values())) if len(rest) == 1 else rest
                    if isinstance(value, dict):
                        value = json.dumps(value, ensure_ascii=False)
                    table, row = "settings", (app, source, record[key], value, artifact)
                elif time_col and not used_in:
                    table, row = "events", (to_utc(record[time_col]), app, source, time_col,
                                            record_summary(record), record_json(record), artifact)
                else:
                    table, row = "app_data", (app, source, kind, used_in, record_summary(record),
                                              record_json(record), artifact)
                self.database.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(row))})", row)
                counts[table] += 1
        total = self.one("SELECT COALESCE(SUM(records), 0) FROM table_catalog")
        for table, count in counts.items():
            print(f"  {table:45} {count} records")
        status = "OK" if total == sum(counts.values()) + skipped else "MISMATCH"
        print(f"  {'check: copied records = collected + FTS skipped':45} "
              f"{total} = {sum(counts.values())} + {skipped} -> {status}")

    def catalog_tables(self):
        for copy, app, db_file, original, records in self.database.execute(
                "SELECT copy_table, app, db_file, original_table, records FROM sources "
                "WHERE copy_table IS NOT NULL").fetchall():
            columns = self.columns(copy)
            best, best_key = (None, 0, None, None), (False, 0)
            for column in columns:
                if any(word in column.lower() for word in TIME_WORDS):
                    count, oldest, newest = self.database.execute(
                        f'SELECT COUNT(utc("{column}")), MIN(utc("{column}")), MAX(utc("{column}")) FROM "{copy}"').fetchone()
                    key = ("expir" not in column.lower(), count)
                    if count and key > best_key:
                        best, best_key = (column, count, oldest, newest), key
            self.database.execute("INSERT INTO table_catalog VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                copy, app, db_file, original, records, ", ".join(columns),
                table_kind(original, columns, best[0]), best[0], best[2], best[3],
                ", ".join(sorted(self.used.get(copy, ())))))
        with_time, merged = self.database.execute(
            "SELECT SUM(oldest_utc IS NOT NULL), SUM(used_in != '') FROM table_catalog").fetchone()
        print(f"  {'tables with a time range':45} {with_time}")
        print(f"  {'tables used in common tables':45} {merged}")

    def installed_apps(self):
        for (path,) in self.database.execute("SELECT path FROM files WHERE path LIKE '%/system/packages.list'").fetchall():
            try:
                with open(path, encoding="utf-8", errors="replace") as packages_file:
                    for fields in (line.split() for line in packages_file):
                        if len(fields) >= 2:
                            self.database.execute("INSERT INTO installed_apps (package, uid, source_file) VALUES (?, ?, ?)",
                                                  (fields[0], fields[1], path))
            except OSError as error:
                print(f"  packages.list: ERROR {error}")
        print(f"  {'packages.list':45} {self.one('SELECT COUNT(*) FROM installed_apps')} apps")

    def find_messengers(self):
        found = {package: "list" for package in MESSENGERS if self.one("SELECT 1 FROM files WHERE app = ?", package)}
        tables = {}
        for app, table in self.database.execute("SELECT app, lower(original_table) FROM sources WHERE records > 0"):
            tables.setdefault(app, set()).add(table)
        for app, names in tables.items():
            if app and names & MESSAGE_TABLES and names & CONVERSATION_TABLES:
                found[app] = "list + schema" if app in found else "schema"
        have_list = self.one("SELECT 1 FROM installed_apps")
        for package, how in sorted(found.items()):
            installed = ("unknown (no packages.list)" if not have_list else
                         "yes" if self.one("SELECT 1 FROM installed_apps WHERE package = ?", package)
                         else "no (leftover data)")
            records = self.one("SELECT COALESCE(SUM(records), 0) FROM sources WHERE app = ?", package)
            self.database.execute("INSERT INTO messengers VALUES (?, ?, ?, ?, ?, ?)", (
                package, MESSENGERS.get(package, package), how, installed,
                self.one("SELECT COUNT(*) FROM files WHERE app = ?", package), records))
            print(f"  {MESSENGERS.get(package, package):30} detected by: {how:14} installed: {installed:22} "
                  f"records: {records}")

    def assign_contact_names(self):
        for table, count in assign_contact_names(self.database).items():
            print(f"  {table:45} {count} records with a contact name")

    def match_files(self, table="messages", column="attachment", target="attachment_in_extraction"):
        by_name = {}
        for (path,) in self.database.execute("SELECT path FROM files"):
            by_name.setdefault(os.path.basename(path), []).append(path)
        missing = 0
        for rowid, device_path in self.database.execute(
                f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall():
            candidates = by_name.get(os.path.basename(device_path), [])
            matches = ([candidate for candidate in candidates if candidate.endswith(device_path.lstrip("/"))]
                       or [candidate for candidate in candidates if candidate.endswith("/" + "/".join(device_path.split("/")[-2:]))])
            if matches:
                self.database.execute(f"UPDATE {table} SET {target} = ? WHERE rowid = ?", (matches[0], rowid))
            else:
                missing += 1
        print(f"  {table + ' – no file in extraction':45} {missing}")

    def merge_locations(self):
        for (copy, app) in self.database.execute(
                "SELECT copy_table, app FROM sources WHERE copy_table IS NOT NULL").fetchall():
            columns = self.columns(copy)
            latitude, longitude = find_column(columns, LATITUDE), find_column(columns, LONGITUDE)
            if not latitude or not longitude:
                continue
            time_col = next((column for column in columns if "time" in column.lower() or "date" in column.lower()), None)
            divisor = 1e7 if latitude.lower().endswith("e7") else 1e6 if latitude.lower().endswith("e6") else 1
            time_sql, rows = (f'"{time_col}"' if time_col else "NULL"), []
            for record_id, latitude_value, longitude_value, time_value in self.database.execute(
                    f'SELECT {self.record_id(copy)}, "{latitude}", "{longitude}", {time_sql} FROM "{copy}"'):
                try:
                    latitude_value, longitude_value = float(latitude_value) / divisor, float(longitude_value) / divisor
                except (TypeError, ValueError):
                    continue
                if -90 <= latitude_value <= 90 and -180 <= longitude_value <= 180 and (latitude_value, longitude_value) != (0, 0):
                    rows.append((to_utc(time_value), latitude_value, longitude_value, app, time_col, None if time_value is None else str(time_value), f"{copy}:{record_id}"))
            if rows:
                self.database.executemany("INSERT INTO locations (time_utc, latitude, longitude, app, time_column, "
                                          "raw_time, artifact) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
                self.mark_used(copy, "locations")
                print(f"  {copy[:45]:45} {len(rows)} records (time from column: {time_col or 'none'})")

    def merge_maps_locations(self):
        insert = ("INSERT INTO locations (time_utc, latitude, longitude, app, time_column, raw_time, "
                  "artifact, place, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")

        timed_keys = set()

        for path, app in self.database.execute(
                "SELECT path, app FROM files WHERE app = ? AND path LIKE '%/files/%.cs'",
                (MAPS_PACKAGE,)).fetchall():
            try:
                with open(path, "rb") as cache_file:
                    points = maps_cache_points(cache_file.read())
            except OSError as error:
                print(f"  {os.path.basename(path)[:45]:45} ERROR: {error}")
                continue
            name = os.path.basename(path)
            source = ("Google Maps – search history" if name.startswith("new_recent_history")
                      else "Google Maps – passive assist (location used for nearby suggestions)"
                      if "/passive_assist/" in path else f"Google Maps – cache {name}")
            rows, seen = [], set()
            for latitude, longitude, place, raw_time, offset in points:
                key = (round(latitude, 6), round(longitude, 6), raw_time)
                if key in seen:
                    continue
                seen.add(key)
                if raw_time and to_utc(raw_time):
                    timed_keys.add((round(latitude, 5), round(longitude, 5)))
                rows.append((to_utc(raw_time), latitude, longitude, app, "cache entry timestamp" if raw_time else None,
                             None if raw_time is None else str(raw_time), f"file:{path}@{offset}", place, source))
            self.database.executemany(insert, rows)
            if rows:
                print(f"  {name[:45]:45} {len(rows)} records")

        places = {}

        def take(data, artifact_prefix):
            for feature_id, latitude, longitude, place, offset in maps_storage_points(data):
                if (round(latitude, 5), round(longitude, 5)) in timed_keys:
                    continue
                current = places.get(feature_id)
                if current is None or (current[2] is None and place):
                    places[feature_id] = (latitude, longitude, place, f"{artifact_prefix}@{offset}")

        for (copy,) in self.database.execute(
                "SELECT copy_table FROM sources WHERE copy_table IS NOT NULL AND app = ?",
                (MAPS_PACKAGE,)).fetchall():
            places_before = len(places)
            for record_id, *values in self.database.execute(f'SELECT {self.record_id(copy)}, * FROM {self.source_schema}."{copy}"'):
                for value in values:
                    if isinstance(value, bytes) and len(value) > 32:
                        take(value, f"{copy}:{record_id}")
            if len(places) > places_before:
                self.mark_used(copy, "locations")

        for (path,) in self.database.execute(
                "SELECT path FROM files WHERE app = ? AND path LIKE '%/files/%' "
                "AND path NOT LIKE '%.cs' AND size BETWEEN 32 AND ?",
                (MAPS_PACKAGE, MAPS_CACHE_MAX_BYTES)).fetchall():
            try:
                with open(path, "rb") as cache_file:
                    take(cache_file.read(), f"file:{path}")
            except OSError:
                continue

        self.database.executemany(insert, [
            (None, latitude, longitude, MAPS_PACKAGE, None, None, artifact, place,
             "Google Maps – place cache (places shown or opened in Maps, not proof of a visit)")
            for latitude, longitude, place, artifact in places.values()])
        if places:
            print(f"  {'Maps place caches (all)':45} {len(places)} records (unique places)")

    def device_timezone(self):
        if getattr(self, "_tz", None):
            return self._tz
        self._tz = timezone.utc
        for (path,) in self.database.execute("SELECT path FROM files WHERE path LIKE '%/property/persistent_properties'"):
            try:
                with open(path, "rb") as properties_file:
                    match = re.search(rb"persist\.sys\.timezone[\x00-\x1f]{1,4}([A-Za-z_]+(?:/[A-Za-z_+\-]+)+)", properties_file.read())
                if match:
                    self._tz = ZoneInfo(match.group(1).decode())
                    break
            except (OSError, ZoneInfoNotFoundError):
                continue
        if self._tz is timezone.utc:
            print("  WARNING: phone time zone not found - local log times are treated as UTC")
        return self._tz

    def local_to_utc(self, local):
        if isinstance(local, str):
            try:
                local = datetime.strptime(local[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
        return local.replace(tzinfo=self.device_timezone()).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    def merge_maps_routes(self):
        rows, seen = [], set()
        for copy, app in self.database.execute(
                "SELECT copy_table, app FROM sources WHERE copy_table IS NOT NULL AND app = ?",
                (MAPS_PACKAGE,)).fetchall():
            found = 0
            for record_id, *values in self.database.execute(f'SELECT {self.record_id(copy)}, * FROM {self.source_schema}."{copy}"'):
                for value in values:
                    if not isinstance(value, bytes):
                        continue
                    for role, latitude, longitude, place, raw_time, mode, offset in maps_route_points(value):
                        key = (role, round(latitude, 6), round(longitude, 6), raw_time)
                        if key in seen:
                            continue
                        seen.add(key)
                        travel = f", mode {mode}" if mode else ""
                        if role == "device position":
                            source = ("Google Maps – device position ('Your location') when a route was requested"
                                      if raw_time else "Google Maps – device position ('Your location') in saved "
                                      "navigation, time not stored")
                        else:
                            source = f"Google Maps – route {role} (planned, not proof of a visit)"
                        rows.append((to_utc(raw_time), latitude, longitude, app, "route request time" if raw_time else None,
                                     None if raw_time is None else str(raw_time), f"{copy}:{record_id}@{offset}",
                                     place, source + travel))
                        found += 1
            if found:
                self.mark_used(copy, "locations")
        self.database.executemany("INSERT INTO locations (time_utc, latitude, longitude, app, time_column, raw_time, "
                                  "artifact, place, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        devices = sum(1 for row in rows if "device position" in row[8])
        print(f"  {'route waypoints':45} {len(rows)} records ({devices} device positions, "
              f"{sum(1 for row in rows if 'device position' in row[8] and row[0])} with time)")

    def merge_media_gps(self):
        insert = ("INSERT INTO locations (time_utc, latitude, longitude, app, time_column, raw_time, "
                  "artifact, place, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
        photos = self.database.execute("SELECT taken_utc, file_time_utc, app, name, latitude, longitude, artifact "
                                       "FROM photos WHERE has_gps = 1").fetchall()
        for taken, file_time, app, name, latitude, longitude, artifact in photos:
            self.database.execute(insert, (taken or file_time, latitude, longitude, app,
                                           "EXIF DateTimeOriginal" if taken else "file modified", taken or file_time,
                                           artifact, name, "Photo EXIF GPS"))
        videos = 0
        for path, app in self.database.execute("SELECT path, app FROM files WHERE category = 'videos'").fetchall():
            if any(part in path.lower() for part in MEDIA_JUNK):
                continue
            latitude, longitude = video_gps(path)
            if latitude is None:
                continue
            self.database.execute(insert, (file_mtime_utc(path), latitude, longitude, APP_NAMES.get(app) or media_app(path, app),
                                           "file modified", None, "file:" + path, os.path.basename(path),
                                           "Video GPS (MP4 ©xyz atom)"))
            videos += 1
        media = self.database.execute("""INSERT INTO locations (time_utc, latitude, longitude, app, time_column,
                                    raw_time, artifact, place, source)
                                    SELECT COALESCE(taken_utc, added_utc), latitude, longitude, owner,
                                           CASE WHEN taken_utc IS NOT NULL THEN 'datetaken' ELSE 'date_added' END,
                                           NULL, artifact, name, source || ' – media GPS'
                                    FROM media WHERE latitude IS NOT NULL AND longitude IS NOT NULL""").rowcount
        print(f"  {'photos with EXIF GPS':45} {len(photos)}")
        print(f"  {'camera videos with GPS':45} {videos}")
        print(f"  {'MediaStore entries with GPS':45} {media}")

    def merge_gps_hal_fix(self):
        insert = ("INSERT INTO locations (time_utc, latitude, longitude, app, time_column, raw_time, "
                  "artifact, place, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
        zone = self.device_timezone()
        reference = zone_reference(str(zone)) if zone is not timezone.utc else None
        evidence = [(latitude, longitude) for latitude, longitude, source in self.database.execute(
            "SELECT latitude, longitude, source FROM locations WHERE latitude IS NOT NULL")
            if location_reliability(source, None) in ("fizyczna", "aktywność użytkownika")]
        kept, rejected = 0, []
        for (path,) in self.database.execute(
                "SELECT path FROM files WHERE path LIKE '%/vendor/gps/mtkgps.dat'").fetchall():
            for latitude, longitude, offset in mtk_last_fix(path):
                plausible, why = plausible_point(latitude, longitude, reference, evidence)
                self.database.execute(insert, (
                    None, latitude, longitude, "system (GPS HAL)", None, None, f"file:{path}@{offset}",
                    "Ostatnia znana pozycja GPS (last known fix)" if plausible else "odrzucone trafienie dekodera",
                    "GPS HAL - MediaTek last known fix (data/vendor/gps/mtkgps.dat), bez znacznika czasu; " + why))
                if plausible:
                    kept += 1
                else:
                    rejected.append((round(latitude, 5), round(longitude, 5), offset))
        print(f"  {'GPS HAL last known fix':45} {kept}")
        if rejected:
            print(f"  {'GPS HAL – false hits (reliability: szum dekodera)':45} {len(rejected)} "
                  f"(lat, lon, offset): {rejected[:5]}{' ...' if len(rejected) > 5 else ''}")

    def merge_device_state(self):
        insert = "INSERT INTO device_state VALUES (?, ?, ?, ?, ?)"
        zone = self.device_timezone()
        previous, repeats = None, []
        for rowid, event in self.database.execute(
                "SELECT rowid, event FROM device_state WHERE event IN ('charger connected', 'charger disconnected') "
                "ORDER BY time_utc, rowid").fetchall():
            if event == previous:
                repeats.append((rowid,))
            previous = event
        self.database.executemany("DELETE FROM device_state WHERE rowid = ?", repeats)
        print(f"  {'charging state changes (repeats removed)':45} {repeats and len(repeats) or 0} removed")
        for (path,) in self.database.execute("SELECT path FROM files WHERE path LIKE '%/log/imscr/imscr.log%'").fetchall():
            try:
                with open(path, encoding="utf-8", errors="replace") as log_file:
                    text = log_file.read()
                modified = datetime.fromtimestamp(os.path.getmtime(path), zone)
            except OSError as error:
                print(f"  {os.path.basename(path):45} ERROR: {error}")
                continue
            events = ims_log_events(text, modified.year, modified.month)
            self.database.executemany(insert, [(self.local_to_utc(when), kind, details, "IMS log (Samsung)",
                                                f"file:{path}:{line}") for when, kind, details, line in events])
            print(f"  {os.path.basename(path):45} {len(events)} events")
        starts = []
        for (path,) in self.database.execute("SELECT path FROM files WHERE path LIKE '%/com.sec.imsservice/files/%.log'"):
            try:
                with open(path, encoding="utf-8", errors="replace") as log_file:
                    starts += service_start_times(log_file.read())
            except OSError:
                continue
        boots = cluster_times(starts)
        self.database.executemany(insert, [(self.local_to_utc(boot_time), "phone started",
                                            "IMS service created (once per boot)", "imsservice logs (Samsung)",
                                            "files:com.sec.imsservice/files/*.log") for boot_time in boots])
        print(f"  {'phone start-ups (imsservice logs)':45} {len(boots)}")

    def merge_photos_and_voices(self):
        counts = {"photos": 0, "voices": 0, "exported photos": 0, "exported voices": 0}
        used = {}
        for path, size, app, category in self.database.execute(
                "SELECT path, size, app, category FROM files WHERE category IN ('images', 'audio')").fetchall():
            name = os.path.basename(path)
            is_voice = category == "audio" and name.lower().endswith(VOICE_EXTENSIONS)
            if any(part in path.lower() for part in MEDIA_JUNK) or (category == "audio" and not is_voice):
                continue
            user = is_user_media(path)
            if is_voice and not user:
                continue
            source_app = ("Gallery trash (deleted by user)" if "/.trash/" in path.lower()
                          else APP_NAMES.get(app) or media_app(path, app))
            exported = None
            if user and self.export_dir:
                folder = os.path.join(self.export_dir, "Voices" if is_voice else "Photos",
                                      re.sub(r"[^\w\-. ()]", "_", source_app))
                try:
                    exported = export_copy(path, folder, used.setdefault(folder, set()))
                    counts["exported voices" if is_voice else "exported photos"] += 1
                except OSError as error:
                    print(f"  export failed: {path}: {error}")
            if is_voice:
                self.database.execute("INSERT INTO voices VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
                    file_mtime_utc(path), source_app, name, path, size, audio_duration(path), exported,
                    "file:" + path))
            else:
                latitude, longitude, taken = exif_gps(path) if source_app.startswith("Camera") else (None, None, None)
                self.database.execute("INSERT INTO photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                    file_mtime_utc(path), self.local_to_utc(taken) if taken else None, source_app, name, path, size, latitude, longitude, int(latitude is not None),
                    exported, "file:" + path))
            counts["voices" if is_voice else "photos"] += 1
        for label, count in counts.items():
            print(f"  {label:45} {count}")

    def correct_times(self):
        corrected = correct_file_times(self.database)
        print(f"  {'file times shifted by the archive, corrected':45} {corrected}")

    def finalize_locations(self):
        rows = self.database.execute("SELECT rowid, source, time_column FROM locations").fetchall()
        self.database.executemany("UPDATE locations SET reliability = ? WHERE rowid = ?",
                                  [(location_reliability(source, time_column), record_id) for record_id, source, time_column in rows])
        tiers = self.database.execute("SELECT reliability, COUNT(*) FROM locations GROUP BY reliability").fetchall()
        for tier, count in sorted(tiers, key=lambda entry: -entry[1]):
            print(f"  {tier or 'brak':45} {count}")
        if reverse_geocoder is None:
            print("  reverse_geocoder not installed - locality skipped (pip install reverse_geocoder)")
            return
        coords = self.database.execute(
            "SELECT rowid, latitude, longitude FROM locations WHERE latitude IS NOT NULL").fetchall()
        if not coords:
            return
        results = reverse_geocoder.search([(latitude, longitude) for _, latitude, longitude in coords], mode=1)
        updates = []
        for (record_id, _, _), place in zip(coords, results):
            parts = [place.get("name"), place.get("admin2"), place.get("cc")]
            updates.append((", ".join(part for part in parts if part), record_id))
        self.database.executemany("UPDATE locations SET locality = ? WHERE rowid = ?", updates)
        print(f"  {'locality (offline reverse geocoding)':45} {len(updates)}")

    def merge_bluetooth(self):
        self.database.execute("DELETE FROM device_info WHERE key LIKE 'bluetooth_%'")
        for (path,) in self.database.execute("SELECT path FROM files WHERE path LIKE '%/bt_config.conf'").fetchall():
            config = configparser.ConfigParser(strict=False, interpolation=None)
            config.optionxform = lambda optionstr: optionstr
            try:
                if not config.read(path, encoding="utf-8"):
                    raise OSError("cannot read the file")
            except (configparser.Error, OSError, UnicodeDecodeError) as error:
                print(f"  bt_config.conf: ERROR {error}")
                continue
            devices = 0
            for section in config.sections():
                fields = dict(config[section])
                if section == "Adapter":
                    for key, name in (("Address", "bluetooth_phone_address"), ("Name", "bluetooth_phone_name")):
                        if key in fields:
                            self.database.execute("INSERT INTO device_info VALUES (?, ?, ?)", (name, fields[key], path))
                elif re.fullmatch(r"[0-9a-f]{2}([:-][0-9a-f]{2}){5}", section, re.IGNORECASE):
                    self.database.execute("INSERT INTO bluetooth_devices VALUES (?, ?, ?, ?, ?, ?, ?)", (
                        section, fields.get("Name"), to_utc(fields.get("Timestamp")), fields.get("DevClass"),
                        fields.get("DevType"), json.dumps(fields, ensure_ascii=False), path))
                    devices += 1
            print(f"  {'bt_config.conf':45} {devices} devices")


def extraction_name(path):
    parts = [part for part in os.path.abspath(path).split(os.sep) if part]
    while len(parts) > 1 and parts[-1].lower() in ("extracted", "extraction", "dump", "data", "fs", "filesystem"):
        parts.pop()
    return re.sub(r"[^\w\-.]", "_", parts[-1]) if parts else "extraction"


def extract(extraction, results=RESULTS_DIR, no_media=False):
    run_dir = os.path.join(results, f"{extraction_name(extraction)}_{datetime.now():%Y-%m-%d_%H%M%S}")
    os.makedirs(run_dir)
    database_path = os.path.join(run_dir, "data.db")
    with tempfile.TemporaryDirectory() as temp_dir:
        raw = os.path.join(temp_dir, "raw.db")
        Collector(extraction, database_path, raw).run()
        Merger(database_path, raw, None if no_media else run_dir).run()
    return run_dir, database_path


def main():
    parser = argparse.ArgumentParser(description="Kopiuje dane z ekstrakcji telefonu do jednej bazy data.db")
    parser.add_argument("extraction", help="folder with the unpacked file-system extraction")
    parser.add_argument("--results", default=RESULTS_DIR, help="where the run folder is created (default: %(default)s)")
    parser.add_argument("--no-media", action="store_true", help="do not copy photos and voices to Photos/ and Voices/")
    parser.add_argument("--transcribe", action="store_true",
                        help="transcribe exported voice recordings with Whisper and save text to data.db")
    parser.add_argument("--translate", action="store_true",
                        help="translate message bodies, transcripts and image descriptions to Polish with Bielik")
    args = parser.parse_args()
    if not os.path.isdir(args.extraction):
        parser.error(f"extraction folder not found: {args.extraction}")
    run_dir, path = extract(args.extraction, args.results, args.no_media)
    if args.transcribe:
        print("\nTranscription (Whisper):")
        Transcriber(path).run()
    if args.translate:
        print("\nTranslation (Bielik via Ollama):")
        translator = Translator()
        connection = sqlite3.connect(path)
        for table, column in TRANSLATED_COLUMNS:
            translator.translate_table(connection, table, column)
        connection.commit()
        connection.close()
    print("\nResult:", run_dir)


if __name__ == "__main__":
    main()
