import re
from dataclasses import dataclass
from urllib.parse import unquote
from file_artifacts import TOKEN
from timeutil import to_utc, webkit_to_utc

PLACEHOLDERS = {"", "null", "none", "unknown", "undefined", "nan", "n/a", "-", "0", "0.0", "default"}
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}")
COORDS = re.compile(r"(-?\d{1,2}\.\d{3,})\s*[,;]\s*(-?\d{1,3}\.\d{3,})")


@dataclass(frozen=True)
class Field:
    name: str
    kind: str
    description: str
    column: str | None = None


@dataclass(frozen=True)
class Domain:
    name: str
    goal: str
    fields: tuple
    required_any: tuple
    hard_groups: tuple
    keywords: tuple
    strong_keywords: tuple
    mention_goal: str = ""
    mention_field: str = ""
    mention_roles: tuple = ()
    mention_value: str = ""
    mention_reject: str = ""
    mention_require: str = ""
    mention_allow: str = ""
    artifacts: bool = False
    sender_fields: tuple = ()
    verify: str = ""
    verify_label: str = ""
    unified_domain: str = ""

    @property
    def table(self):
        return f"agent_{self.name}"

    @property
    def texts(self):
        return bool(self.mention_goal)

    @property
    def output_fields(self):
        return [field for field in self.fields if field.kind != "time"]


def clean_text(value, limit=300):
    if value is None or isinstance(value, (dict, list, bytes)):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if text.lower() in PLACEHOLDERS or not re.search(r"[^\W_]", text) or TOKEN.fullmatch(text):
        return None
    return text[:limit]


HEX_LIKE = re.compile(r"(?=.*\d)[0-9A-Fa-f.\- ]{8,}")
COLUMN_MIN_VALID = 0.35


def clean_label(value):
    text = clean_text(value, limit=1000)
    if not text or len(re.findall(r"[^\W\d_]", text)) < 2 or HEX_LIKE.fullmatch(text):
        return None
    if len(text) > 100 or len(text.split()) > 8:
        return None
    if re.fullmatch(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+", text):
        return None
    if re.search(r"[?!…]|[\U0001F300-\U0001FAFF\u2600-\u27BF]", text):
        return None
    return text


def clean_handle(value):
    text = clean_text(value, limit=1000)
    if not text or len(text) > 100 or " " in text:
        return None
    if text.isupper() and not re.search(r"[\d@]", text):
        return None
    return text if re.search(r"[^\W\d_]|@", text) or len(re.sub(r"\D", "", text)) >= 7 else None


def clean_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def clean_phone(value):
    text = clean_text(value)
    if not text:
        return None
    number = text.split("@")[0].strip()
    if not re.fullmatch(r"[\d\s+()\-./]{7,25}", number):
        return None
    digits = re.sub(r"\D", "", number)
    return text if 7 <= len(digits) <= 15 else None


MESSENGER_DOMAINS = ("s.whatsapp.net", "g.us", "lid", "broadcast", "newsletter", "c.us")


def clean_email(value):
    text = clean_text(value)
    if not text or not EMAIL.fullmatch(text):
        return None
    domain = text.rsplit("@", 1)[1].lower()
    return None if any(domain == messenger_domain or domain.endswith("." + messenger_domain) for messenger_domain in MESSENGER_DOMAINS) else text


def clean_coordinates(latitude, longitude):
    latitude, longitude = clean_number(latitude), clean_number(longitude)
    if latitude is None or longitude is None:
        return None, None
    for divisor in (1, 1e6, 1e7):
        scaled_latitude, scaled_longitude = latitude / divisor, longitude / divisor
        if -90 <= scaled_latitude <= 90 and -180 <= scaled_longitude <= 180:
            if abs(scaled_latitude) < 1e-6 and abs(scaled_longitude) < 1e-6:
                return None, None
            return round(scaled_latitude, 7), round(scaled_longitude, 7)
    return None, None


URL = re.compile(r"(?i)^(https?://|android-app://)[^\s]{3,}$")
PACKAGE = re.compile(r"^[a-zA-Z][\w]*(\.[\w]+){1,8}$")
MAC = re.compile(r"(?i)^([0-9a-f]{2}[:-]){5}[0-9a-f]{2}$")
MESSAGE_NOISE = re.compile(r"^\s*[\[{<]|^[\w.-]+=|^(content|file)://", re.I)


def clean_short(value):
    text = clean_text(value, limit=120)
    return text if text and len(re.findall(r"[^\W\d_]", text)) >= 2 else None


def clean_code(value):
    return clean_text(value, limit=40)


def clean_long(value):
    return clean_text(value, limit=1000)


def clean_body(value):
    text = clean_text(value, limit=2000)
    if not text or len(re.findall(r"[^\W\d_]", text)) < 2 or MESSAGE_NOISE.search(text):
        return None
    return text


def clean_url(value):
    text = clean_text(value, limit=1000)
    return text if text and URL.fullmatch(text) else None


def clean_package(value):
    text = clean_text(value, limit=200)
    return text if text and PACKAGE.fullmatch(text) and not re.fullmatch(r"[\d.]+", text) else None


def clean_mac(value):
    text = clean_text(value, limit=40)
    if not text or not MAC.fullmatch(text) or text.replace("-", ":").upper() in ("00:00:00:00:00:00", "02:00:00:00:00:00"):
        return None
    return text.replace("-", ":").upper()


def clean_duration(value):
    number = clean_number(value)
    return number if number is not None and 0 <= number < 10 ** 7 else None


def clean_path(value):
    text = clean_text(value, limit=400)
    return text if text and (re.search(r"/|\.[A-Za-z0-9]{2,5}$", text)) and not URL.fullmatch(text) else None


PLAUSIBLE_YEARS = ("2000", "2036")
WEBKIT_RANGE = (1.1e16, 1.5e16)


def clean_time(value):
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d+(\.\d+)?\s*", value):
        value = float(value)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if abs(value) < 1e8:
            return None
        result = webkit_to_utc(int(value)) if WEBKIT_RANGE[0] <= value <= WEBKIT_RANGE[1] else to_utc(value)
    else:
        result = to_utc(value)
    return result if result and PLAUSIBLE_YEARS[0] <= result[:4] < PLAUSIBLE_YEARS[1] else None


TIME_COLUMN = re.compile(r"(?i)date|time|timestamp|(^|_)(ts|at)$|created|modified|received|sent")


def fallback_time(record, skip=None):
    for column in sorted((column for column in record if column != skip and TIME_COLUMN.search(column)),
                         key=lambda column: (not re.search(r"(?i)^date$|^time$|timestamp", column), column)):
        value = clean_time(record.get(column))
        if value:
            return value
    return None


CLEANERS = {"time": clean_time, "timestamp": clean_time, "number": clean_number, "text": clean_text, "long": clean_long, "label": clean_label,
            "handle": clean_handle, "phone": clean_phone, "email": clean_email, "short": clean_short, "code": clean_code,
            "body": clean_body, "url": clean_url, "package": clean_package, "mac": clean_mac,
            "duration": clean_duration, "path": clean_path}


def meaningful(value):
    if value is None or isinstance(value, (dict, list, bytes)):
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() not in PLACEHOLDERS


def normalized(text):
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


EMBEDDED_COORDS = re.compile(
    r'(?i)"?\b(?:lat|latitude)"?\s*[:=]\s*"?(-?\d{1,2}\.\d{3,})"?\s*[,;&]?\s*"?\b(?:lng|lon|long|longitude)"?\s*[:=]\s*"?(-?\d{1,3}\.\d{3,})')


def decoded(value):
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    for _ in range(2):
        if "%" not in text:
            break
        unquoted = unquote(text)
        if unquoted == text:
            break
        text = unquoted
    return text


def embedded_coordinates(value):
    if value is None or isinstance(value, (int, float)):
        return None, None
    text = decoded(value)
    match = EMBEDDED_COORDS.search(text) or COORDS.search(text)
    return clean_coordinates(*match.groups()) if match else (None, None)
