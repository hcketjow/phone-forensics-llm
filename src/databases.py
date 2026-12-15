import glob
import os

from config import RESULTS_DIR

FTS_SUFFIXES = ("_content", "_segments", "_segdir", "_docsize", "_stat", "_data", "_idx", "_config")


def newest_db(results_dir=RESULTS_DIR):
    paths = sorted(glob.glob(os.path.join(results_dir, "*", "data.db")), key=os.path.getmtime)
    return (paths or [None])[-1]


def table_exists(database, name):
    return database.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?", (name,)).fetchone() is not None


def table_columns(database, name):
    return [row[1] for row in database.execute(f'PRAGMA table_info("{name}")')]


def ensure_column(database, table, column, kind="TEXT"):
    if column not in table_columns(database, table):
        database.execute(f'ALTER TABLE "{table}" ADD COLUMN {column} {kind}')
