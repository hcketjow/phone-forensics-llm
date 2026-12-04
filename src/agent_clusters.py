import argparse
import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import datetime

import numpy
from sklearn.cluster import DBSCAN

from agent_domains import DOMAINS
from databases import ensure_column, table_columns, table_exists

PLACE_RADIUS_KM = 0.15
DUPLICATE_MESSAGE_S = 300
DUPLICATE_CALL_S = 90
INDEX_TABLE = "agent_indeks"
PLACES_TABLE = "agent_miejsca"
IDENTITIES_TABLE = "agent_tozsamosci"
STREET_PREFIX = re.compile(r"^(ul|ulica|al|aleja|aleje|pl|plac|os|osiedle)\.?\s+")
SKIPPED_INDEX_COLUMNS = {"cluster_id", "identity_id", "duplicate_of", "model", "artifact", "found_by", "category", "reason", "direction"}


def plain(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text)).strip()


def place_key(name):
    return STREET_PREFIX.sub("", plain(name))


def phone_key(value):
    digits = re.sub(r"\D", "", str(value or "").split("@")[0])
    return f"tel:{digits[-9:]}" if len(digits) >= 9 else None


def identity_keys(phone=None, email=None, handle=None):
    keys = set()
    for value in (phone, handle):
        if value and (key := phone_key(value)) and (value == phone or "@s.whatsapp.net" in str(value)
                                                    or re.fullmatch(r"\+?[\d\s\-()]+", str(value))):
            keys.add(key)
    if email:
        keys.add(f"mail:{str(email).strip().casefold()}")
    if handle and not re.fullmatch(r"\+?[\d\s\-()]+(@s\.whatsapp\.net)?", str(handle)):
        keys.add(f"id:{str(handle).strip().casefold()}")
    return keys


def seconds(time_utc):
    try:
        return datetime.strptime(str(time_utc)[:19], "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return None


class UnionFind:
    def __init__(self):
        self.parent = {}

    def find(self, item):
        self.parent.setdefault(item, item)
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, first, second):
        self.parent[self.find(first)] = self.find(second)


def cluster_places(database):
    table = DOMAINS["lokalizacje"].table
    if not table_exists(database, table):
        return 0
    ensure_column(database, table, "cluster_id", "INTEGER")
    rows = database.execute(f"SELECT rowid, time_utc, latitude, longitude, place, address, reliability, found_by, source "
                            f"FROM {table}").fetchall()
    with_coords = [row for row in rows if row[2] is not None and row[3] is not None]
    groups = UnionFind()
    if with_coords:
        labels = DBSCAN(eps=PLACE_RADIUS_KM / 6371.0, min_samples=1, metric="haversine", algorithm="ball_tree").fit_predict(
            numpy.radians([[row[2], row[3]] for row in with_coords]))
        first_of = {}
        for row, label in zip(with_coords, labels):
            groups.union(row[0], first_of.setdefault(label, row[0]))
    by_name = {}
    for row in rows:
        for name in (row[4], row[5]):
            if name and (key := place_key(name)) and len(key) >= 3:
                by_name.setdefault(key, []).append(row[0])
    has_coords = {row[0] for row in with_coords}
    for members in by_name.values():
        coordinate_roots = {groups.find(rowid) for rowid in members if rowid in has_coords}
        joined = members if len(coordinate_roots) <= 1 else [rowid for rowid in members if rowid not in has_coords]
        for rowid in joined[1:]:
            groups.union(rowid, joined[0])
    clusters = {}
    for row in rows:
        clusters.setdefault(groups.find(row[0]), []).append(row)
    database.execute(f"DROP TABLE IF EXISTS {PLACES_TABLE}")
    database.execute(f"""CREATE TABLE {PLACES_TABLE} (id INTEGER PRIMARY KEY, label, latitude REAL, longitude REAL,
        records INTEGER, days INTEGER, first_utc, last_utc, names, reliability, sources)""")
    rank = {"wysoka": 0, "średnia": 1, "niska": 2}
    ordered = sorted(clusters.values(), key=lambda members: -len(members))
    for number, members in enumerate(ordered, 1):
        coords = [(row[2], row[3]) for row in members if row[2] is not None]
        names = Counter(name for row in members for name in (row[4], row[5]) if name)
        times = sorted(row[1] for row in members if row[1])
        latitude = round(float(numpy.mean([point[0] for point in coords])), 6) if coords else None
        longitude = round(float(numpy.mean([point[1] for point in coords])), 6) if coords else None
        label = names.most_common(1)[0][0] if names else f"punkt {latitude:.4f}, {longitude:.4f}"
        database.execute(f"INSERT INTO {PLACES_TABLE} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            number, label, latitude, longitude, len(members), len({time[:10] for time in times}),
            times[0] if times else None, times[-1] if times else None,
            " | ".join(name for name, _ in names.most_common(5)),
            min((row[6] for row in members), key=lambda value: rank.get(value, 3)),
            " | ".join(sorted({row[8] for row in members if row[8]})[:5])))
        database.executemany(f"UPDATE {table} SET cluster_id = ? WHERE rowid = ?", [(number, row[0]) for row in members])
    return len(ordered)


def cluster_identities(database):
    people, accounts = DOMAINS["osoby"].table, DOMAINS["konta"].table
    groups, names_of, entries = UnionFind(), {}, []
    if table_exists(database, people):
        for rowid, name, phone, email, handle in database.execute(f"SELECT rowid, name, phone, email, handle FROM {people}"):
            entries.append((people, rowid, name, identity_keys(phone, email, handle)))
    if table_exists(database, accounts):
        for rowid, name, login in database.execute(f"SELECT rowid, name, login FROM {accounts}"):
            login_email = login if login and "@" in str(login) and "." in str(login).split("@")[-1] else None
            entries.append((accounts, rowid, name, identity_keys(None, login_email, None if login_email else login)))
    for _, _, name, keys in entries:
        keys = sorted(keys)
        for key in keys[1:]:
            groups.union(key, keys[0])
        if keys and name:
            names_of.setdefault(plain(name), set()).add(keys[0])
    for name, keys in names_of.items():
        roots = {groups.find(key) for key in keys}
        if len(roots) == 1:
            groups.union(f"name:{name}", next(iter(roots)))
    identities = {}
    for table, rowid, name, keys in entries:
        anchor = sorted(keys)[0] if keys else (f"name:{plain(name)}" if name else None)
        if anchor:
            identities.setdefault(groups.find(anchor), []).append((table, rowid, name, keys))
    database.execute(f"DROP TABLE IF EXISTS {IDENTITIES_TABLE}")
    database.execute(f"""CREATE TABLE {IDENTITIES_TABLE} (id INTEGER PRIMARY KEY, label, names, phones, emails, handles,
        records INTEGER, messages INTEGER, calls INTEGER, first_utc, last_utc)""")
    key_to_identity = {}
    for table in (people, accounts):
        if table_exists(database, table):
            ensure_column(database, table, "identity_id", "INTEGER")
    for number, (root, members) in enumerate(sorted(identities.items(), key=lambda item: -len(item[1])), 1):
        keys = set().union(*(member[3] for member in members))
        for key in keys:
            key_to_identity[key] = number
        names = Counter(member[2] for member in members if member[2])
        key_to_identity[f"name:{plain(names.most_common(1)[0][0])}" if names else root] = number
        label = names.most_common(1)[0][0] if names else sorted(keys)[0].split(":", 1)[1]
        database.execute(f"INSERT INTO {IDENTITIES_TABLE} (id, label, names, phones, emails, handles, records) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", (
                       number, label, " | ".join(name for name, _ in names.most_common(5)),
                       " | ".join(sorted(key[4:] for key in keys if key.startswith("tel:"))),
                       " | ".join(sorted(key[5:] for key in keys if key.startswith("mail:"))),
                       " | ".join(sorted(key[3:] for key in keys if key.startswith("id:"))[:5]), len(members)))
        for table, rowid, _, _ in members:
            database.execute(f"UPDATE {table} SET identity_id = ? WHERE rowid = ?", (number, rowid))
    link_contacts(database, key_to_identity)
    return len(identities)


def link_contacts(database, key_to_identity):
    for domain, columns, counter in (("wiadomosci", ("contact", "contact_name"), "messages"),
                                     ("polaczenia", ("number", "contact", "contact_name"), "calls")):
        table = DOMAINS[domain].table
        if not table_exists(database, table):
            continue
        ensure_column(database, table, "identity_id", "INTEGER")
        updates = []
        for row in database.execute(f"SELECT rowid, {', '.join(columns)} FROM {table}"):
            identity = None
            for value in row[1:-1]:
                for key in identity_keys(value if columns[0] == "number" else None, None, value):
                    identity = identity or key_to_identity.get(key)
            if identity is None and row[-1]:
                identity = key_to_identity.get(f"name:{plain(row[-1])}")
            if identity:
                updates.append((identity, row[0]))
        database.executemany(f"UPDATE {table} SET identity_id = ? WHERE rowid = ?", updates)
        database.execute(f"""UPDATE {IDENTITIES_TABLE} SET {counter} = (SELECT COUNT(*) FROM {table}
            WHERE {table}.identity_id = {IDENTITIES_TABLE}.id AND {table}.duplicate_of IS NULL)""")
    for domain in ("wiadomosci", "polaczenia"):
        table = DOMAINS[domain].table
        if table_exists(database, table):
            database.execute(f"""UPDATE {IDENTITIES_TABLE} SET
                first_utc = MIN(COALESCE(first_utc, '9999'), COALESCE((SELECT MIN(time_utc) FROM {table}
                    WHERE identity_id = {IDENTITIES_TABLE}.id), '9999')),
                last_utc = MAX(COALESCE(last_utc, ''), COALESCE((SELECT MAX(time_utc) FROM {table}
                    WHERE identity_id = {IDENTITIES_TABLE}.id), ''))""")
    database.execute(f"UPDATE {IDENTITIES_TABLE} SET first_utc = NULL WHERE first_utc = '9999'")
    database.execute(f"UPDATE {IDENTITIES_TABLE} SET last_utc = NULL WHERE last_utc = ''")


def mark_duplicates(database, domain, key_columns, window_s):
    table = DOMAINS[domain].table
    if not table_exists(database, table):
        return 0
    ensure_column(database, table, "duplicate_of", "INTEGER")
    database.execute(f"UPDATE {table} SET duplicate_of = NULL")
    reliability_rank = "CASE reliability WHEN 'wysoka' THEN 0 WHEN 'średnia' THEN 1 ELSE 2 END"
    rows = database.execute(f"SELECT rowid, time_utc, {', '.join(key_columns)} FROM {table} "
                            f"ORDER BY {reliability_rank}, rowid").fetchall()
    kept, duplicates = {}, []
    for rowid, time_utc, *values in rows:
        key = tuple(phone_key(value) or plain(value)[:200] for value in values)
        if not any(key):
            continue
        moment = seconds(time_utc)
        match = next((original for original, original_time in kept.get(key, [])
                      if moment is None or original_time is None or abs(moment - original_time) <= window_s), None)
        if match:
            duplicates.append((match, rowid))
        else:
            kept.setdefault(key, []).append((rowid, moment))
    database.executemany(f"UPDATE {table} SET duplicate_of = ? WHERE rowid = ?", duplicates)
    return len(duplicates)


def row_text(names, row, labels):
    parts = [f"{name}: {value}" for name, value in zip(names, row) if value not in (None, "") and name not in SKIPPED_INDEX_COLUMNS
             and name not in ("time_utc",)]
    return "; ".join(parts + labels)


def build_index(database):
    database.execute(f"DROP TABLE IF EXISTS {INDEX_TABLE}")
    database.execute(f"""CREATE VIRTUAL TABLE {INDEX_TABLE} USING fts5(domain UNINDEXED, row_id UNINDEXED,
        time_utc UNINDEXED, place_id UNINDEXED, identity_id UNINDEXED, text, tokenize = 'unicode61 remove_diacritics 2')""")
    places = dict(database.execute(f"SELECT id, label FROM {PLACES_TABLE}")) if table_exists(database, PLACES_TABLE) else {}
    identities = (dict(database.execute(f"SELECT id, label || ' (' || COALESCE(phones, '') || ' ' || COALESCE(emails, '') || ')' "
                                        f"FROM {IDENTITIES_TABLE}")) if table_exists(database, IDENTITIES_TABLE) else {})
    total = 0
    for domain in DOMAINS.values():
        if not table_exists(database, domain.table):
            continue
        names = table_columns(database, domain.table)
        database.execute(f"CREATE INDEX IF NOT EXISTS {domain.table}_time ON {domain.table} (time_utc)")
        for column in ("cluster_id", "identity_id"):
            if column in names:
                database.execute(f"CREATE INDEX IF NOT EXISTS {domain.table}_{column} ON {domain.table} ({column})")
        where = "WHERE duplicate_of IS NULL" if "duplicate_of" in names else ""
        batch = []
        for rowid, *row in database.execute(f"SELECT rowid, * FROM {domain.table} {where}"):
            record = dict(zip(names, row))
            labels = []
            if record.get("cluster_id") in places:
                labels.append(f"miejsce: {places[record['cluster_id']]}")
            if record.get("identity_id") in identities:
                labels.append(f"osoba: {identities[record['identity_id']]}")
            batch.append((domain.name, rowid, record.get("time_utc"), record.get("cluster_id"),
                          record.get("identity_id"), row_text(names, row, labels)))
        database.executemany(f"INSERT INTO {INDEX_TABLE} VALUES (?, ?, ?, ?, ?, ?)", batch)
        total += len(batch)
    return total


def run(database_path):
    database = sqlite3.connect(database_path, timeout=30)
    try:
        places = cluster_places(database)
        message_duplicates = mark_duplicates(database, "wiadomosci", ("body",), DUPLICATE_MESSAGE_S)
        call_duplicates = mark_duplicates(database, "polaczenia", ("number",), DUPLICATE_CALL_S)
        identities = cluster_identities(database)
        indexed = build_index(database)
        database.commit()
    finally:
        database.close()
    print(f"  miejsca: {places}; tożsamości: {identities}; duplikaty wiadomości: {message_duplicates}, "
          f"połączeń: {call_duplicates}; w indeksie: {indexed} rekordów")
    return {"places": places, "identities": identities, "indexed": indexed}


def main():
    parser = argparse.ArgumentParser(description="Łączy znaleziska agentów (miejsca, tożsamości, duplikaty) i buduje indeks")
    parser.add_argument("db", help="data.db z wynikami agentów")
    run(parser.parse_args().db)


if __name__ == "__main__":
    main()
