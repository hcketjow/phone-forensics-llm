import json
import re

from agent_fields import EMBEDDED_COORDS, clean_coordinates, clean_email, clean_mac, clean_url, decoded

PROFILE_RECORDS = 3000
INTERNATIONAL_PHONE = re.compile(r"^\+\d{10,14}$|^\d{10,14}@s\.whatsapp\.net$")
LATITUDE_NAMES = re.compile(r"(?i)(^|_)(lat|latitude)$|latitude")
LONGITUDE_NAMES = re.compile(r"(?i)(^|_)(lng|lon|long|longitude)$|longitude")
SYSTEM_EMAIL = re.compile(r"(?i)no-?reply|noreply|@(google|android|samsung|whatsapp|facebook|microsoft)\.com$")
FEATURE_NAMES = {"coordinates": "współrzędne", "email": "e-maile", "phone": "numery +48/międzynarodowe",
                 "url": "adresy URL", "mac": "adresy MAC", "text": "zdania pisane przez człowieka"}
FORCED_DOMAINS = {"coordinates": "lokalizacje", "email": "osoby", "phone": "osoby", "mac": "urzadzenie"}


def human_text(value):
    if len(value) < 20 or len(value.split()) < 4 or value.lstrip()[:1] in "[{<":
        return False
    letters = len(re.findall(r"[^\W\d_]", value))
    return letters / len(value) > 0.6 and not clean_url(value)


def value_features(column, value):
    if value is None or isinstance(value, (dict, list)):
        return set()
    if isinstance(value, (int, float)):
        return set()
    text = decoded(value).strip()
    if not text:
        return set()
    features = set()
    if clean_email(text) and not SYSTEM_EMAIL.search(text):
        features.add("email")
    if INTERNATIONAL_PHONE.match(text):
        features.add("phone")
    if clean_url(text):
        features.add("url")
    if clean_mac(text):
        features.add("mac")
    if human_text(text):
        features.add("text")
    match = EMBEDDED_COORDS.search(text)
    if match and clean_coordinates(*match.groups())[0] is not None:
        features.add("coordinates")
    return features


def coordinate_columns(record):
    latitude = [column for column in record if LATITUDE_NAMES.search(column)]
    longitude = [column for column in record if LONGITUDE_NAMES.search(column)]
    for lat_column in latitude:
        for lon_column in longitude:
            if clean_coordinates(record.get(lat_column), record.get(lon_column))[0] is not None:
                return lat_column, lon_column
    return None


def profile_records(records):
    columns, hit_rows = {}, {}
    for index, (_, record) in enumerate(records[:PROFILE_RECORDS]):
        if not isinstance(record, dict):
            continue
        pair = coordinate_columns(record)
        if pair:
            columns.setdefault("coordinates", set()).add("/".join(pair))
            hit_rows.setdefault("coordinates", []).append(index)
        for column, value in record.items():
            for feature in value_features(column, value):
                columns.setdefault(feature, set()).add(column)
                hit_rows.setdefault(feature, []).append(index)
    return {"columns": {feature: sorted(found)[:4] for feature, found in columns.items()},
            "rows": {feature: sorted(set(rows))[:50] for feature, rows in hit_rows.items()},
            "counts": {feature: len(set(rows)) for feature, rows in hit_rows.items()}}


def describe(profile):
    if not profile or not profile["columns"]:
        return ""
    return "; ".join(f"{FEATURE_NAMES[feature]} ({', '.join(columns)})"
                     for feature, columns in sorted(profile["columns"].items()))


def forced_domains(profile):
    if not profile:
        return {}
    return {FORCED_DOMAINS[feature]: f"treść: {FEATURE_NAMES[feature]} w {', '.join(columns)}"
            for feature, columns in profile["columns"].items() if feature in FORCED_DOMAINS}


def load_profile_records(database, copy_table, kind):
    lower_bound, upper_bound = copy_table + ":", copy_table + ";"
    if kind.startswith("key-value"):
        merged = {}
        for key, value in database.execute("SELECT key, value FROM settings WHERE artifact >= ? AND artifact < ?",
                                           (lower_bound, upper_bound)):
            if key is not None:
                merged.setdefault(str(key), value)
        return [(copy_table, merged)] if merged else []
    records = []
    for table in ("events", "app_data"):
        for artifact, data in database.execute(f"SELECT artifact, data FROM {table} WHERE artifact >= ? AND artifact < ? "
                                               f"LIMIT {PROFILE_RECORDS}", (lower_bound, upper_bound)):
            try:
                records.append((artifact, json.loads(data)))
            except (TypeError, ValueError):
                continue
    return records


def profile_catalog(database, tables):
    return {table["copy_table"]: profile_records(load_profile_records(database, table["copy_table"], table["kind"]))
            for table in tables}
