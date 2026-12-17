import math
import os
import re

try:
    import reverse_geocoder
except ImportError:
    reverse_geocoder = None

from config import PROJECT_DIR

ZONE_TABLES = ("/usr/share/zoneinfo/zone1970.tab", "/usr/share/zoneinfo/zone.tab")
HOME_RADIUS_KM = 500
EVIDENCE_RADIUS_KM = 50
TIMEZONE_PROPERTY = re.compile(rb"persist\.sys\.timezone[\x00-\x1f]{1,4}([A-Za-z_]+(?:/[A-Za-z_+\-]+)+)")
PROPERTIES_QUERY = "SELECT path FROM files WHERE path LIKE '%/property/persistent_properties'"


def haversine_km(lat1, lon1, lat2, lon2):
    first_latitude, second_latitude = math.radians(lat1), math.radians(lat2)
    haversine_term = (math.sin((second_latitude - first_latitude) / 2) ** 2
                      + math.cos(first_latitude) * math.cos(second_latitude) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(haversine_term))


def locality_names(points):
    if not points:
        return []
    if reverse_geocoder is None:
        return None
    return [", ".join(part for part in (place.get("name"), place.get("admin2"), place.get("cc")) if part)
            for place in reverse_geocoder.search(points, mode=1)]


def iso6709(text):
    match = re.fullmatch(r"([+-]\d{4,6})([+-]\d{5,7})", text)
    if not match:
        return None

    def part(value, degree_digits):
        sign = -1 if value[0] == "-" else 1
        digits = value[1:]
        degrees, minutes = int(digits[:degree_digits]), int(digits[degree_digits:degree_digits + 2])
        seconds = int(digits[degree_digits + 2:]) if len(digits) > degree_digits + 2 else 0
        return sign * (degrees + minutes / 60 + seconds / 3600)
    return part(match.group(1), 2), part(match.group(2), 3)


def zone_reference(zone):
    if not zone:
        return None
    for table in ZONE_TABLES:
        try:
            with open(table, encoding="utf-8") as zone_file:
                for line in zone_file:
                    fields = line.rstrip("\n").split("\t")
                    if not line.startswith("#") and len(fields) >= 3 and fields[2] == zone:
                        point = iso6709(fields[1])
                        if point:
                            return {"zone": zone, "country": fields[0], "lat": point[0], "lon": point[1]}
        except OSError:
            continue
    return None


def timezone_in_file(path):
    try:
        with open(path, "rb") as properties_file:
            match = TIMEZONE_PROPERTY.search(properties_file.read())
    except OSError:
        return None
    return match.group(1).decode() if match else None


def device_zone(database):
    for (path,) in database.execute(PROPERTIES_QUERY):
        if not os.path.isabs(path) and not os.path.exists(path):
            path = os.path.join(PROJECT_DIR, path)
        zone = timezone_in_file(path)
        if zone:
            return zone_reference(zone)
    return None


def plausible_point(latitude, longitude, reference, evidence):
    home = reference is not None and haversine_km(latitude, longitude, reference["lat"], reference["lon"]) <= HOME_RADIUS_KM
    near = any(haversine_km(latitude, longitude, e_lat, e_lon) <= EVIDENCE_RADIUS_KM for e_lat, e_lon in evidence)
    if home or near:
        reasons = []
        if home and reference:
            reasons.append(f"w kraju urządzenia ({reference['country']}, strefa {reference['zone']})")
        if near:
            reasons.append(f"do {EVIDENCE_RADIUS_KM} km od innej pozycji z telefonu")
        return True, "; ".join(reasons)
    zone = reference["zone"] if reference else "nieznana"
    return False, f"daleko od strefy czasowej urządzenia ({zone}) i od innych pozycji – fałszywe trafienie dekodera"
