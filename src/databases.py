import argparse
import glob
import json
import os
from datetime import datetime

from config import RESULTS_DIR
from enums import TableKind

FTS_SUFFIXES = ("_content", "_segments", "_segdir", "_docsize", "_stat", "_data", "_idx", "_config")


def newest_db(results_dir=RESULTS_DIR) -> str | None:
    paths = sorted(glob.glob(os.path.join(results_dir, "*", "data.db")), key=os.path.getmtime)
    return (paths or [None])[-1]


def new_run_directory(results, name):
    run_directory = os.path.join(results, f"{name}_{datetime.now():%Y-%m-%d_%H%M%S}")
    os.makedirs(run_directory)
    return run_directory, os.path.join(run_directory, "data.db")


def find_database(parser: argparse.ArgumentParser, path: str | None) -> str:
    database_path = path or newest_db()
    if not database_path or not os.path.isfile(database_path):
        parser.error(f"nie znaleziono bazy data.db: {database_path or 'brak wyników w data/results'} "
                     "– podaj ścieżkę albo uruchom najpierw pipeline.py")
    return database_path


def resolve_media(database_path, folder, exported_path, original_path, application, file_name):
    for candidate_path in (exported_path, original_path):
        if candidate_path and os.path.exists(candidate_path):
            return candidate_path
    media_directory = os.path.join(os.path.dirname(os.path.abspath(database_path)), folder)
    candidate_paths = (
        os.path.join(media_directory, application or "", file_name or ""),
        os.path.join(media_directory, file_name or ""),
    )
    for candidate_path in candidate_paths:
        if file_name and os.path.exists(candidate_path):
            return candidate_path
    if file_name and os.path.isdir(media_directory):
        for current_directory, _, file_names in os.walk(media_directory):
            if file_name in file_names:
                return os.path.join(current_directory, file_name)
    return exported_path or original_path


def table_exists(database, name):
    return database.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?", (name,)).fetchone() is not None


def table_columns(database, name):
    return [row[1] for row in database.execute(f'PRAGMA table_info("{name}")')]


def ensure_column(database, table, column, kind="TEXT"):
    if column not in table_columns(database, table):
        database.execute(f'ALTER TABLE "{table}" ADD COLUMN {column} {kind}')


def table_source(db_file, original_table):
    return f"{os.path.basename(db_file)} / {original_table}"


def artifact_range(copy_table):
    return copy_table + ":", copy_table + ";"


def json_records(database, table, copy_table, limit=None):
    query = f"SELECT artifact, data FROM {table} WHERE artifact >= ? AND artifact < ?" + (f" LIMIT {limit}" if limit else "")
    for artifact, data in database.execute(query, artifact_range(copy_table)):
        try:
            yield artifact, json.loads(data)
        except (TypeError, ValueError):
            continue


def copied_records(database, copy_table, kind, limit=None):
    if kind == TableKind.KEY_VALUE:
        merged = {}
        for key, value in database.execute("SELECT key, value FROM settings WHERE artifact >= ? AND artifact < ?",
                                           artifact_range(copy_table)):
            if key is not None:
                merged.setdefault(str(key), value)
        return [(copy_table, merged)] if merged else []
    return [record for table in ("events", "app_data") for record in json_records(database, table, copy_table, limit)]
