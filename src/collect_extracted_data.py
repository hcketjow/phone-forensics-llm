"""
Collects everything from an Android file-system extraction into one SQLite database, plus copies of
the user's photos and voice messages:

    python collect_extracted_data.py /path/to/extraction            # results in data/results/
    python collect_extracted_data.py /path/to/extraction --results /other/dir

Output: <results>/<extraction name>_<date_time>/
    data.db   - raw copies of every app table + common tables (messages, calls, locations, device_state...)
                and views (os_czasu, kontekst_lokalizacji, ostatnie_slady, ...)
    Photos/   - user photos (camera, screenshots, downloads, messengers, gallery trash), one folder per source
    Voices/   - voice messages and recordings, one folder per source
The extraction is only read, never modified.
"""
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
import magic
from adapters import ADAPTERS, APP_NAMES, FINAL_ADAPTERS, MESSENGERS, TABLES, VIEWS, OptionalTable
from file_artifacts import (MAPS_PACKAGE, TOKEN, cluster_times, image_gps, ims_log_events, maps_cache_points,
                            maps_route_points, maps_storage_points, service_start_times, video_gps)

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTRACTION_DIR = os.path.join(PROJECT_DIR, "data", "EXTRACTION_FFS_01", "extracted")   # default only
RESULTS_DIR = os.path.join(PROJECT_DIR, "data", "results")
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
FTS_SUFFIXES = ("_content", "_segments", "_segdir", "_docsize", "_stat", "_data", "_idx", "_config")
LATITUDE = ("latitude", "lat", "latitude_e6", "lat_e6", "latitude_e7", "lat_e7")
LONGITUDE = ("longitude", "lon", "lng", "longitude_e6", "lng_e6", "lon_e6", "longitude_e7", "lng_e7", "lon_e7")
MESSAGE_TABLES = {"message", "messages", "msg", "chat_messages", "message_table", "sms"}
CONVERSATION_TABLES = {"chat", "chats", "conversation", "conversations", "threads", "thread", "dialogs", "participants"}

# gallery trash (/.Trash/) is NOT junk: it holds photos the user deleted
MEDIA_JUNK = ("/faceeff/", "/thumbnails/", "/.thumbnails/", "/downloadable/", "/wallpaper",
              "/cache/", "/code_cache/", "/stickers", "/emoji", "/app_webview/",
              "/splashscreen", "/avatar")
VOICE_EXTENSIONS = (".opus", ".m4a", ".aac", ".amr", ".ogg", ".mp3", ".wav", ".3gp")
# What counts as the user's own content (exported to Photos/ and Voices/): files on the user storage,
# outside other apps' Android/data (messengers excepted) - not preloaded sounds or app / system graphics.
USER_STORAGE = ("/media/0/", "/emulated/0/", "/sdcard/")
NOT_USER = ("/Android/data/", "/Android/obb/", "/Music/Samsung/", "/hidden/")


def to_utc(value):
    if value is None or value == "":
        return None
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    try:
        if isinstance(value, (int, float)):
            timestamp = float(value)
            while abs(timestamp) > 1e11:
                timestamp /= 1000
            result = datetime.fromtimestamp(timestamp, timezone.utc)
        else:
            text = str(value).strip()
            try:
                result = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                result = datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
            if result.tzinfo is None:
                result = result.replace(tzinfo=timezone.utc)
            else:
                result = result.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return result.strftime("%Y-%m-%d %H:%M:%S")


def text_or_bytes(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


def connect(path):
    db = sqlite3.connect(path, timeout=30)
    db.text_factory = text_or_bytes
    for name in ANDROID_COLLATIONS:
        db.create_collation(name, lambda a, b: (a > b) - (a < b))
    return db


def app_from_path(path):
    for directory in APP_DIRS:
        if directory in path:
            return path.split(directory, 1)[1].split("/")[0]
    return ""


def category_of(mime_type):
    for name, prefixes in CATEGORIES.items():
        if any(mime_type.startswith(p) for p in prefixes):
            return name
    return "other"


class Collector:
    def __init__(self, extraction_dir, output_path, raw_path):
        self.extraction_dir, self.output_path = extraction_dir, output_path
        self.db = connect(output_path)
        self.db.execute("ATTACH DATABASE ? AS raw", (raw_path,))
        self.db.execute("CREATE TABLE files (path TEXT, size INTEGER, mime_type TEXT, app TEXT, category TEXT)")
        # recovered_rows: rows present in the main db file but no longer in the WAL-applied state
        # (deleted / pruned after the last checkpoint) - added to the same copy table
        self.db.execute("CREATE TABLE sources (copy_table TEXT, db_file TEXT, app TEXT, original_table TEXT, "
                        "records INTEGER, error TEXT, recovered_rows INTEGER)")
        self.has_pre = False
        self.db.execute("CREATE TABLE device_info (key TEXT, value TEXT, source TEXT)")

    def run(self):
        print("Reading from:", self.extraction_dir)
        print("Writing to:  ", self.output_path)
        for directory, _, file_names in os.walk(self.extraction_dir, onerror=print):
            for name in file_names:
                path = os.path.join(directory, name)
                if not os.path.islink(path):
                    self.add_file(path)
        self.create_views()
        self.db.commit()
        self.db.close()

    def add_file(self, path):
        try:
            mime_type = magic.from_file(path, mime=True)
            size = os.path.getsize(path)
        except OSError as error:
            print("Skipped:", error)
            return
        app, category = app_from_path(path), category_of(mime_type)
        self.db.execute("INSERT INTO files VALUES (?, ?, ?, ?, ?)", (path, size, mime_type, app, category))
        if category == "databases" and not path.endswith(SQLITE_SIDECARS):
            self.copy_database(path, app)
            print("Database:", path)

    def add_source(self, copy_table, path, app, original, records, error, recovered=None):
        self.db.execute("INSERT INTO sources VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (copy_table, path, app, original, records, error, recovered))

    def free_name(self, name):
        candidate, number = name, 2
        while self.db.execute("SELECT 1 FROM raw.sqlite_master WHERE name = ?", (candidate,)).fetchone():
            candidate, number = f"{name}_{number}", number + 1
        return candidate

    def copy_database(self, path, app):
        if os.path.basename(path) in TECHNICAL_FILES:
            return self.add_source(None, path, app, None, None, "technical database – skipped")
        with tempfile.TemporaryDirectory() as tmp:
            copy = os.path.join(tmp, "copy.db")
            shutil.copy(path, copy)
            has_wal = os.path.exists(path + "-wal")
            if has_wal:
                shutil.copy(path + "-wal", copy + "-wal")
                # second copy of the main file alone = state before the WAL; Android often prunes old
                # rows (battery, permission and usage history...) in the WAL, the main file still has them
                shutil.copyfile(path, os.path.join(tmp, "pre.db"))
            try:
                self.db.execute("ATTACH DATABASE ? AS src", (copy,))
                tables = [r[0] for r in self.db.execute(
                    "SELECT name FROM src.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
            except sqlite3.Error as error:
                self.add_source(None, path, app, None, None, str(error))
                try:
                    self.db.execute("DETACH DATABASE src")
                except sqlite3.Error:
                    pass
                return
            self.has_pre = False
            if has_wal:
                try:
                    self.db.execute("ATTACH DATABASE ? AS pre", (os.path.join(tmp, "pre.db"),))
                    self.db.execute("SELECT COUNT(*) FROM pre.sqlite_master").fetchone()
                    self.has_pre = True
                except sqlite3.Error:
                    pass
            for table in tables:
                self.copy_table(path, app, table)
            self.db.commit()
            self.db.execute("DETACH DATABASE src")
            if self.has_pre:
                self.db.execute("DETACH DATABASE pre")
                self.has_pre = False

    def pre_wal_records(self, table):
        """Rows of `table` in the main file alone (before WAL), 0 if not available."""
        if not self.has_pre:
            return 0
        try:
            if not self.db.execute("SELECT 1 FROM pre.sqlite_master WHERE type = 'table' AND name = ?",
                                   (table,)).fetchone():
                return 0
            return self.db.execute(f'SELECT COUNT(*) FROM pre."{table}"').fetchone()[0]
        except sqlite3.Error:
            return 0

    def copy_table(self, path, app, table):
        if table == "android_metadata" and not self.db.execute(
                "SELECT 1 FROM device_info WHERE key = 'language'").fetchone():
            language = self.db.execute("SELECT locale FROM src.android_metadata").fetchone()
            if language:
                self.db.execute("INSERT INTO device_info VALUES ('language', ?, ?)", (language[0], path))
        if table in TECHNICAL_TABLES:
            return self.add_source(None, path, app, table, None, "technical table – skipped")
        try:
            records = self.db.execute(f'SELECT COUNT(*) FROM src."{table}"').fetchone()[0]
            if records == 0 and not self.pre_wal_records(table):
                return self.add_source(None, path, app, table, 0, None)
            new = self.free_name(re.sub(r"\W", "_", f"{app or 'system'}__{os.path.basename(path)}__{table}"))
            self.db.execute(f'CREATE TABLE raw."{new}" AS SELECT * FROM src."{table}"')
            recovered = None
            if self.pre_wal_records(table):
                try:
                    recovered = self.db.execute(f'INSERT INTO raw."{new}" SELECT * FROM pre."{table}" '
                                                f'EXCEPT SELECT * FROM raw."{new}"').rowcount
                except sqlite3.Error as error:      # schema changed in the WAL - keep the current state only
                    print(f"  pre-WAL rows of {table} not merged: {error}")
            if recovered:
                print(f"  {table}: {recovered} rows recovered from the main file (gone after WAL)")
            self.add_source(new, path, app, table, records + (recovered or 0), None, recovered)
        except sqlite3.Error as error:
            self.add_source(None, path, app, table, None, str(error))

    def create_views(self):
        for category in list(CATEGORIES) + ["other"]:
            self.db.execute(f"CREATE VIEW {category} AS SELECT * FROM files WHERE category = '{category}'")
        self.db.execute("""CREATE VIEW voice_notes AS SELECT * FROM files WHERE category = 'audio'
            AND (path LIKE '%Voice Notes%' OR path LIKE '%/PTT-%' OR path LIKE '%Telegram Audio%')""")
        self.db.execute("""CREATE VIEW apps_with_data AS SELECT app, COUNT(DISTINCT db_file) AS databases,
            COUNT(copy_table) AS tables, SUM(records) AS records
            FROM sources WHERE records > 0 GROUP BY app ORDER BY records DESC""")


def table_kind(name, columns, time_column):
    lower = {c.lower() for c in columns}
    if "fts" in name.lower() and name.lower().endswith(FTS_SUFFIXES):
        return "full-text index (FTS) – copy of text from another table, may contain deleted data"
    if len(lower) <= 3 and ({"key", "value"} <= lower or {"name", "value"} <= lower or {"key", "val"} <= lower):
        return "key-value (settings, metadata)"
    if time_column:
        return "timestamped events"
    return "data without timestamps"


def strings_in_bytes(data, minimum=6, limit=10):
    return [t.decode("utf-8", "replace")[:120]
            for t in re.findall(rb"[\x20-\x7e\xc2-\xf4\x80-\xbf]{%d,}" % minimum, data)[:limit]]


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
    return json.dumps({k: to_json_value(v) for k, v in record.items()}, ensure_ascii=False, default=str)


def record_summary(record, limit=3):
    texts = [v for v in record.values() if isinstance(v, str) and 2 < len(v) <= 150
             and re.search(r"[^\W\d_]", v) and not TOKEN.fullmatch(v)]
    return " | ".join(texts[:limit]) or None


def number_key(text):
    digits = re.sub(r"\D", "", str(text or "").split("@")[0])
    return digits[-9:] if len(digits) >= 7 else None


def find_column(columns, patterns):
    return next((c for c in columns if c.lower() in patterns or c.lower().endswith(tuple("_" + p for p in patterns))), None)


def media_app(path, app):
    if app:
        return app
    low = path.lower()
    if "/dcim/camera" in low:
        return "Camera (DCIM)"
    if "/screenshots" in low:
        return "Screenshots"
    if "/dcim/" in low:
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
        return image_gps(path)          # exiftool not installed - read EXIF with Pillow
    except subprocess.SubprocessError:
        return None, None, None
    out += [""] * (3 - len(out))
    try:
        lat = float(out[0]) if out[0] else None
        lon = float(out[1]) if out[1] else None
    except ValueError:
        lat = lon = None
    taken = out[2].replace(":", "-", 2) if out[2] else None
    return lat, lon, taken


def audio_duration(path):
    """Seconds, read with PyAV (already a dependency) - no external ffprobe needed."""
    try:
        with av.open(path) as container:
            return round(container.duration / av.time_base) if container.duration else None
    except (av.FFmpegError, OSError, ValueError):
        return None


def is_user_media(path):
    """True for the user's own photos / recordings: on the user storage, outside NOT_USER - except a
    messenger's own Android/data folder (Telegram keeps received media there). App-private dirs
    (data/data/...) hold UI graphics, not user media."""
    if not any(part in path for part in USER_STORAGE):
        return False
    return not any(part in path for part in NOT_USER) or app_from_path(path) in MESSENGERS


def export_copy(path, folder, used):
    """Copy `path` into `folder` (created on demand) under a free name; keeps the modification time.
    `used` = names already taken in this folder. Returns the new path."""
    os.makedirs(folder, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(path))
    name, n = stem + ext, 2
    while name in used:
        name, n = f"{stem}_{n}{ext}", n + 1
    used.add(name)
    target = os.path.join(folder, name)
    shutil.copyfile(path, target)
    stat = os.stat(path)
    os.utime(target, (stat.st_atime, stat.st_mtime))
    return target


class Merger:
    def __init__(self, path, raw_path=None, export_dir=None):
        self.export_dir = export_dir      # where Photos/ and Voices/ are created (None = no copies)
        self.db, self.S = connect(path), "main"
        if raw_path:
            self.db.execute("ATTACH DATABASE ? AS raw", (raw_path,))
            self.S = "raw"
        self.db.create_function("utc", 1, to_utc, deterministic=True)
        self.db.execute("CREATE INDEX IF NOT EXISTS files_path ON files (path)")
        for table, columns in TABLES.items():
            self.db.execute(f"DROP TABLE IF EXISTS {table}")
            self.db.execute(f"CREATE TABLE {table} ({columns})")
        self.used = {}
        self._record_ids = {}

    def mark_used(self, copy, common_table):
        self.used.setdefault(copy, set()).add(common_table)

    def run(self):
        for description, step in [("Installed apps", self.installed_apps),
                                  ("Messengers", self.find_messengers),
                                  ("Adapters", lambda: self.run_adapters(ADAPTERS)),
                                  ("Contact names", self.assign_contact_names),
                                  ("Attachments", self.match_files),
                                  ("Locations", self.merge_locations),
                                  ("Google Maps caches", self.merge_maps_locations),
                                  ("Google Maps route requests", self.merge_maps_routes),
                                  ("Photos and voices", self.merge_photos_and_voices),
                                  ("GPS in photos, videos and MediaStore", self.merge_media_gps),
                                  ("Device state (boots, network)", self.merge_device_state),
                                  ("Bluetooth", self.merge_bluetooth),
                                  ("Final adapters", lambda: self.run_adapters(FINAL_ADAPTERS)),
                                  ("App names and media files", self.fill_app_names_and_media),
                                  ("Table catalog", self.catalog_tables),
                                  ("Remaining data into catch-all tables", self.collect_remaining)]:
            print(f"\n{description}:")
            step()
        prefix = self.extraction_prefix().replace("'", "''")
        for view, sql in VIEWS.items():
            self.db.execute(f"DROP VIEW IF EXISTS {view}")
            self.db.execute(f"CREATE VIEW {view} AS {sql.replace('{prefix}', prefix)}")
        self.db.commit()
        print("\nCommon tables:")
        for table in TABLES:
            print(f"  {table:25} {self.db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]}")
        self.db.close()

    def record_id(self, copy):
        if copy not in self._record_ids:
            choice = "rowid"
            if not copy.startswith("missing_"):
                columns = self.columns(copy)
                for candidate in ("_id", "id"):
                    if candidate in columns and self.db.execute(
                            f'SELECT COUNT(DISTINCT "{candidate}") = COUNT(*) FROM {self.S}."{copy}"').fetchone()[0]:
                        choice = candidate
                        break
            self._record_ids[copy] = choice
        return self._record_ids[copy]

    def columns(self, copy):
        return [r[1] for r in self.db.execute(f'PRAGMA {self.S}.table_info("{copy}")')]

    def extraction_prefix(self):
        paths = [r[0] for r in self.db.execute("SELECT path FROM files")]
        return os.path.commonpath(paths).rstrip("/") + "/" if paths else ""

    def one(self, sql, *params):
        row = self.db.execute(sql, params).fetchone()
        return row[0] if row else None

    def copies(self, original_table, files):
        return [(t, f, a) for t, f, a in self.db.execute(
            "SELECT copy_table, db_file, app FROM sources WHERE copy_table IS NOT NULL AND original_table = ?",
            (original_table,)) if os.path.basename(f) in files]

    def copy_from_file(self, db_file, table):
        name = table.table if isinstance(table, OptionalTable) else table
        row = self.db.execute("SELECT copy_table FROM sources WHERE db_file = ? AND original_table = ? "
                              "AND copy_table IS NOT NULL", (db_file, name)).fetchone()
        if row:
            return row[0]
        if isinstance(table, OptionalTable):
            self.db.execute(f"CREATE TEMP TABLE IF NOT EXISTS missing_{name} ({table.columns})")
            return f"missing_{name}"
        return None

    def execute(self, description, sql):
        try:
            print(f"  {description:45} {self.db.execute(sql).rowcount} records")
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
                    match = re.search(r"UPDATE (\w+)", adapter.sql)
                    if match is None:
                        raise ValueError(f"Adapter SQL has no UPDATE target: {adapter.sql}")
                    target = match.group(1)
                for alias in adapter.tables:
                    self.mark_used(names[alias], target)
                self.execute(f"{adapter.description} – {names['app']}",
                             f"INSERT INTO {adapter.target} {sql}" if adapter.target else sql)

    def fill_app_names_and_media(self):
        for table in ("app_usage", "permission_access"):
            n = self.db.execute(f"""UPDATE {table} SET app_name = a.name FROM installed_apps a
                                    WHERE a.package = {table}.package AND a.name IS NOT NULL""").rowcount
            print(f"  {table + ' – app names':45} {n} records")
        self.match_files("media", "device_path", "path_in_extraction")

    def collect_remaining(self):
        skipped, counts = 0, {"events": 0, "settings": 0, "app_data": 0}
        for copy, app, db_file, original, records, kind, time_col, used_in in self.db.execute(
                "SELECT copy_table, app, db_file, original_table, records, kind, time_column, used_in "
                "FROM table_catalog").fetchall():
            if kind.startswith("full-text") and not original.lower().endswith("_content"):
                skipped += records
                continue
            source, columns = f"{os.path.basename(db_file)} / {original}", self.columns(copy)
            key = next((c for c in columns if c.lower() in ("key", "name")), None)
            for rid, *values in self.db.execute(f'SELECT {self.record_id(copy)}, * FROM {self.S}."{copy}"'):
                record, artifact = dict(zip(columns, values)), f"{copy}:{rid}"
                if kind.startswith("key-value"):
                    rest = {k: to_json_value(v) for k, v in record.items() if k != key}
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
                self.db.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(row))})", row)
                counts[table] += 1
        total = self.one("SELECT COALESCE(SUM(records), 0) FROM table_catalog")
        for table, n in counts.items():
            print(f"  {table:45} {n} records")
        status = "OK" if total == sum(counts.values()) + skipped else "MISMATCH"
        print(f"  {'check: copied records = collected + FTS skipped':45} "
              f"{total} = {sum(counts.values())} + {skipped} -> {status}")

    def catalog_tables(self):
        for copy, app, db_file, original, records in self.db.execute(
                "SELECT copy_table, app, db_file, original_table, records FROM sources "
                "WHERE copy_table IS NOT NULL").fetchall():
            columns = self.columns(copy)
            best, best_key = (None, 0, None, None), (False, 0)
            for c in columns:
                if any(w in c.lower() for w in TIME_WORDS):
                    n, oldest, newest = self.db.execute(
                        f'SELECT COUNT(utc("{c}")), MIN(utc("{c}")), MAX(utc("{c}")) FROM "{copy}"').fetchone()
                    key = ("expir" not in c.lower(), n)
                    if n and key > best_key:
                        best, best_key = (c, n, oldest, newest), key
            self.db.execute("INSERT INTO table_catalog VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                copy, app, db_file, original, records, ", ".join(columns),
                table_kind(original, columns, best[0]), best[0], best[2], best[3],
                ", ".join(sorted(self.used.get(copy, ())))))
        with_time, merged = self.db.execute(
            "SELECT SUM(oldest_utc IS NOT NULL), SUM(used_in != '') FROM table_catalog").fetchone()
        print(f"  {'tables with a time range':45} {with_time}")
        print(f"  {'tables used in common tables':45} {merged}")

    def installed_apps(self):
        for (path,) in self.db.execute("SELECT path FROM files WHERE path LIKE '%/system/packages.list'").fetchall():
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for fields in (line.split() for line in f):
                        if len(fields) >= 2:
                            self.db.execute("INSERT INTO installed_apps (package, uid, source_file) VALUES (?, ?, ?)",
                                            (fields[0], fields[1], path))
            except OSError as error:
                print(f"  packages.list: ERROR {error}")
        print(f"  {'packages.list':45} {self.one('SELECT COUNT(*) FROM installed_apps')} apps")

    def find_messengers(self):
        found = {p: "list" for p in MESSENGERS if self.one("SELECT 1 FROM files WHERE app = ?", p)}
        tables = {}
        for app, table in self.db.execute("SELECT app, lower(original_table) FROM sources WHERE records > 0"):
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
            self.db.execute("INSERT INTO messengers VALUES (?, ?, ?, ?, ?, ?)", (
                package, MESSENGERS.get(package, package), how, installed,
                self.one("SELECT COUNT(*) FROM files WHERE app = ?", package), records))
            print(f"  {MESSENGERS.get(package, package):30} detected by: {how:14} installed: {installed:22} "
                  f"records: {records}")

    def assign_contact_names(self):
        names = {}
        for name, value in self.db.execute("SELECT name, value FROM contacts WHERE name IS NOT NULL"):
            if number_key(value):
                names.setdefault(number_key(value), name)
        for table, column in (("messages", "contact"), ("calls", "number")):
            updates = [(names[k], r) for r, v in self.db.execute(f"SELECT rowid, {column} FROM {table}").fetchall()
                       if (k := number_key(v)) in names]
            self.db.executemany(f"UPDATE {table} SET contact_name = ? WHERE rowid = ?", updates)
            print(f"  {table:45} {len(updates)} records with a contact name")

    def match_files(self, table="messages", column="attachment", target="attachment_in_extraction"):
        by_name = {}
        for (path,) in self.db.execute("SELECT path FROM files"):
            by_name.setdefault(os.path.basename(path), []).append(path)
        missing = 0
        for rowid, device_path in self.db.execute(
                f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall():
            candidates = by_name.get(os.path.basename(device_path), [])
            matches = ([c for c in candidates if c.endswith(device_path.lstrip("/"))]
                       or [c for c in candidates if c.endswith("/" + "/".join(device_path.split("/")[-2:]))])
            if matches:
                self.db.execute(f"UPDATE {table} SET {target} = ? WHERE rowid = ?", (matches[0], rowid))
            else:
                missing += 1
        print(f"  {table + ' – no file in extraction':45} {missing}")

    def merge_locations(self):
        for (copy, app) in self.db.execute("SELECT copy_table, app FROM sources WHERE copy_table IS NOT NULL").fetchall():
            columns = self.columns(copy)
            lat, lon = find_column(columns, LATITUDE), find_column(columns, LONGITUDE)
            if not lat or not lon:
                continue
            time_col = next((c for c in columns if "time" in c.lower() or "date" in c.lower()), None)
            divisor = 1e7 if lat.lower().endswith("e7") else 1e6 if lat.lower().endswith("e6") else 1
            time_sql, rows = (f'"{time_col}"' if time_col else "NULL"), []
            for rid, la, lo, t in self.db.execute(
                    f'SELECT {self.record_id(copy)}, "{lat}", "{lon}", {time_sql} FROM "{copy}"'):
                try:
                    la, lo = float(la) / divisor, float(lo) / divisor
                except (TypeError, ValueError):
                    continue
                if -90 <= la <= 90 and -180 <= lo <= 180 and (la, lo) != (0, 0):
                    rows.append((to_utc(t), la, lo, app, time_col, None if t is None else str(t), f"{copy}:{rid}"))
            if rows:
                self.db.executemany("INSERT INTO locations (time_utc, latitude, longitude, app, time_column, "
                                    "raw_time, artifact) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
                self.mark_used(copy, "locations")
                print(f"  {copy[:45]:45} {len(rows)} records (time from column: {time_col or 'none'})")

    def merge_maps_locations(self):
        """All Google Maps location data kept in protobuf (file_artifacts decoders), from every Maps
        cache - not only gmm_storage.db:
          1. files/*.cs caches (search history, passive assist): points WITH a timestamp.
          2. every Maps place cache (gmm_storage and any other Maps db blob, plus the binary cache
             files under files/): places anchored on a Google feature id, WITHOUT a per-place time.
        The feature-id anchor and the .cs message structure keep this to real Maps places, so the
        random coordinate-shaped doubles that fill binaries and model files are not picked up.
        Place-cache points are 'shown or opened in Maps', not proof of a visit - labelled as such."""
        insert = ("INSERT INTO locations (time_utc, latitude, longitude, app, time_column, raw_time, "
                  "artifact, place, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
        MAX_CACHE_BYTES = 64 * 1024 * 1024
        timed_keys = set()   # (lat, lon) already captured WITH a time from a .cs cache

        # 1) .cs caches: search history + passive assist, each point with its timestamp
        for path, app in self.db.execute(
                "SELECT path, app FROM files WHERE app = ? AND path LIKE '%/files/%.cs'",
                (MAPS_PACKAGE,)).fetchall():
            try:
                with open(path, "rb") as f:
                    points = maps_cache_points(f.read())
            except OSError as error:
                print(f"  {os.path.basename(path)[:45]:45} ERROR: {error}")
                continue
            name = os.path.basename(path)
            source = ("Google Maps – search history" if name.startswith("new_recent_history")
                      else "Google Maps – passive assist (location used for nearby suggestions)"
                      if "/passive_assist/" in path else f"Google Maps – cache {name}")
            rows, seen = [], set()
            for lat, lon, place, raw_time, offset in points:
                key = (round(lat, 6), round(lon, 6), raw_time)
                if key in seen:
                    continue
                seen.add(key)
                if raw_time and to_utc(raw_time):
                    timed_keys.add((round(lat, 5), round(lon, 5)))
                rows.append((to_utc(raw_time), lat, lon, app, "cache entry timestamp" if raw_time else None,
                             None if raw_time is None else str(raw_time), f"file:{path}@{offset}", place, source))
            self.db.executemany(insert, rows)
            if rows:
                print(f"  {name[:45]:45} {len(rows)} records")

        # 2) every Maps place cache: db blobs AND binary files/ caches, feature-id anchored, deduped
        places = {}   # feature_id -> (lat, lon, place, artifact) ; across all Maps blobs/files

        def take(data, artifact_prefix):
            for feature_id, lat, lon, place, offset in maps_storage_points(data):
                if (round(lat, 5), round(lon, 5)) in timed_keys:
                    continue   # already have this place with a time from a .cs cache
                cur = places.get(feature_id)
                if cur is None or (cur[2] is None and place):
                    places[feature_id] = (lat, lon, place, f"{artifact_prefix}@{offset}")

        # 2a) blob columns of every copied Google Maps table (covers gmm_storage and any other)
        for copy, db_file, app in self.db.execute(
                "SELECT copy_table, db_file, app FROM sources WHERE copy_table IS NOT NULL AND app = ?",
                (MAPS_PACKAGE,)).fetchall():
            columns = self.columns(copy)
            had = len(places)
            for rid, *values in self.db.execute(f'SELECT {self.record_id(copy)}, * FROM {self.S}."{copy}"'):
                for val in values:
                    if isinstance(val, bytes) and len(val) > 32:
                        take(val, f"{copy}:{rid}")
            if len(places) > had:
                self.mark_used(copy, "locations")

        # 2b) Maps binary cache files that are not .cs (tile/place caches hold feature-id places too)
        for path, size in self.db.execute(
                "SELECT path, size FROM files WHERE app = ? AND path LIKE '%/files/%' "
                "AND path NOT LIKE '%.cs' AND size BETWEEN 32 AND ?",
                (MAPS_PACKAGE, MAX_CACHE_BYTES)).fetchall():
            try:
                with open(path, "rb") as f:
                    take(f.read(), f"file:{path}")
            except OSError:
                continue

        self.db.executemany(insert, [
            (None, lat, lon, MAPS_PACKAGE, None, None, artifact, place,
             "Google Maps – place cache (places shown or opened in Maps, not proof of a visit)")
            for lat, lon, place, artifact in places.values()])
        if places:
            print(f"  {'Maps place caches (all)':45} {len(places)} records (unique places)")

    def device_timezone(self):
        """The phone's own time zone (persist.sys.timezone) - needed for logs and EXIF that store local
        time without an offset. Falls back to UTC, with a warning."""
        if getattr(self, "_tz", None):
            return self._tz
        self._tz = timezone.utc
        for (path,) in self.db.execute("SELECT path FROM files WHERE path LIKE '%/property/persistent_properties'"):
            try:
                with open(path, "rb") as f:
                    m = re.search(rb"persist\.sys\.timezone[\x00-\x1f]{1,4}([A-Za-z_]+(?:/[A-Za-z_+\-]+)+)", f.read())
                if m:
                    self._tz = ZoneInfo(m.group(1).decode())
                    break
            except (OSError, ZoneInfoNotFoundError):
                continue
        if self._tz is timezone.utc:
            print("  WARNING: phone time zone not found - local log times are treated as UTC")
        return self._tz

    def local_to_utc(self, local):
        """Naive local datetime or 'YYYY-MM-DD HH:MM:SS' (phone time) -> UTC string."""
        if isinstance(local, str):
            try:
                local = datetime.strptime(local[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
        return local.replace(tzinfo=self.device_timezone()).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    def merge_maps_routes(self):
        """Directions requests kept in gmm_storage as Java-serialized objects (file_artifacts.
        maps_route_points). The waypoint marked ENTITY_TYPE_MY_LOCATION is the phone's own position
        when the route was asked for - the only real device positions Maps keeps. Directions results
        carry the request time; saved navigation state does not (stored with time NULL)."""
        rows, seen = [], set()
        for copy, db_file, app in self.db.execute(
                "SELECT copy_table, db_file, app FROM sources WHERE copy_table IS NOT NULL AND app = ?",
                (MAPS_PACKAGE,)).fetchall():
            found = 0
            for rid, *values in self.db.execute(f'SELECT {self.record_id(copy)}, * FROM {self.S}."{copy}"'):
                for value in values:
                    if not isinstance(value, bytes):
                        continue
                    for role, lat, lon, place, raw_time, mode, offset in maps_route_points(value):
                        key = (role, round(lat, 6), round(lon, 6), raw_time)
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
                        rows.append((to_utc(raw_time), lat, lon, app, "route request time" if raw_time else None,
                                     None if raw_time is None else str(raw_time), f"{copy}:{rid}@{offset}",
                                     place, source + travel))
                        found += 1
            if found:
                self.mark_used(copy, "locations")
        self.db.executemany("INSERT INTO locations (time_utc, latitude, longitude, app, time_column, raw_time, "
                            "artifact, place, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        devices = sum(1 for r in rows if "device position" in r[8])
        print(f"  {'route waypoints':45} {len(rows)} records ({devices} device positions, "
              f"{sum(1 for r in rows if 'device position' in r[8] and r[0])} with time)")

    def merge_media_gps(self):
        """Every GPS stored with media goes to `locations`, so the timeline sees it: EXIF of photos
        (local time -> UTC), the ISO 6709 atom of camera videos, and MediaStore latitude/longitude."""
        insert = ("INSERT INTO locations (time_utc, latitude, longitude, app, time_column, raw_time, "
                  "artifact, place, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
        photos = self.db.execute("SELECT taken_utc, file_time_utc, app, name, latitude, longitude, artifact "
                                 "FROM photos WHERE has_gps = 1").fetchall()
        for taken, file_time, app, name, lat, lon, artifact in photos:
            # EXIF DateTimeOriginal has no zone: it is the phone's local time
            self.db.execute(insert, (self.local_to_utc(taken) if taken else file_time, lat, lon, app,
                                     "EXIF DateTimeOriginal" if taken else "file modified", taken or file_time,
                                     artifact, name, "Photo EXIF GPS"))
        videos = 0
        for path, app in self.db.execute("SELECT path, app FROM files WHERE category = 'videos'").fetchall():
            if any(part in path.lower() for part in MEDIA_JUNK):
                continue
            lat, lon = video_gps(path)
            if lat is None:
                continue
            self.db.execute(insert, (file_mtime_utc(path), lat, lon, APP_NAMES.get(app) or media_app(path, app),
                                     "file modified", None, "file:" + path, os.path.basename(path),
                                     "Video GPS (MP4 ©xyz atom)"))
            videos += 1
        media = self.db.execute(f"""INSERT INTO locations (time_utc, latitude, longitude, app, time_column,
                                    raw_time, artifact, place, source)
                                    SELECT COALESCE(taken_utc, added_utc), latitude, longitude, owner,
                                           CASE WHEN taken_utc IS NOT NULL THEN 'datetaken' ELSE 'date_added' END,
                                           NULL, artifact, name, source || ' – media GPS'
                                    FROM media WHERE latitude IS NOT NULL AND longitude IS NOT NULL""").rowcount
        print(f"  {'photos with EXIF GPS':45} {len(photos)}")
        print(f"  {'camera videos with GPS':45} {videos}")
        print(f"  {'MediaStore entries with GPS':45} {media}")

    def merge_device_state(self):
        """When the phone was on and reachable, from logs (device local time -> UTC):
        - Samsung IMS log (log/imscr/imscr.log*): network registration (operator, LTE/5G), loss of data
          connection, incoming calls, SMS over IMS, SIM events. No cell id is logged there.
        - imsservice module logs: each '> Created' = the service started = the phone booted.
        Battery level / charging comes from the 'Battery / charging' adapter, screen on / unlock /
        shutdown from app_usage."""
        insert = "INSERT INTO device_state VALUES (?, ?, ?, ?, ?)"
        tz = self.device_timezone()
        # Samsung logs the charging state with every battery-level row; keep only real changes, so
        # 'charger connected' / 'charger disconnected' are the moments of plugging in / out
        previous, repeats = None, []
        for rowid, event in self.db.execute(
                "SELECT rowid, event FROM device_state WHERE event IN ('charger connected', 'charger disconnected') "
                "ORDER BY time_utc, rowid").fetchall():
            if event == previous:
                repeats.append((rowid,))
            previous = event
        self.db.executemany("DELETE FROM device_state WHERE rowid = ?", repeats)
        print(f"  {'charging state changes (repeats removed)':45} {repeats and len(repeats) or 0} removed")
        for (path,) in self.db.execute("SELECT path FROM files WHERE path LIKE '%/log/imscr/imscr.log%'").fetchall():
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                modified = datetime.fromtimestamp(os.path.getmtime(path), tz)
            except OSError as error:
                print(f"  {os.path.basename(path):45} ERROR: {error}")
                continue
            events = ims_log_events(text, modified.year, modified.month)
            self.db.executemany(insert, [(self.local_to_utc(when), kind, details, "IMS log (Samsung)",
                                          f"file:{path}:{line}") for when, kind, details, line in events])
            print(f"  {os.path.basename(path):45} {len(events)} events")
        starts = []
        for (path,) in self.db.execute("SELECT path FROM files WHERE path LIKE '%/com.sec.imsservice/files/%.log'"):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    starts += service_start_times(f.read())
            except OSError:
                continue
        boots = cluster_times(starts)
        self.db.executemany(insert, [(self.local_to_utc(t), "phone started",
                                      "IMS service created (once per boot)", "imsservice logs (Samsung)",
                                      "files:com.sec.imsservice/files/*.log") for t in boots])
        print(f"  {'phone start-ups (imsservice logs)':45} {len(boots)}")

    def merge_photos_and_voices(self):
        """Inventory of images (`photos`) and of the user's voice messages / recordings (`voices`).
        The user's own ones are copied to <results>/Photos/<source>/ and Voices/<source>/;
        exported_path says where (NULL = app / system image, not exported)."""
        counts = {"photos": 0, "voices": 0, "exported photos": 0, "exported voices": 0}
        used = {}       # export folder -> file names already taken
        for path, size, app, category in self.db.execute(
                "SELECT path, size, app, category FROM files WHERE category IN ('images', 'audio')").fetchall():
            name = os.path.basename(path)
            is_voice = category == "audio" and name.lower().endswith(VOICE_EXTENSIONS)
            if any(part in path.lower() for part in MEDIA_JUNK) or (category == "audio" and not is_voice):
                continue
            user = is_user_media(path)
            if is_voice and not user:
                continue        # ringtones, notification and UI sounds of the system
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
                self.db.execute("INSERT INTO voices VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
                    file_mtime_utc(path), source_app, name, path, size, audio_duration(path), exported,
                    "file:" + path))
            else:
                lat, lon, taken = exif_gps(path) if source_app.startswith("Camera") else (None, None, None)
                self.db.execute("INSERT INTO photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                    file_mtime_utc(path), taken, source_app, name, path, size, lat, lon, int(lat is not None),
                    exported, "file:" + path))
            counts["voices" if is_voice else "photos"] += 1
        for label, n in counts.items():
            print(f"  {label:45} {n}")

    def merge_bluetooth(self):
        self.db.execute("DELETE FROM device_info WHERE key LIKE 'bluetooth_%'")
        for (path,) in self.db.execute("SELECT path FROM files WHERE path LIKE '%/bt_config.conf'").fetchall():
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
                            self.db.execute("INSERT INTO device_info VALUES (?, ?, ?)", (name, fields[key], path))
                elif re.fullmatch(r"[0-9a-f]{2}([:-][0-9a-f]{2}){5}", section, re.IGNORECASE):
                    self.db.execute("INSERT INTO bluetooth_devices VALUES (?, ?, ?, ?, ?, ?, ?)", (
                        section, fields.get("Name"), to_utc(fields.get("Timestamp")), fields.get("DevClass"),
                        fields.get("DevType"), json.dumps(fields, ensure_ascii=False), path))
                    devices += 1
            print(f"  {'bt_config.conf':45} {devices} devices")


def extraction_name(path):
    """Readable case name from the extraction path: skips generic folder names like 'extracted'."""
    parts = [p for p in os.path.abspath(path).split(os.sep) if p]
    while len(parts) > 1 and parts[-1].lower() in ("extracted", "extraction", "dump", "data", "fs", "filesystem"):
        parts.pop()
    return re.sub(r"[^\w\-.]", "_", parts[-1]) if parts else "extraction"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("extraction", nargs="?", default=EXTRACTION_DIR,
                        help="folder with the unpacked file-system extraction (default: %(default)s)")
    parser.add_argument("--results", default=RESULTS_DIR, help="where the run folder is created (default: %(default)s)")
    parser.add_argument("--no-media", action="store_true", help="do not copy photos and voices to Photos/ and Voices/")
    args = parser.parse_args()
    if not os.path.isdir(args.extraction):
        parser.error(f"extraction folder not found: {args.extraction}")
    run_dir = os.path.join(args.results, f"{extraction_name(args.extraction)}_{datetime.now():%Y-%m-%d_%H%M%S}")
    os.makedirs(run_dir)
    path = os.path.join(run_dir, "data.db")
    with tempfile.TemporaryDirectory() as tmp:
        raw = os.path.join(tmp, "raw.db")
        Collector(args.extraction, path, raw).run()
        Merger(path, raw, None if args.no_media else run_dir).run()
    print("\nResult:", run_dir)


if __name__ == "__main__":
    main()
