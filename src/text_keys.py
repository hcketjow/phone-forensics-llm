import re
import unicodedata
from datetime import datetime


def plain(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text)).strip()


def phone_key(value):
    digits = re.sub(r"\D", "", str(value or "").split("@")[0])
    return f"tel:{digits[-9:]}" if len(digits) >= 9 else None


def seconds(time_utc):
    try:
        return datetime.strptime(str(time_utc)[:19], "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return None
