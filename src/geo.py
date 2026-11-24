"""Wspólne funkcje geograficzne: odległość, strefa czasowa telefonu i ocena, czy punkt z dekodera
przeszukującego plik "na ślepo" (np. chip GPS MediaTek) jest prawdziwą pozycją, czy przypadkową
parą liczb wyglądającą jak współrzędne."""
import math
import re

ZONE_TABLES = ("/usr/share/zoneinfo/zone1970.tab", "/usr/share/zoneinfo/zone.tab")
HOME_RADIUS_KM = 500       # promień wokół punktu odniesienia strefy czasowej urządzenia (cały kraj)
EVIDENCE_RADIUS_KM = 50    # promień wokół innych pozycji z telefonu
TIMEZONE_PROPERTY = re.compile(rb"persist\.sys\.timezone[\x00-\x1f]{1,4}([A-Za-z_]+(?:/[A-Za-z_+\-]+)+)")


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(a))


def iso6709(text):
    """'+5215+02100' -> (52.25, 21.0); obsługuje też zapis z sekundami (+DDMMSS+DDDMMSS)."""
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
    """Kraj i współrzędne punktu odniesienia strefy z systemowej tabeli stref
    (np. Europe/Warsaw -> PL, Warszawa). None, gdy strefy nie ma w tabeli."""
    if not zone:
        return None
    for table in ZONE_TABLES:
        try:
            with open(table, encoding="utf-8") as f:
                for line in f:
                    fields = line.rstrip("\n").split("\t")
                    if not line.startswith("#") and len(fields) >= 3 and fields[2] == zone:
                        point = iso6709(fields[1])
                        if point:
                            return {"zone": zone, "country": fields[0], "lat": point[0], "lon": point[1]}
        except OSError:
            continue
    return None


def device_zone(db):
    """Strefa czasowa telefonu (persist.sys.timezone z persistent_properties, ścieżka z tabeli files)
    wraz z punktem odniesienia z tabeli stref."""
    for (path,) in db.execute("SELECT path FROM files WHERE path LIKE '%/property/persistent_properties'"):
        try:
            with open(path, "rb") as f:
                match = TIMEZONE_PROPERTY.search(f.read())
        except OSError:
            continue
        if match:
            return zone_reference(match.group(1).decode())
    return None


def plausible_point(lat, lon, reference, evidence):
    """Czy trafienie dekodera "na ślepo" jest wiarygodne: leży w kraju urządzenia (do HOME_RADIUS_KM od
    punktu strefy czasowej) albo blisko innej pozycji z telefonu. Zwraca (bool, uzasadnienie)."""
    home = reference is not None and haversine_km(lat, lon, reference["lat"], reference["lon"]) <= HOME_RADIUS_KM
    near = any(haversine_km(lat, lon, e_lat, e_lon) <= EVIDENCE_RADIUS_KM for e_lat, e_lon in evidence)
    if home or near:
        reasons = []
        if home:
            reasons.append(f"w kraju urządzenia ({reference['country']}, strefa {reference['zone']})")
        if near:
            reasons.append(f"do {EVIDENCE_RADIUS_KM} km od innej pozycji z telefonu")
        return True, "; ".join(reasons)
    zone = reference["zone"] if reference else "nieznana"
    return False, f"daleko od strefy czasowej urządzenia ({zone}) i od innych pozycji – fałszywe trafienie dekodera"
