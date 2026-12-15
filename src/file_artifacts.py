import mmap
import os
import re
import struct
from datetime import datetime, timezone

from PIL import Image

TOKEN = re.compile(r"[A-Za-z0-9+/=_\-]{24,}")
MAPS_CS_HEADER = 8
FEATURE_ID = re.compile(rb"0x[0-9a-f]{1,16}:0x[0-9a-f]{1,16}")
RAW_LATLNG = re.compile(rb"(?s)\x19(.{8})[\x11\x21](.{8})|[\x11\x21](.{8})\x19(.{8})")
LATLNG_WINDOW = 48
JAVA_STREAM = b"\xac\xed\x00\x05"
MY_LOCATION = b"ENTITY_TYPE_MY_LOCATION"
ROUTE_HEADER_BYTES = 4096
JAVA_STRING = re.compile(rb"t\x00(.)", re.S)
TRAVEL_MODES = {"DRIVE", "TRANSIT", "WALK", "BICYCLE", "TWO_WHEELER", "TAXI", "FLY", "MIXED"}
ROUTE_TIME_MS = (1.48e12, 2.1e12)
IMS_LINE = re.compile(r"^(\d{2})-(\d{2}) (\d{2}:\d{2}:\d{2}) 0x([0-9A-F]{8}):(.*)$")
IMS_KEEP = (("REG OK", "network registered"), ("DEREG", "network deregistered"),
            ("REG FAIL", "registration failed"), ("PDN FAIL", "data connection (PDN) lost"),
            ("IncomingCall", "incoming call"), ("Reason:", "call ended"),
            ("ABSENT", "SIM absent"), ("NOTI SIM", "SIM event"), ("INIT SW", "IMS stack start"))
RADIO_TECHNOLOGIES = {"13": "LTE", "20": "5G NR", "3": "3G", "1": "2G", "18": "Wi-Fi calling"}
SERVICE_START = re.compile(r"^(\d{2})/(\d{2})/(\d{4}) (\d{2}:\d{2}:\d{2})\.\d+\s+> Created")
ISO6709 = re.compile(rb"\xa9xyz.{4}([+-]\d{1,2}(?:\.\d+)?)([+-]\d{1,3}(?:\.\d+)?)", re.S)
VIDEO_GPS_MAX_BYTES = 512 * 1024 * 1024


def to_utc(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    for lower_bound, upper_bound, seconds in ((1e16, 2e16, number / 1e6 - 11644473600), (1e15, 2e15, number / 1e6),
                               (1e12, 2e12, number / 1e3), (1e9, 2e9, number)):
        if lower_bound <= number < upper_bound:
            return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return None


def pb_varint(data, cursor):
    result = shift = 0
    while True:
        byte = data[cursor]
        cursor += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return result, cursor
        if shift > 63:
            raise ValueError("varint too long")


def pb_message(data, base=0, depth=0):
    fields, cursor = [], 0
    while cursor < len(data):
        offset = base + cursor
        key, cursor = pb_varint(data, cursor)
        number, wire = key >> 3, key & 7
        if number == 0:
            raise ValueError("field 0")
        if wire == 0:
            value, cursor = pb_varint(data, cursor)
            fields.append((number, "v", value, offset))
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            if cursor + size > len(data):
                raise ValueError("truncated")
            raw = data[cursor:cursor + size]
            value = struct.unpack("<d", raw)[0] if wire == 1 else raw
            fields.append((number, "d" if wire == 1 else "f", value, offset))
            cursor += size
        elif wire == 2:
            size, cursor = pb_varint(data, cursor)
            if cursor + size > len(data):
                raise ValueError("truncated")
            chunk, start = data[cursor:cursor + size], base + cursor
            cursor += size
            fields.append(pb_length_delimited(number, chunk, start, depth, offset))
        else:
            raise ValueError("unsupported wire type")
    return fields


def pb_length_delimited(number, chunk, start, depth, offset):
    if chunk and depth < 40:
        try:
            return number, "m", pb_message(chunk, start, depth + 1), offset
        except (ValueError, IndexError):
            pass
    text = pb_text(chunk)
    return (number, "s", text, offset) if text is not None else (number, "b", chunk, offset)


def pb_text(chunk):
    try:
        text = chunk.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if text and text.isprintable() else None


def valid_point(latitude, longitude):
    return (-90 <= latitude <= 90 and -180 <= longitude <= 180 and (latitude, longitude) != (0, 0)
            and not (latitude.is_integer() and longitude.is_integer()))


def pb_latlng(fields):
    doubles = {field_number: value for field_number, kind, value, _ in fields if kind == "d"}
    latitude, longitude = doubles.get(3), doubles.get(4, doubles.get(2))
    return (latitude, longitude) if latitude is not None and longitude is not None and valid_point(latitude, longitude) else None


def place_text(strings):
    texts = [string for string in dict.fromkeys(strings) if not FEATURE_ID.fullmatch(string.encode())
             and 2 < len(string) <= 150 and re.search(r"[^\W\d_]", string) and not TOKEN.fullmatch(string)
             and "://" not in string and "/" not in string.split(" ")[0]]
    texts = [text for text in texts if not any(text != other and text in other for other in texts)]
    return "; ".join(texts) or None


def maps_cache_points(data):
    try:
        root = pb_message(data[MAPS_CS_HEADER:], MAPS_CS_HEADER)
    except (ValueError, IndexError):
        return []
    points = []

    def walk(fields, ancestors):
        children = [(value, offset) for _, kind, value, offset in fields if kind == "m"]
        corners = [child for child, _ in children if pb_latlng(child)]
        for child, offset in children:
            point = pb_latlng(child)
            if point and len(corners) < 2:
                strings = [value for _, kind, value, _ in fields if kind == "s"]
                raw_time = next((value for level in [fields] + ancestors[::-1]
                                 for _, kind, value, _ in level if kind == "v" and to_utc(value)), None)
                points.append((*point, place_text(strings), raw_time, offset))
            elif not point:
                walk(child, ancestors + [fields])

    walk(root, [])
    return points


def texts_after(data, position, limit=3):
    found, cursor = [], position
    while len(found) < limit:
        try:
            key, cursor = pb_varint(data, cursor)
            if key & 7 != 2:
                break
            size, cursor = pb_varint(data, cursor)
        except IndexError:
            break
        text = pb_text(data[cursor:cursor + size])
        if text is None:
            break
        found.append(text)
        cursor += size
    return found


def text_before(data, position, gap=4, span=120):
    for end in range(position, max(0, position - gap) - 1, -1):
        for start in range(end - 2, max(0, end - span) - 1, -1):
            if data[start] & 7 == 2 and data[start] >> 3 and data[start + 1] == end - start - 2:
                text = pb_text(data[start + 2:end])
                if text:
                    return text
    return None


def maps_storage_points(data):
    places = []
    for match in FEATURE_ID.finditer(data):
        start, end = match.span()
        if start == 0 or data[start - 1] != end - start:
            continue
        best = None
        for coordinate_match in RAW_LATLNG.finditer(data, max(0, start - LATLNG_WINDOW), min(len(data), end + LATLNG_WINDOW)):
            lat_raw, lon_raw = (coordinate_match.group(1), coordinate_match.group(2)) if coordinate_match.group(1) is not None else (coordinate_match.group(4), coordinate_match.group(3))
            latitude, longitude = struct.unpack("<d", lat_raw)[0], struct.unpack("<d", lon_raw)[0]
            distance = start - coordinate_match.end() if coordinate_match.end() <= start else coordinate_match.start() - end
            if valid_point(latitude, longitude) and distance >= 0 and (best is None or distance < best[0]):
                best = (distance, latitude, longitude, coordinate_match.start())
        if not best:
            continue
        strings = texts_after(data, end)
        if not place_text(strings):
            strings = [text for text in [text_before(data, best[3] - 2)] if text]
        places.append((match.group().decode(), best[1], best[2], place_text(strings), start))
    return places


def java_strings(data, start, end):
    found = []
    for match in JAVA_STRING.finditer(data, max(0, start), min(len(data), end)):
        size = match.group(1)[0]
        text = pb_text(data[match.end():match.end() + size])
        if (text and size >= 3 and re.search(r"[^\W\d_]", text) and not text.startswith(("L", "[", "java"))
                and not re.fullmatch(r"[A-Z0-9_]+", text) and not TOKEN.fullmatch(text)):
            found.append(text)
    return found


def maps_route_points(data):
    if not data.startswith(JAVA_STREAM) or b"ENTITY_TYPE_" not in data[:ROUTE_HEADER_BYTES]:
        return []
    head = data[:ROUTE_HEADER_BYTES]
    raw_time = None
    marker = head.find(b"xp")
    if marker > 0 and len(head) >= marker + 18:
        for value in struct.unpack(">qq", head[marker + 2:marker + 18]):
            if ROUTE_TIME_MS[0] <= value <= ROUTE_TIME_MS[1]:
                raw_time = value
                break
    mode = re.search(rb"xpt\x00.([A-Z_]{3,20})", head, re.S)
    mode = mode.group(1).decode() if mode and mode.group(1).decode() in TRAVEL_MODES else None
    waypoints, cursor = [], 0
    while cursor <= len(head) - 16:
        latitude, longitude = struct.unpack_from(">dd", head, cursor)
        names = (java_strings(head, cursor + 16, cursor + 56)
                 if valid_point(latitude, longitude) and abs(latitude) > 0.01 and abs(longitude) > 0.01 else [])
        if names:
            name = names[0]
            labels = java_strings(head, cursor - 160, cursor)
            label = labels[-1] if labels else None
            is_me = MY_LOCATION in head[max(0, cursor - 80):cursor]
            place = (name if is_me or not label else label if name in label else f"{label}; {name}")
            waypoints.append([latitude, longitude, place, is_me, cursor])
            cursor += 16
        else:
            cursor += 1
    if not waypoints:
        return []
    rows = []
    for index, (latitude, longitude, place, is_me, offset) in enumerate(waypoints):
        role = ("device position" if is_me else "origin" if index == 0 and len(waypoints) > 1
                else "destination" if index == len(waypoints) - 1 else "waypoint")
        rows.append((role, latitude, longitude, place, raw_time, mode, offset))
    return rows


def ims_log_events(text, last_year, last_month):
    events, run = [], None

    def close_run():
        if run and run[4] > 0:
            events.append((run[0], "network registered (last refresh)", run[2], run[3]))

    for number, line in enumerate(text.splitlines(), 1):
        match = IMS_LINE.match(line.strip())
        if not match:
            continue
        month, day, clock, code, body = match.groups()
        year = last_year - 1 if int(month) > last_month else last_year
        when = f"{year}-{month}-{day} {clock}"
        if code.startswith("5"):
            kind = "SMS sent (IMS)" if code == "50000001" else "SMS received (IMS)" if code in (
                "50000002", "50000003") else None
            if kind is None:
                continue
        else:
            kind = next((label for key, label in IMS_KEEP if key in body), None)
        if not kind:
            continue
        details = body.strip()
        if kind == "network registered":
            parts = details.split(":")
            operator = parts[2] if len(parts) > 2 else ""
            radio_technology = RADIO_TECHNOLOGIES.get(parts[1], "rat " + parts[1]) if len(parts) > 1 else ""
            details = f"{operator} {radio_technology}".strip()
            if run and run[2] == details:
                run = (when, kind, details, number, run[4] + 1)
                continue
            close_run()
            run = (when, kind, details, number, 0)
        else:
            close_run()
            run = None
            if events and events[-1][0] == when and events[-1][1] == kind:
                continue
        events.append((when, kind, details, number))
    close_run()
    return events


def service_start_times(text):
    out = []
    for line in text.splitlines():
        match = SERVICE_START.match(line.strip())
        if match:
            month, day, year, clock = match.groups()
            out.append(datetime.strptime(f"{year}-{month}-{day} {clock}", "%Y-%m-%d %H:%M:%S"))
    return out


def cluster_times(times, gap_s=120):
    starts = []
    for timestamp in sorted(set(times)):
        if not starts or (timestamp - starts[-1][1]).total_seconds() > gap_s:
            starts.append([timestamp, timestamp])
        else:
            starts[-1][1] = timestamp
    return [start for start, _ in starts]


def video_gps(path):
    try:
        with open(path, "rb") as video_file:
            if os.fstat(video_file.fileno()).st_size > VIDEO_GPS_MAX_BYTES:
                return None, None
            with mmap.mmap(video_file.fileno(), 0, access=mmap.ACCESS_READ) as data:
                match = ISO6709.search(data)
    except (OSError, ValueError):
        return None, None
    if not match:
        return None, None
    latitude, longitude = float(match.group(1)), float(match.group(2))
    return (latitude, longitude) if valid_point(latitude, longitude) else (None, None)


def image_gps(path):
    try:
        with Image.open(path) as image:
            exif = image.getexif()
            gps_info = exif.get_ifd(0x8825)
            taken = exif.get_ifd(0x8769).get(36867) or exif.get(306)
    except Exception:
        return None, None, None
    taken = str(taken).replace(":", "-", 2) if taken else None

    def degrees(value, hemisphere):
        decimal = float(value[0]) + float(value[1]) / 60 + float(value[2]) / 3600
        return -decimal if hemisphere in ("S", "W") else decimal
    try:
        latitude, longitude = degrees(gps_info[2], gps_info.get(1, "N")), degrees(gps_info[4], gps_info.get(3, "E"))
    except (KeyError, TypeError, ValueError, ZeroDivisionError, IndexError):
        return None, None, taken
    return (latitude, longitude, taken) if valid_point(latitude, longitude) else (None, None, taken)


def mtk_last_fix(path):
    try:
        with open(path, "rb") as fix_file:
            data = fix_file.read()
    except OSError:
        return []
    out, seen = [], set()
    for offset in range(len(data) - 16):
        try:
            latitude = struct.unpack_from("<d", data, offset)[0]
            longitude = struct.unpack_from("<d", data, offset + 8)[0]
        except struct.error:
            continue
        if (valid_point(latitude, longitude) and abs(latitude) > 0.5 and abs(longitude) > 0.5
                and not latitude.is_integer() and not longitude.is_integer()):
            key = (round(latitude, 5), round(longitude, 5))
            if key not in seen:
                seen.add(key)
                out.append((latitude, longitude, offset))
    return out
