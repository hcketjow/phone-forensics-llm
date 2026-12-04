from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from databases import table_columns, table_exists
from geo import device_zone

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
TABLES = ("photos", "voices", "image_analysis", "transcriptions")
SHIFT_S, TOLERANCE_S, MIN_SAMPLES, MIN_SHARE = 3600, 3, 3, 0.9


def parsed(time_utc):
    try:
        return datetime.strptime(str(time_utc)[:19], TIME_FORMAT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def is_summer(moment, zone):
    return bool(moment.astimezone(zone).dst())


def samples(database, zone):
    media = {}
    for path, modified in database.execute("SELECT device_path, modified_utc FROM media WHERE device_path LIKE '/storage/emulated/%' AND modified_utc IS NOT NULL"):
        media["/media/" + path.removeprefix("/storage/emulated/")] = parsed(modified)
    for table in ("photos", "voices"):
        for path, stored in database.execute(f"SELECT path, file_time_utc FROM {table} WHERE path LIKE '%/media/%'"):
            modified, moment = media.get("/media/" + str(path).split("/media/", 1)[-1]), parsed(stored)
            if modified and moment:
                yield is_summer(modified, zone), (moment - modified).total_seconds()


def shifted_summer_times(database, zone):
    found = list(samples(database, zone))
    summer = [abs(difference - SHIFT_S) <= TOLERANCE_S for is_dst, difference in found if is_dst]
    winter = [abs(difference) <= TOLERANCE_S for is_dst, difference in found if not is_dst]
    return len(summer) >= MIN_SAMPLES and sum(summer) / len(summer) >= MIN_SHARE and (not winter or sum(winter) / len(winter) >= MIN_SHARE)


def correct_file_times(database):
    reference = device_zone(database) if table_exists(database, "files") else None
    if not reference or not table_exists(database, "media"):
        return 0
    zone = ZoneInfo(reference["zone"])
    if not shifted_summer_times(database, zone):
        return 0
    corrected = 0
    for table in TABLES:
        if not table_exists(database, table):
            continue
        for rowid, artifact, stored in database.execute(f"SELECT rowid, artifact, file_time_utc FROM {table} WHERE file_time_utc IS NOT NULL").fetchall():
            moment = parsed(stored)
            right = moment - timedelta(seconds=SHIFT_S) if moment else None
            if right is None or not is_summer(right, zone):
                continue
            right = right.strftime(TIME_FORMAT)
            database.execute(f"UPDATE {table} SET file_time_utc = ? WHERE rowid = ?", (right, rowid))
            for (agent_table,) in database.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'agent_%'").fetchall():
                if {"artifact", "time_utc"} <= set(table_columns(database, agent_table)):
                    database.execute(f"UPDATE {agent_table} SET time_utc = ? WHERE artifact = ? AND time_utc = ?", (right, artifact, stored))
            corrected += 1
    return corrected
