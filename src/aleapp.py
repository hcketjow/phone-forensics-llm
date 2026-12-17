import argparse
import glob
import os
import re
import shutil
import sqlite3
import subprocess

from contact_names import lid_numbers, number_key
from databases import table_exists
from enums import Direction
from timeutil import format_utc

REPORT, LAVA = "aleapp", "_lava_artifacts.db"
TIMEOUT_S = 3600
ISOLATED = ('mount --bind "$ALEAPP_SOURCE" "$ALEAPP_SOURCE" && mount -o remount,ro,bind "$ALEAPP_SOURCE" && '
            'exec aleapp -t fs -i "$ALEAPP_SOURCE" -o "$ALEAPP_OUTPUT" --custom_output_folder raport')
TABLES = {
    "aleapp_messages": ("time_utc", "source", "direction", "contact", "contact_name", "body", "attachment", "type", "artifact"),
    "aleapp_calls": ("time_utc", "direction", "number", "duration_s", "artifact"),
    "aleapp_contacts": ("name", "value", "source", "artifact"),
    "aleapp_accounts": ("login", "service", "name", "artifact"),
    "aleapp_history": ("time_utc", "browser", "url", "title", "artifact"),
    "aleapp_searches": ("time_utc", "source", "term", "url", "artifact"),
    "aleapp_reactions": ("time_utc", "direction", "contact", "contact_name", "reaction", "body", "artifact"),
    "aleapp_changes": ("time_utc", "event", "direction", "contact", "contact_name", "body", "message_utc", "artifact"),
    "aleapp_clipboard": ("time_utc", "kind", "body", "app", "artifact"),
    "aleapp_mail": ("time_utc", "account", "sender", "recipient", "subject", "body", "artifact"),
}
CHECK = "aleapp_kontrola"
DIRECTIONS = {"Outgoing": Direction.SENT, "Sent": Direction.SENT, "Incoming": Direction.RECEIVED, "Received": Direction.RECEIVED}
CALLS = {"Outgoing": Direction.OUTGOING, "Incoming": Direction.INCOMING, "Missed": Direction.MISSED, "Rejected": Direction.REJECTED,
         "Blocked": Direction.BLOCKED}


def text(value):
    return None if value is None or str(value).strip() in ("", "None", "null") else value


def utc(value):
    value = text(value)
    if value is None:
        return None
    if re.fullmatch(r"\d{10}", str(value)):
        return format_utc(int(value))
    match = re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", str(value))
    return match.group(0) if match else None


def word(value):
    return re.sub(r"<[^>]*>", "", str(value or "")).strip()


def messages(read, contact):
    for row in read("get_whatsapp_one_to_one_messages"):
        yield "aleapp_messages", {"time_utc": utc(row["message_timestamp"]), "source": "WhatsApp", "direction": DIRECTIONS.get(row["message_direction"]),
                                  "contact": row["other_participant_jid"], "contact_name": text(row["other_participant_wa_user_name"]), "body": text(row["message"]),
                                  "attachment": text(row["local_path_to_media"]), "type": row["message_type"]}, row
    for row in read("get_sms_mms_combined"):
        path = str(row["body"] or "").startswith("/data/")
        yield "aleapp_messages", {"time_utc": utc(row["date"]), "source": row["message_type"], "direction": DIRECTIONS.get(row["direction"]),
                                  "contact": text(row["address"]), "body": None if path else text(row["body"]), "attachment": row["body"] if path else None}, row


def other(read, contact):
    for row in read("get_calllog"):
        yield "aleapp_calls", {"time_utc": utc(row["call_date"]), "direction": CALLS.get(word(row["type"]), word(row["type"])), "number": text(row["partner"]),
                               "duration_s": int(row["duration_in_secs"]) if str(row["duration_in_secs"]).isdigit() else None}, row
    for row in read("contacts"):
        yield "aleapp_contacts", {"name": text(row["display_name"]), "value": text(row["data_1"]), "source": "książka kontaktowa"}, row
    for row in read("get_whatsapp_contacts"):
        yield "aleapp_contacts", {"name": text(row["name"]) or text(row["whatsapp_name"]), "value": text(row["number"]) or text(row["jid"]), "source": "WhatsApp"}, row
    for row in read("accounts_ce"):
        yield "aleapp_accounts", {"login": text(row["account_name"]), "service": text(row["account_type"])}, row
    for row in read("pinterest_account"):
        yield "aleapp_accounts", {"login": text(row["email"]) or text(row["username"]), "service": "Pinterest", "name": text(row["full_name"])}, row
    for row in read("get_chromewebvisits"):
        yield "aleapp_history", {"time_utc": utc(row["visit_timestamp"]), "browser": row["browser_name"], "url": text(row["url"]), "title": text(row["title"])}, row
    for row in read("get_chromekeywordsearchterms"):
        yield "aleapp_searches", {"time_utc": utc(row["last_visit_time"]), "source": "Chrome", "term": text(row["term"]), "url": text(row["url"])}, row
    for row in read("google_searches_msl_plugin"):
        yield "aleapp_searches", {"time_utc": utc(row["timestamp"]), "source": "Google (pamięć strony)", "term": text(row["search_term"])}, row
    for row in read("googleplaysearches"):
        yield "aleapp_searches", {"time_utc": utc(row["timestamp"]), "source": "Sklep Play", "term": text(row["query"])}, row
    for row in read("get_settingssearch"):
        yield "aleapp_searches", {"time_utc": utc(row["timestamp"]), "source": "Ustawienia telefonu", "term": text(row["query"])}, row
    for row in read("get_whatsapp_reactions"):
        yield "aleapp_reactions", {"time_utc": utc(row["reaction_timestamp"]), "direction": DIRECTIONS.get(row["direction"]), **contact(row["chat_jid"]),
                                   "reaction": text(row["reaction"]), "body": text(row["reactedto_message"])}, row
    for row in read("get_whatsapp_revoked_messages"):
        yield "aleapp_changes", {"time_utc": utc(row["revoke_timestamp"]), "event": "usunięcie", "direction": DIRECTIONS.get(row["direction"]), **contact(row["chat_jid"]),
                                 "body": text(row["message_as_currently_stored"]), "message_utc": utc(row["message_timestamp"])}, row
    for row in read("get_whatsapp_message_edits"):
        yield "aleapp_changes", {"time_utc": utc(row["edited_timestamp"]), "event": "edycja", "direction": DIRECTIONS.get(row["direction"]), **contact(row["chat_jid"]),
                                 "body": text(row["message_as_currently_stored"]), "message_utc": utc(row["message_timestamp"])}, row
    for row in read("get_honeyboard_clipboard_live"):
        yield "aleapp_clipboard", {"time_utc": utc(row["timestamp_utc"]), "kind": text(row["type"]), "body": text(row["clipboard_content"]), "app": text(row["source_app"])}, row
    for row in read("gmailemails"):
        yield "aleapp_mail", {"time_utc": utc(row["timestamp"]), "account": text(row["account"]), "sender": text(row["reply_to"]), "recipient": text(row["recipient"]),
                              "subject": text(row["subject_line"]), "body": text(row["message"])}, row


def known_contacts(database):
    lids = lid_numbers(database)
    names = {number_key(value, lids): name for value, name in database.execute("SELECT contact, contact_name FROM messages WHERE contact_name IS NOT NULL")} if table_exists(database, "messages") else {}

    def contact(jid):
        key = number_key(jid, lids)
        return {"contact": key if key and not key.startswith("lid:") else text(jid), "contact_name": names.get(key)}

    return contact


def import_report(database_path, lava_path):
    report = sqlite3.connect(f"file:{lava_path}?mode=ro", uri=True)
    report.row_factory = sqlite3.Row
    database = sqlite3.connect(database_path, timeout=60)
    counts = {}

    def read(table):
        if not table_exists(report, table):
            return
        for row in report.execute(f'SELECT rowid AS lava_row, * FROM "{table}" ORDER BY rowid'):
            counts.setdefault(table, [0, 0])[0] += 1
            yield {**dict(row), "lava_table": table}

    try:
        contact = known_contacts(database)
        with database:
            for table, columns in TABLES.items():
                database.execute(f"DROP TABLE IF EXISTS {table}")
                database.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
            for source in (messages, other):
                for table, values, row in source(read, contact):
                    values["artifact"] = f"aleapp:{row['lava_table']}:{row['lava_row']}"
                    database.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(TABLES[table]))})", [values.get(column) for column in TABLES[table]])
                    counts[row["lava_table"]][1] += 1
            lost = {table: count for table, count in counts.items() if count[0] != count[1]}
            if lost:
                raise RuntimeError(f"import ALEAPP wycofany, niezgodne liczby wierszy: {lost}")
            database.execute(f"DROP TABLE IF EXISTS {CHECK}")
            database.execute(f"CREATE TABLE {CHECK} (tabela, wierszy INTEGER, zaimportowano INTEGER, raport)")
            for (table,) in report.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE '\\_%' ESCAPE '\\'").fetchall():
                total = report.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                if total:
                    database.execute(f"INSERT INTO {CHECK} VALUES (?, ?, ?, ?)", (table, total, counts.get(table, (0, 0))[1], os.path.abspath(lava_path)))
    finally:
        database.close()
        report.close()
    total = sum(count[1] for count in counts.values())
    print(f"  ALEAPP: zaimportowano {total} wierszy z {len(counts)} tabel; pozostałe tabele są w {lava_path}")
    return counts


def run(extraction, run_directory):
    if not shutil.which("aleapp") or not shutil.which("unshare"):
        print("  ALEAPP pominięty: brak programu aleapp lub unshare")
        return None
    output = os.path.join(os.path.abspath(run_directory), REPORT)
    os.makedirs(output, exist_ok=True)
    with open(os.path.join(output, "aleapp.log"), "w", encoding="utf-8") as log:
        try:
            code = subprocess.run(["unshare", "-rnm", "bash", "-c", ISOLATED], stdout=log, stderr=subprocess.STDOUT, timeout=TIMEOUT_S,
                                  env={**os.environ, "ALEAPP_SOURCE": os.path.abspath(extraction), "ALEAPP_OUTPUT": output}).returncode
        except (OSError, subprocess.SubprocessError) as error:
            print(f"  ALEAPP: błąd uruchomienia – {error}")
            return None
    found = glob.glob(os.path.join(output, "*", LAVA))
    if code or not found:
        print(f"  ALEAPP: kod {code}, brak wyniku – szczegóły w {output}/aleapp.log")
        return None
    return found[0]


def extract_and_import(extraction, run_directory, database_path):
    lava_path = run(extraction, run_directory)
    if lava_path:
        try:
            import_report(database_path, lava_path)
        except (RuntimeError, sqlite3.Error, KeyError) as error:
            print(f"  UWAGA: dane z ALEAPP nie zostały zaimportowane – {error}")


def main():
    parser = argparse.ArgumentParser(description="Importuje wynik ALEAPP do data.db (przed zmianą zrób kopię bazy)")
    parser.add_argument("db")
    parser.add_argument("lava", help=f"plik {LAVA} z raportu ALEAPP")
    args = parser.parse_args()
    import_report(args.db, args.lava)


if __name__ == "__main__":
    main()
