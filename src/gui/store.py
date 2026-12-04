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
PHONE_FIELDS = {"name", "relation", "note", "status", "stage", "log_path", "error", "db_path", "finished_at",
                "extraction_root", "progress"}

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


class CaseStore:
    def __init__(self, path):
        self.path = path

    def connect(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        database = sqlite3.connect(self.path, timeout=30)
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA foreign_keys = ON")
        database.executescript(SCHEMA)
        if "progress" not in {row[1] for row in database.execute("PRAGMA table_info(phones)")}:
            database.execute("ALTER TABLE phones ADD COLUMN progress REAL DEFAULT 0")
        return database

    def rows(self, query, *params):
        with self.connect() as database:
            return [dict(row) for row in database.execute(query, params)]

    def one(self, query, *params):
        found = self.rows(query, *params)
        return found[0] if found else None

    def execute(self, query, *params):
        with self.connect() as database:
            return database.execute(query, params).lastrowid

    def mark_interrupted(self):
        self.execute("UPDATE phones SET status = 'przerwane', error = 'serwer został zamknięty w trakcie przetwarzania' "
                     "WHERE status IN ('przetwarzanie', 'w kolejce')")

    def list_cases(self):
        return self.rows("""SELECT c.*, COUNT(p.id) AS phones FROM cases c LEFT JOIN phones p ON p.case_id = c.id
                            GROUP BY c.id ORDER BY c.created_at DESC""")

    def create_case(self, name, description=""):
        return self.execute("INSERT INTO cases (name, description, created_at) VALUES (?, ?, ?)",
                            name.strip() or "Nowa sprawa", description.strip(), now())

    def update_case(self, case_id, name=None, description=None):
        if name is not None:
            self.execute("UPDATE cases SET name = ? WHERE id = ?", name.strip() or "Sprawa", case_id)
        if description is not None:
            self.execute("UPDATE cases SET description = ? WHERE id = ?", description.strip(), case_id)

    def delete_case(self, case_id):
        self.execute("DELETE FROM cases WHERE id = ?", case_id)

    def get_case(self, case_id):
        case = self.one("SELECT * FROM cases WHERE id = ?", case_id)
        if case:
            case["phones"] = self.list_phones(case_id)
            case["relations"] = RELATIONS
        return case

    def list_phones(self, case_id):
        phones = self.rows("SELECT * FROM phones WHERE case_id = ? ORDER BY id", case_id)
        for phone in phones:
            phone["relation_label"] = RELATIONS.get(phone["relation"], phone["relation"])
        return phones

    def get_phone(self, phone_id):
        phone = self.one("SELECT * FROM phones WHERE id = ?", phone_id)
        if phone:
            phone["relation_label"] = RELATIONS.get(phone["relation"], phone["relation"])
        return phone

    def add_phone(self, case_id, name, source_path, extraction_root=None, db_path=None, status="w kolejce"):
        return self.execute("""INSERT INTO phones (case_id, name, source_path, extraction_root, db_path, status, created_at)
                               VALUES (?, ?, ?, ?, ?, ?, ?)""", case_id, name, source_path, extraction_root, db_path,
                            status, now())

    def update_phone(self, phone_id, **fields):
        for key, value in fields.items():
            if key not in PHONE_FIELDS or key == "relation" and value not in RELATIONS:
                continue
            self.execute(f"UPDATE phones SET {key} = ? WHERE id = ?", value, phone_id)

    def delete_phone(self, phone_id):
        self.execute("DELETE FROM phones WHERE id = ?", phone_id)

    def chat_history(self, case_id):
        return self.rows("SELECT role, content, created_at FROM chat WHERE case_id = ? ORDER BY id", case_id)

    def add_chat(self, case_id, role, content):
        self.execute("INSERT INTO chat (case_id, role, content, created_at) VALUES (?, ?, ?, ?)", case_id, role, content, now())

    def clear_chat(self, case_id):
        self.execute("DELETE FROM chat WHERE case_id = ?", case_id)


case_store = CaseStore(STORE_PATH)
