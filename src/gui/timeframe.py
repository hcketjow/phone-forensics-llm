import os
import re
import sqlite3
from datetime import timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from databases import table_exists
from geo import device_zone
from gui import analysis, periods
from timeutil import TIME_FORMAT, parse_utc

MONTH = r"(?:stycz|lut|marc|kwie|maj|czerw|lip|sierp|wrze|pazdz|listop|grud)"
HOUR = rf"(?:godz\w*\.? ?)?(\d{{1,2}})(?::(\d{{2}}))?(?!\d|\s*{MONTH}|[./-]\d)"
DAYPARTS = ((r"\bprzed poludniem\b", 8, 12, "przed południem"), (r"\bpo poludniu\b|\bpopoludni\w*", 12, 18, "po południu"),
            (r"\bwiecz\w*", 18, 24, "wieczorem"), (r"\bw nocy\b|\bnoca\b", 22, 6, "w nocy"),
            (r"\brano\b|\brankiem\b", 5, 12, "rano"), (r"\bw poludnie\b", 11, 14, "w południe"))


@lru_cache(maxsize=64)
def zone_at(db_path, modified):
    with analysis.open_ro(db_path) as database:
        try:
            reference = device_zone(database) if table_exists(database, "files") else None
            return ZoneInfo(reference["zone"]) if reference else timezone.utc
        except (sqlite3.Error, ZoneInfoNotFoundError, KeyError, ValueError):
            return timezone.utc


def phone_zone(db_path):
    return zone_at(db_path, os.path.getmtime(db_path))


def phone_frame(db_path):
    return Timeframe(phone_zone(db_path))


def detect_hours(question):
    text = analysis.strip_pl(question)
    if match := re.search(rf"(?:miedzy|od) {HOUR} (?:a|do|i) {HOUR}", text):
        return clock(match[1], match[2]), clock(match[3], match[4])
    if match := re.search(rf"\bpo {HOUR}", text):
        return clock(match[1], match[2]), 24.0
    if match := re.search(rf"\bprzed {HOUR}", text):
        return 0.0, clock(match[1], match[2])
    if match := re.search(r"\bo (?:godz\w*\.? ?)?(\d{1,2}):(\d{2})\b", text):
        start = clock(match[1], match[2])
        return start, min(24.0, start + 1 / 60)
    return next(((float(start), float(end)) for pattern, start, end, _ in DAYPARTS if re.search(pattern, text)), None)


def clock(hour, minute):
    return min(24.0, int(hour) + int(minute or 0) / 60)


class Timeframe:
    def __init__(self, zone, period=None, hours=None):
        self.zone, self.period, self.hours = zone, period, hours

    def local(self, time_utc):
        moment = parse_utc(time_utc)
        return moment.astimezone(self.zone) if moment else None

    def text(self, time_utc):
        moment = self.local(time_utc)
        return moment.strftime(TIME_FORMAT) if moment else "bez czasu"

    def contains(self, time_utc, period=None):
        period = period or self.period
        if not period and not self.hours:
            return True
        moment = self.local(time_utc)
        if moment is None:
            return False
        day = moment.date()
        if self.hours:
            start, end = self.hours
            hour = moment.hour + moment.minute / 60 + moment.second / 3600
            if start < end and not start <= hour < end:
                return False
            if start > end:
                if end <= hour < start:
                    return False
                if hour < end:
                    day -= timedelta(days=1)
        return not period or periods.in_period(day.isoformat(), period)

    def describe(self):
        parts = [f"okres {periods.describe(self.period)}"] if self.period else []
        if self.hours:
            parts.append("godziny " + "–".join(f"{int(hour)}:{round(hour % 1 * 60):02d}" for hour in self.hours))
        return (", " + ", ".join(parts)) if parts else ""
