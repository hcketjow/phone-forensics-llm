"""Magazyn spraw GUI (data/app/cases.db): sprawy, telefony w sprawie i historia rozmowy z Bielikiem.
Same dane z telefonów zostają w bazach data.db tworzonych przez pipeline – tu są tylko odnośniki."""
import os
import sqlite3
from datetime import datetime

from adapters import PROJECT_DIR

APP_DIR = os.path.join(PROJECT_DIR, "data", "app")
STORE_PATH = os.path.join(APP_DIR, "cases.db")
RELATIONS = {
    "powiazany": "powiązany ze sprawą",
    "podejrzenie": "możliwe podejrzenie (niepotwierdzone)",
    "niezweryfikowany": "niezweryfikowany",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT DEFAULT '', created_at TEXT);
CREATE TABLE IF NOT EXISTS phones (
    id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    name TEXT NOT NULL, source_path TEXT, extraction_root TEXT, db_path TEXT,
    status TEXT DEFAULT 'oczekuje', stage TEXT DEFAULT '', log_path TEXT, error TEXT,
    relation TEXT DEFAULT 'niezweryfikowany', note TEXT DEFAULT '', created_at TEXT, finished_at TEXT);
CREATE TABLE IF NOT EXISTS chat (
    id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT);
"""


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect():
    os.makedirs(APP_DIR, exist_ok=True)
    db = sqlite3.connect(STORE_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    return db


def rows(query, *params):
    with connect() as db:
        return [dict(r) for r in db.execute(query, params)]


def one(query, *params):
    found = rows(query, *params)
    return found[0] if found else None


def execute(query, *params):
    with connect() as db:
        return db.execute(query, params).lastrowid


def mark_interrupted():
    """Po restarcie serwera przerwane przetwarzanie nie wróci samo – oznaczamy je jako przerwane."""
    execute("UPDATE phones SET status = 'przerwane', error = 'serwer został zamknięty w trakcie przetwarzania' "
            "WHERE status IN ('przetwarzanie', 'w kolejce')")


# --- sprawy

def list_cases():
    return rows("""SELECT c.*, COUNT(p.id) AS phones FROM cases c LEFT JOIN phones p ON p.case_id = c.id
                   GROUP BY c.id ORDER BY c.created_at DESC""")


def create_case(name, description=""):
    return execute("INSERT INTO cases (name, description, created_at) VALUES (?, ?, ?)",
                   name.strip() or "Nowa sprawa", description.strip(), now())


def update_case(case_id, name=None, description=None):
    if name is not None:
        execute("UPDATE cases SET name = ? WHERE id = ?", name.strip() or "Sprawa", case_id)
    if description is not None:
        execute("UPDATE cases SET description = ? WHERE id = ?", description.strip(), case_id)


def delete_case(case_id):
    """Usuwa sprawę z GUI. Bazy data.db i skopiowane ekstrakcje zostają na dysku."""
    execute("DELETE FROM cases WHERE id = ?", case_id)


def get_case(case_id):
    case = one("SELECT * FROM cases WHERE id = ?", case_id)
    if case:
        case["phones"] = list_phones(case_id)
        case["relations"] = RELATIONS
    return case


# --- telefony

def list_phones(case_id):
    phones = rows("SELECT * FROM phones WHERE case_id = ? ORDER BY id", case_id)
    for phone in phones:
        phone["relation_label"] = RELATIONS.get(phone["relation"], phone["relation"])
    return phones


def get_phone(phone_id):
    phone = one("SELECT * FROM phones WHERE id = ?", phone_id)
    if phone:
        phone["relation_label"] = RELATIONS.get(phone["relation"], phone["relation"])
    return phone


def add_phone(case_id, name, source_path, extraction_root=None, db_path=None, status="w kolejce"):
    return execute("""INSERT INTO phones (case_id, name, source_path, extraction_root, db_path, status, created_at)
                      VALUES (?, ?, ?, ?, ?, ?, ?)""", case_id, name, source_path, extraction_root, db_path,
                   status, now())


def update_phone(phone_id, **fields):
    allowed = {"name", "relation", "note", "status", "stage", "log_path", "error", "db_path", "finished_at",
               "extraction_root"}
    for key, value in fields.items():
        if key in allowed:
            if key == "relation" and value not in RELATIONS:
                continue
            execute(f"UPDATE phones SET {key} = ? WHERE id = ?", value, phone_id)


def delete_phone(phone_id):
    execute("DELETE FROM phones WHERE id = ?", phone_id)


# --- rozmowa

def chat_history(case_id):
    return rows("SELECT role, content, created_at FROM chat WHERE case_id = ? ORDER BY id", case_id)


def add_chat(case_id, role, content):
    execute("INSERT INTO chat (case_id, role, content, created_at) VALUES (?, ?, ?, ?)", case_id, role, content, now())


def clear_chat(case_id):
    execute("DELETE FROM chat WHERE case_id = ?", case_id)
