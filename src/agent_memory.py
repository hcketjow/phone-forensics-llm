import argparse
import hashlib
import json
import os
import sqlite3
from datetime import datetime

from config import PROJECT_DIR
from agent_domains import DOMAINS
from enums import Stage

MEMORY_PATH = os.path.join(PROJECT_DIR, "data", "agent_memory.db")
SCHEMA = """
CREATE TABLE IF NOT EXISTS selection (signature TEXT, domain TEXT, chosen INTEGER, why TEXT, source TEXT, created_at TEXT,
    PRIMARY KEY (signature, domain));
CREATE TABLE IF NOT EXISTS analysis (signature TEXT, domain TEXT, answer TEXT, source TEXT, created_at TEXT,
    PRIMARY KEY (signature, domain));
CREATE TABLE IF NOT EXISTS verification (signature TEXT, domain TEXT, kind TEXT, description TEXT, source TEXT, created_at TEXT,
    PRIMARY KEY (signature, domain));
"""


def signature(table):
    text = "|".join(str(table.get(key) or "") for key in ("app", "original_table", "columns", "kind"))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class AgentMemory:
    def __init__(self, source, path=MEMORY_PATH, enabled=True):
        self.source, self.enabled = source, enabled
        self.hits = {"selection": 0, "analysis": 0, "verification": 0}
        if not enabled:
            self.database = None
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.database = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.database.executescript(SCHEMA)

    def selection(self, table, domains):
        if not self.database:
            return None
        rows = dict((domain, (chosen, why, source)) for domain, chosen, why, source in self.database.execute(
            f"SELECT domain, chosen, why, source FROM selection WHERE signature = ? AND source != ? "
            f"AND domain IN ({', '.join('?' * len(domains))})", (signature(table), self.source, *domains)))
        if len(rows) < len(domains):
            return None
        self.hits["selection"] += 1
        return {domain: {"chosen": bool(rows[domain][0]), "why": rows[domain][1], "source": rows[domain][2]} for domain in domains}

    def remember_selection(self, table, domain, chosen, why):
        if self.database:
            self.database.execute("INSERT OR REPLACE INTO selection VALUES (?, ?, ?, ?, ?, ?)",
                                  (signature(table), domain, int(bool(chosen)), why or "", self.source, now()))
            self.database.commit()

    def analysis(self, table, domain):
        if not self.database:
            return None
        row = self.database.execute("SELECT answer, source FROM analysis WHERE signature = ? AND domain = ? AND source != ?",
                                    (signature(table), domain, self.source)).fetchone()
        if not row:
            return None
        self.hits["analysis"] += 1
        return {**json.loads(row[0]), "from_memory": row[1]}

    def remember_analysis(self, table, domain, answer):
        if self.database:
            kept = {key: answer.get(key) for key in ("decision", "reason", "category", "reliability", "mapping", "second_opinion")}
            self.database.execute("INSERT OR REPLACE INTO analysis VALUES (?, ?, ?, ?, ?)",
                                  (signature(table), domain, json.dumps(kept, ensure_ascii=False), self.source, now()))
            self.database.commit()

    def verification(self, table, domain):
        if not self.database:
            return None
        row = self.database.execute("SELECT kind, description, source FROM verification WHERE signature = ? AND domain = ? AND source != ?",
                                    (signature(table), domain, self.source)).fetchone()
        if not row:
            return None
        self.hits["verification"] += 1
        return {"kind": row[0], "opis": row[1], "from_memory": row[2]}

    def remember_verification(self, table, domain, kind, description):
        if self.database:
            self.database.execute("INSERT OR REPLACE INTO verification VALUES (?, ?, ?, ?, ?, ?)",
                                  (signature(table), domain, kind, description or "", self.source, now()))
            self.database.commit()


def seed_from_database(database_path, source=None):
    source = source or os.path.basename(os.path.dirname(os.path.abspath(database_path)))
    memory = AgentMemory(source)
    database = sqlite3.connect(f"file:{database_path}?mode=ro", uri=True)
    catalog = {row[0]: dict(zip(("copy_table", "app", "original_table", "columns", "kind"), row))
               for row in database.execute("SELECT copy_table, app, original_table, columns, kind FROM table_catalog")}
    counts = {"selection": 0, "analysis": 0, "verification": 0}
    for domain, stage, copied_table, decision, reason, details in database.execute(
            "SELECT domain, stage, copied_table, decision, reason, details FROM agent_decisions "
            "WHERE stage IN (?, ?, ?) AND copied_table IS NOT NULL", (Stage.SELECTION, Stage.TABLE, Stage.VERIFICATION)):
        table = catalog.get(copied_table)
        if table is None:
            continue
        details = json.loads(details) if details else {}
        if stage == Stage.SELECTION and decision == "pominięta" and "indeks pełnotekstowy" not in (reason or ""):
            memory.remember_selection(table, domain, False, "")
            counts["selection"] += 1
        elif stage == Stage.TABLE and "mapping" in details:
            selected_by = str(details.get("selected_by") or "")
            memory.remember_selection(table, domain, selected_by.startswith("model:"), selected_by[7:] if selected_by.startswith("model:") else "")
            memory.remember_analysis(table, domain, {"decision": details.get("model_decision"), "reason": details.get("model_reason"),
                                                     "category": details.get("category"), "reliability": details.get("reliability"),
                                                     "mapping": details["mapping"], "second_opinion": details.get("second_opinion")})
            counts["selection"] += 1
            counts["analysis"] += 1
        elif stage == Stage.VERIFICATION and decision in ("potwierdzona", "szum (weryfikacja)"):
            kind = DOMAINS[domain].verify_label if decision == "potwierdzona" else (reason or "").split(":", 1)[0]
            memory.remember_verification(table, domain, kind, reason)
            counts["verification"] += 1
    print(f"  pamięć decyzji z {source}: selekcja {counts['selection']}, analiza {counts['analysis']}, "
          f"weryfikacja {counts['verification']}")
    return counts


def main():
    parser = argparse.ArgumentParser(description="Zasila pamięć decyzji agentów decyzjami z gotowej bazy telefonu")
    parser.add_argument("db", nargs="+", help="data.db z wynikami agentów")
    for path in parser.parse_args().db:
        seed_from_database(path)


if __name__ == "__main__":
    main()
