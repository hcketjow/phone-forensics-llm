import json
import re

from databases import table_exists


def number_key(text, lids=None):
    raw = str(text or "").strip()
    digits = re.sub(r"\D", "", re.split(r"[@.:]", raw)[0] if "@lid" in raw else raw.split("@")[0])
    if "@lid" in raw:
        return (lids or {}).get(digits) or (f"lid:{digits}" if digits else None)
    return digits[-9:] if 7 <= len(digits) <= 15 else None


def copied_rows(database, prefix):
    for table in ("app_data", "events"):
        if not table_exists(database, table):
            continue
        for row in database.execute(f"SELECT data FROM {table} WHERE artifact >= ? AND artifact < ?", (prefix + ":", prefix + ";")):
            try:
                yield json.loads(row[0])
            except (TypeError, ValueError):
                continue


def lid_numbers(database):
    found = {}
    for row in copied_rows(database, "com_whatsapp__wa_db__wa_address_book"):
        if "@lid" in str(row.get("jid") or "") and number_key(row.get("number")):
            found[str(row["jid"]).split("@")[0]] = number_key(row["number"])
    jids = {row.get("_id"): row for row in copied_rows(database, "com_whatsapp__msgstore_db__jid")}
    for row in copied_rows(database, "com_whatsapp__msgstore_db__jid_map"):
        lid, phone = jids.get(row.get("lid_row_id")), jids.get(row.get("jid_row_id"))
        if lid and phone and lid.get("server") == "lid" and number_key(phone.get("user")):
            found[str(lid["user"])] = number_key(phone["user"])
    return found


def assign_contact_names(database):
    lids, names, counts = lid_numbers(database), {}, {}
    for name, value in database.execute("SELECT name, value FROM contacts WHERE name IS NOT NULL"):
        if number_key(value, lids):
            names.setdefault(number_key(value, lids), name)
    for table, column in (("messages", "contact"), ("calls", "number")):
        updates = [(names[key], rowid) for rowid, value in database.execute(f"SELECT rowid, {column} FROM {table}").fetchall()
                   if (key := number_key(value, lids)) in names]
        database.executemany(f"UPDATE {table} SET contact_name = ? WHERE rowid = ?", updates)
        counts[table] = len(updates)
    return counts
