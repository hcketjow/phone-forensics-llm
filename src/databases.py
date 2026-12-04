import glob
import os
import re

from adapters import EXTRACTION_DIR, RESULTS_DIR


def newest_db(results_dir=RESULTS_DIR, extraction_dir=EXTRACTION_DIR):
    paths = sorted(glob.glob(os.path.join(results_dir, "*", "data.db")), key=os.path.getmtime)
    prefix = re.sub(r"[^\w\-.]", "_", os.path.basename(os.path.dirname(os.path.abspath(extraction_dir)))) + "_"
    matching = [path for path in paths if os.path.basename(os.path.dirname(path)).startswith(prefix)]
    return (matching or paths or [None])[-1]


def table_exists(database, name):
    return database.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?", (name,)).fetchone() is not None


def table_columns(database, name):
    return [row[1] for row in database.execute(f'PRAGMA table_info("{name}")')]


def ensure_column(database, table, column, kind="TEXT"):
    if column not in table_columns(database, table):
        database.execute(f'ALTER TABLE "{table}" ADD COLUMN {column} {kind}')
