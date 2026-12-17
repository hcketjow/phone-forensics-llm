import re
import unicodedata
from datetime import datetime

from timeutil import TIME_FORMAT


def plain(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text)).strip()


def phone_key(value):
    digits = re.sub(r"\D", "", str(value or "").split("@")[0])
    return f"tel:{digits[-9:]}" if len(digits) >= 9 else None


def system_sender(sender):
    if sender is None or not str(sender).strip():
        return False
    return len(re.sub(r"\D", "", str(sender).split("@")[0])) < 7


def seconds(time_utc):
    try:
        return datetime.strptime(str(time_utc)[:19], TIME_FORMAT).timestamp()
    except ValueError:
        return None
