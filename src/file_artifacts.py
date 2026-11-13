"""
Decoders for artifacts that are not plain SQLite columns: Google Maps protobuf caches (files/*.cs,
gmm_storage place pages and route requests), Samsung IMS logs (network registration, boots) and GPS
stored in photos / videos. They take bytes, text or a path and return plain rows; the Merger in
collect_extracted_data.py inserts them into `locations` / `device_state`. Nothing here writes to the
extraction.
"""
import os
import re
import struct
from datetime import datetime, timezone

TOKEN = re.compile(r"[A-Za-z0-9+/=_\-]{24,}")


def to_utc(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    for low, high, seconds in ((1e16, 2e16, v / 1e6 - 11644473600), (1e15, 2e15, v / 1e6),
                               (1e12, 2e12, v / 1e3), (1e9, 2e9, v)):
        if low <= v < high:
            return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return None


# ---------- Google Maps protobuf caches ----------
# Google Maps keeps places in protobuf, not in lat/lon columns, so merge_locations cannot see them:
#  - files/*.cs (search history, passive-assist location cache): an 8-byte header, then protobuf;
#  - gmm_storage.db / gmm_storage_table: place-page cache, protobuf split across Java serialization blocks.
# In every Maps message seen, a point is two doubles: field 3 = latitude, field 2 or 4 = longitude.
# A place is identified by a feature id "0x<hex>:0x<hex>" and carries its name / address as strings.
MAPS_PACKAGE = "com.google.android.apps.maps"
MAPS_CS_HEADER = 8
FEATURE_ID = re.compile(rb"0x[0-9a-f]{1,16}:0x[0-9a-f]{1,16}")
# field 3 double next to field 2 / field 4 double, in either order (tag bytes 0x19, 0x11, 0x21)
RAW_LATLNG = re.compile(rb"(?s)\x19(.{8})[\x11\x21](.{8})|[\x11\x21](.{8})\x19(.{8})")
LATLNG_WINDOW = 48       # bytes around a feature id searched for its coordinates


def pb_varint(data, i):
    result = shift = 0
    while True:
        byte = data[i]
        i += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return result, i
        if shift > 63:
            raise ValueError("varint too long")


def pb_message(data, base=0, depth=0):
    """Schema-less protobuf parse: [(field, kind, value, offset)], kind in v/d/f/s/m/b, nested messages
    parsed as 'm'. Raises ValueError if the bytes are not a well-formed message."""
    fields, i = [], 0
    while i < len(data):
        offset = base + i
        key, i = pb_varint(data, i)
        number, wire = key >> 3, key & 7
        if number == 0:
            raise ValueError("field 0")
        if wire == 0:
            value, i = pb_varint(data, i)
            fields.append((number, "v", value, offset))
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            if i + size > len(data):
                raise ValueError("truncated")
            raw = data[i:i + size]
            fields.append((number, "d" if wire == 1 else "f", struct.unpack("<d", raw)[0] if wire == 1 else raw, offset))
            i += size
        elif wire == 2:
            size, i = pb_varint(data, i)
            if i + size > len(data):
                raise ValueError("truncated")
            chunk, start = data[i:i + size], base + i
            i += size
            fields.append(pb_length_delimited(number, chunk, start, depth, offset))
        else:
            raise ValueError("unsupported wire type")
    return fields


def pb_length_delimited(number, chunk, start, depth, offset):
    """A length-delimited field is a nested message, a text string or raw bytes - try in that order."""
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


def valid_point(lat, lon):
    return (-90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)
            and not (lat.is_integer() and lon.is_integer()))


def pb_latlng(fields):
    """(lat, lon) if the message is a point: double field 3 plus double field 2 or 4."""
    doubles = {n: v for n, k, v, _ in fields if k == "d"}
    lat, lon = doubles.get(3), doubles.get(4, doubles.get(2))
    return (lat, lon) if lat is not None and lon is not None and valid_point(lat, lon) else None


def place_text(strings):
    """Name / address strings of a place joined, without the ones already contained in another."""
    texts = [s for s in dict.fromkeys(strings) if not FEATURE_ID.fullmatch(s.encode())
             and 2 < len(s) <= 150 and re.search(r"[^\W\d_]", s) and not TOKEN.fullmatch(s)
             and "://" not in s and "/" not in s.split(" ")[0]]
    texts = [t for t in texts if not any(t != other and t in other for other in texts)]
    return "; ".join(texts) or None


def maps_cache_points(data):
    """Points from a Maps .cs cache: [(lat, lon, place, raw_time, offset)].
    Time comes from the nearest enclosing message holding an epoch-like number; name and address
    from the strings beside the point. Viewports (a message holding two corner points) are skipped."""
    try:
        root = pb_message(data[MAPS_CS_HEADER:], MAPS_CS_HEADER)
    except (ValueError, IndexError):
        return []
    points = []

    def walk(fields, ancestors):
        children = [(v, o) for _, k, v, o in fields if k == "m"]
        corners = [c for c, _ in children if pb_latlng(c)]
        for child, offset in children:
            point = pb_latlng(child)
            if point and len(corners) < 2:
                strings = [v for _, k, v, _ in fields if k == "s"]
                raw_time = next((v for level in [fields] + ancestors[::-1]
                                 for _, k, v, _ in level if k == "v" and to_utc(v)), None)
                points.append((*point, place_text(strings), raw_time, offset))
            elif not point:
                walk(child, ancestors + [fields])

    walk(root, [])
    return points


def texts_after(data, position, limit=3):
    """Text fields directly following `position`, up to the first field that is not text
    (a place page stores name, street, postcode, district right after the feature id)."""
    found, i = [], position
    while len(found) < limit:
        try:
            key, i = pb_varint(data, i)
            if key & 7 != 2:
                break
            size, i = pb_varint(data, i)
        except IndexError:
            break
        text = pb_text(data[i:i + size])
        if text is None:
            break
        found.append(text)
        i += size
    return found


def text_before(data, position, gap=4, span=120):
    """The text field ending at most `gap` bytes before `position` (a transit stop stores its
    name, then its point, then its feature id)."""
    for end in range(position, max(0, position - gap) - 1, -1):
        for start in range(end - 2, max(0, end - span) - 1, -1):
            if data[start] & 7 == 2 and data[start] >> 3 and data[start + 1] == end - start - 2:
                text = pb_text(data[start + 2:end])
                if text:
                    return text
    return None


def maps_storage_points(data):
    """Places from a gmm_storage blob: [(feature_id, lat, lon, place, offset)]. Each feature id stored
    as a protobuf string (its length byte right before it) is paired with the point closest to it."""
    places = []
    for match in FEATURE_ID.finditer(data):
        start, end = match.span()
        if start == 0 or data[start - 1] != end - start:
            continue      # inside a URL or other text, not a protobuf field
        best = None
        for m in RAW_LATLNG.finditer(data, max(0, start - LATLNG_WINDOW), min(len(data), end + LATLNG_WINDOW)):
            lat_raw, lon_raw = (m.group(1), m.group(2)) if m.group(1) is not None else (m.group(4), m.group(3))
            lat, lon = struct.unpack("<d", lat_raw)[0], struct.unpack("<d", lon_raw)[0]
            distance = start - m.end() if m.end() <= start else m.start() - end
            if valid_point(lat, lon) and distance >= 0 and (best is None or distance < best[0]):
                best = (distance, lat, lon, m.start())
        if not best:
            continue
        strings = texts_after(data, end)
        if not place_text(strings):
            strings = [s for s in [text_before(data, best[3] - 2)] if s]   # -2: tag + length of the point
        places.append((match.group().decode(), best[1], best[2], place_text(strings), start))
    return places


# ---------- Google Maps route requests (gmm_storage, Java-serialized) ----------
# A directions request is stored as a Java-serialized object (stream magic AC ED 00 05). It starts with
# two big-endian longs = request time in ms, then the travel mode enum (TRANSIT, WALK, DRIVE...), then
# the waypoints. Each waypoint is a big-endian double pair (lat, lon) followed by a Java string with its
# name. A waypoint preceded by ENTITY_TYPE_MY_LOCATION is the phone's own position when the route was
# asked for ("Your location") - real device position, not just a place looked at.
JAVA_STREAM = b"\xac\xed\x00\x05"
MY_LOCATION = b"ENTITY_TYPE_MY_LOCATION"
ROUTE_HEADER_BYTES = 4096      # waypoints live in the object header, the protobuf route follows
JAVA_STRING = re.compile(rb"t\x00(.)", re.S)


TRAVEL_MODES = {"DRIVE", "TRANSIT", "WALK", "BICYCLE", "TWO_WHEELER", "TAXI", "FLY", "MIXED"}
# request times outside 2017-2036 are other longs that happen to sit in that place (other classes)
ROUTE_TIME_MS = (1.48e12, 2.1e12)


def java_strings(data, start, end):
    """Readable Java TC_STRINGs (t, u16 length, utf-8) starting within [start, end) - names, addresses;
    class names, enum constants (ENTITY_TYPE_...) and opaque tokens are left out."""
    found = []
    for m in JAVA_STRING.finditer(data, max(0, start), min(len(data), end)):
        size = m.group(1)[0]
        text = pb_text(data[m.end():m.end() + size])
        if (text and size >= 3 and re.search(r"[^\W\d_]", text) and not text.startswith(("L", "[", "java"))
                and not re.fullmatch(r"[A-Z0-9_]+", text) and not TOKEN.fullmatch(text)):
            found.append(text)
    return found


def maps_route_points(data):
    """Route request from a gmm_storage blob: [(role, lat, lon, place, raw_time, mode, offset)], role is
    'device position' (ENTITY_TYPE_MY_LOCATION), 'origin', 'waypoint' or 'destination'. raw_time is the
    request time in ms when the object stores one (directions results do; saved navigation state does
    not -> None). [] if the blob is not a route request."""
    if not data.startswith(JAVA_STREAM) or b"ENTITY_TYPE_" not in data[:ROUTE_HEADER_BYTES]:
        return []
    head = data[:ROUTE_HEADER_BYTES]
    raw_time = None
    xp = head.find(b"xp")
    if xp > 0 and len(head) >= xp + 18:
        for value in struct.unpack(">qq", head[xp + 2:xp + 18]):
            if ROUTE_TIME_MS[0] <= value <= ROUTE_TIME_MS[1]:
                raw_time = value
                break
    mode = re.search(rb"xpt\x00.([A-Z_]{3,20})", head, re.S)
    mode = mode.group(1).decode() if mode and mode.group(1).decode() in TRAVEL_MODES else None
    waypoints, i = [], 0
    while i <= len(head) - 16:
        lat, lon = struct.unpack_from(">dd", head, i)
        names = (java_strings(head, i + 16, i + 56)
                 if valid_point(lat, lon) and abs(lat) > 0.01 and abs(lon) > 0.01 else [])
        if names:
            name = names[0]
            labels = java_strings(head, i - 160, i)
            label = labels[-1] if labels else None
            is_me = MY_LOCATION in head[max(0, i - 80):i]
            # full "name, address" label stands before the point, the short name right after it
            place = (name if is_me or not label else label if name in label else f"{label}; {name}")
            waypoints.append([lat, lon, place, is_me, i])
            i += 16
        else:
            i += 1
    if not waypoints:
        return []
    rows = []
    for n, (lat, lon, place, is_me, offset) in enumerate(waypoints):
        role = ("device position" if is_me else "origin" if n == 0 and len(waypoints) > 1
                else "destination" if n == len(waypoints) - 1 else "waypoint")
        rows.append((role, lat, lon, place, raw_time, mode, offset))
    return rows


# ---------- Samsung IMS (VoLTE) logs: when the phone was on the network ----------
# data/log/imscr/imscr.log*: "MM-DD HH:MM:SS 0xCODE:text", device local time, no year.
# It shows network registration (operator, radio type), calls, SMS over IMS and SIM events - i.e. when
# the phone was switched on and reachable. No cell id is logged there.
IMS_LINE = re.compile(r"^(\d{2})-(\d{2}) (\d{2}:\d{2}:\d{2}) 0x([0-9A-F]{8}):(.*)$")
IMS_KEEP = (("REG OK", "network registered"), ("DEREG", "network deregistered"),
            ("REG FAIL", "registration failed"), ("PDN FAIL", "data connection (PDN) lost"),
            ("IncomingCall", "incoming call"), ("Reason:", "call ended"),
            ("ABSENT", "SIM absent"), ("NOTI SIM", "SIM event"), ("INIT SW", "IMS stack start"))
RAT = {"13": "LTE", "20": "5G NR", "3": "3G", "1": "2G", "18": "Wi-Fi calling"}


def ims_log_events(text, last_year, last_month):
    """[(local 'YYYY-MM-DD HH:MM:SS', event, details, line_no)] from an imscr log. The year is not in
    the log: lines after `last_month` belong to the previous year. Repeated identical 'network
    registered' refreshes are collapsed to the first and the last of each run."""
    events, run = [], None   # run = (time, kind, details, line, repeats) of the current REG OK series

    def close_run():
        if run and run[4] > 0:
            events.append((run[0], "network registered (last refresh)", run[2], run[3]))

    for number, line in enumerate(text.splitlines(), 1):
        m = IMS_LINE.match(line.strip())
        if not m:
            continue
        month, day, clock, code, body = m.groups()
        year = last_year - 1 if int(month) > last_month else last_year
        when = f"{year}-{month}-{day} {clock}"
        if code.startswith("5"):        # 0x5xxxxxxx: SMS over IMS; 0x50000001 = phone sends (MO)
            kind = "SMS sent (IMS)" if code == "50000001" else "SMS received (IMS)" if code in (
                "50000002", "50000003") else None
            if kind is None:
                continue                # delivery reports / acks of the SMS above
        else:
            kind = next((label for key, label in IMS_KEEP if key in body), None)
        if not kind:
            continue
        details = body.strip()
        if kind == "network registered":
            parts = details.split(":")
            operator = parts[2] if len(parts) > 2 else ""
            rat = RAT.get(parts[1], "rat " + parts[1]) if len(parts) > 1 else ""
            details = f"{operator} {rat}".strip()
            if run and run[2] == details:
                run = (when, kind, details, number, run[4] + 1)
                continue
            close_run()
            run = (when, kind, details, number, 0)
        else:
            close_run()
            run = None
            if events and events[-1][0] == when and events[-1][1] == kind:
                continue    # one SMS / SIM event is logged as several lines in the same second
        events.append((when, kind, details, number))
    close_run()
    return events


SERVICE_START = re.compile(r"^(\d{2})/(\d{2})/(\d{4}) (\d{2}:\d{2}:\d{2})\.\d+\s+> Created")


def service_start_times(text):
    """datetimes (local, naive) of each '> Created' line in a Samsung imsservice module log - the
    module is created once per boot, so these mark phone start-ups."""
    out = []
    for line in text.splitlines():
        m = SERVICE_START.match(line.strip())
        if m:
            month, day, year, clock = m.groups()
            out.append(datetime.strptime(f"{year}-{month}-{day} {clock}", "%Y-%m-%d %H:%M:%S"))
    return out


def cluster_times(times, gap_s=120):
    """First time of each group of times lying within gap_s of each other (several modules log the
    same boot a second or two apart)."""
    starts = []
    for t in sorted(set(times)):
        if not starts or (t - starts[-1][1]).total_seconds() > gap_s:
            starts.append([t, t])
        else:
            starts[-1][1] = t
    return [s for s, _ in starts]


# ---------- GPS stored in camera videos ----------
ISO6709 = re.compile(rb"\xa9xyz.{4}([+-]\d{1,2}(?:\.\d+)?)([+-]\d{1,3}(?:\.\d+)?)", re.S)
VIDEO_GPS_MAX_BYTES = 512 * 1024 * 1024


def video_gps(path):
    """(lat, lon) from the MP4/3GP '\xa9xyz' atom (ISO 6709, written by Android cameras when location
    tagging is on), or (None, None)."""
    try:
        import mmap
        with open(path, "rb") as f:
            if os.fstat(f.fileno()).st_size > VIDEO_GPS_MAX_BYTES:
                return None, None
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                m = ISO6709.search(data)
    except (OSError, ValueError):
        return None, None
    if not m:
        return None, None
    lat, lon = float(m.group(1)), float(m.group(2))
    return (lat, lon) if valid_point(lat, lon) else (None, None)


def image_gps(path):
    """(lat, lon, taken) from EXIF using Pillow - fallback when exiftool is not installed."""
    try:
        from PIL import Image
        with Image.open(path) as image:
            exif = image.getexif()
            gps = exif.get_ifd(0x8825)
            taken = exif.get_ifd(0x8769).get(36867) or exif.get(306)
    except Exception:       # Pillow raises many types on odd files; GPS is optional here
        return None, None, None
    taken = str(taken).replace(":", "-", 2) if taken else None

    def degrees(value, ref):
        d = float(value[0]) + float(value[1]) / 60 + float(value[2]) / 3600
        return -d if ref in ("S", "W") else d
    try:
        lat, lon = degrees(gps[2], gps.get(1, "N")), degrees(gps[4], gps.get(3, "E"))
    except (KeyError, TypeError, ValueError, ZeroDivisionError, IndexError):
        return None, None, taken
    return (lat, lon, taken) if valid_point(lat, lon) else (None, None, taken)
