from datetime import datetime, timezone


def to_utc(value):
    if value is None or value == "":
        return None
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    try:
        if isinstance(value, (int, float)):
            timestamp = float(value)
            while abs(timestamp) > 1e11:
                timestamp /= 1000
            result = datetime.fromtimestamp(timestamp, timezone.utc)
        else:
            text = str(value).strip()
            try:
                result = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                result = datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
            if result.tzinfo is None:
                result = result.replace(tzinfo=timezone.utc)
            else:
                result = result.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return result.strftime("%Y-%m-%d %H:%M:%S")


WEBKIT_EPOCH_OFFSET_S = 11644473600


def webkit_to_utc(value):
    if value in (None, "", 0, "0"):
        return None
    try:
        seconds = int(value) / 1_000_000 - WEBKIT_EPOCH_OFFSET_S
    except (TypeError, ValueError):
        return None
    return to_utc(seconds) if seconds > 0 else None
