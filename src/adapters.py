import os
import re
from dataclasses import dataclass

WHISPER_MODEL = "small"
YOLO_WAGI = "yolo26n.pt"
YOLO_PROG = 0.4
CAPTION_MODEL = "Salesforce/blip-image-captioning-base"
NLLB_MODEL = "facebook/nllb-200-distilled-600M"
BIELIK_MODEL = "SpeakLeash/bielik-11b-v3.0-instruct:Q4_K_M"
PROMPT = "prompts/court_expert.md"
NUM_CTX = 8192
# Ollama (tłumaczenie i agenci): domyślnie cały model na GPU. Kontekst 4096, bo przy 8192 Bielik 11B
# nie mieści się w 8 GB VRAM i ~20% warstw liczy CPU. Zmierzone na RTX 4060 8 GB: 100% GPU, ok. 1,5x
# szybciej niż automatyczny podział. Gdy model się nie zmieści, klient sam przechodzi na automatyczny
# podział GPU/CPU; prompt dłuższy niż okno dostaje większe okno (ollama_env.py), zamiast zostać obcięty.
OLLAMA_NUM_CTX = 4096
OLLAMA_NUM_GPU = 99        # liczba warstw na GPU (99 = wszystkie); None = Ollama decyduje sama
# Równoległe zapytania agentów. Domyślnie 1: przy OLLAMA_NUM_PARALLEL=N Ollama dzieli okno kontekstu
# na N części, a pełne okno dla N slotów nie mieści się w 8 GB VRAM (zysk z pomiaru "2 sloty" był
# częściowo złudny – długie prompty były obcinane). Patrz src/ollama_env.py.
OLLAMA_WORKERS = 1
JEZYK_ZRODLOWY = "eng_Latn"
JEZYK_DOCELOWY = "pol_Latn"
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTRACTION_DIR = os.path.join(PROJECT_DIR, "data", "EXTRACTION_FFS(A22)", "Dump")
RESULTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "results")
APP_DIRS = ["data/data/", "data/user/0/", "data/user_de/0/", "Android/data/", "Android/media/"]
CATEGORIES = {
    "databases": ["application/vnd.sqlite3"],
    "images": ["image/"],
    "audio": ["audio/"],
    "videos": ["video/"],
    "documents": ["application/pdf", "application/msword", "application/vnd.openxmlformats-officedocument",
                  "application/vnd.oasis.opendocument"],
    "text": ["text/", "application/json", "application/xml"],
}
TECHNICAL_TABLES = {"android_metadata", "room_master_table"}
TECHNICAL_FILES = {"androidx.work.workdb"}
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
ANDROID_COLLATIONS = ("LOCALIZED", "UNICODE", "PHONEBOOK")
TIME_WORDS = ("time", "date", "timestamp", "created", "modified", "updated", "_at", "expir", "last_")
FTS_SUFFIXES = ("_content", "_segments", "_segdir", "_docsize", "_stat", "_data", "_idx", "_config")
LATITUDE = ("latitude", "lat", "latitude_e6", "lat_e6", "latitude_e7", "lat_e7")
LONGITUDE = ("longitude", "lon", "lng", "longitude_e6", "lng_e6", "lon_e6", "longitude_e7", "lng_e7", "lon_e7")
MESSAGE_TABLES = {"message", "messages", "msg", "chat_messages", "message_table", "sms"}
CONVERSATION_TABLES = {"chat", "chats", "conversation", "conversations", "threads", "thread", "dialogs", "participants"}
MEDIA_JUNK = ("/faceeff/", "/thumbnails/", "/.thumbnails/", "/downloadable/", "/wallpaper",
              "/cache/", "/code_cache/", "/stickers", "/emoji", "/app_webview/",
              "/splashscreen", "/avatar")
VOICE_EXTENSIONS = (".opus", ".m4a", ".aac", ".amr", ".ogg", ".mp3", ".wav", ".3gp")
USER_STORAGE = ("/media/0/", "/emulated/0/", "/sdcard/")
NOT_USER = ("/Android/data/", "/Android/obb/", "/Music/Samsung/", "/hidden/")
LOCATION_RELIABILITY = (
    # pierwsze, bo zródło odrzuconego trafienia nadal zawiera "GPS HAL" (geo.plausible_point)
    ("szum dekodera", ("fałszywe trafienie dekodera",)),
    ("fizyczna", ("Photo EXIF", "Video GPS", "media GPS", "GPS HAL", "device position")),
    ("aktywność użytkownika", ("search history",)),
    ("cache / sugestia", ("passive assist", "place cache", "route", "Maps – cache", "cache ")),
)
CAPTION_MAX_TOKENS = 40
CONFIDENCE_MIN = 0.60
NO_SPEECH_MAX = 0.60
IMAGE_ANALYSIS = """CREATE TABLE IF NOT EXISTS image_analysis (artifact, path, app, name, taken_utc, file_time_utc,
    img_w INTEGER, img_h INTEGER, description, description_lang, objects INTEGER, labels, model, error,
    translated_text, translation_model)"""
DETECTIONS = """CREATE TABLE IF NOT EXISTS detections (
    artifact, path, app, name, taken_utc,
    label, label_pl, confidence REAL,
    bx REAL, by REAL, bw REAL, bh REAL, model)"""
OBRAZY_OPIS = """CREATE VIEW obrazy_opis AS
    SELECT artifact, COALESCE(taken_utc, file_time_utc) AS czas, app, name,
           COALESCE(translated_text, description) AS description,
           description_lang, objects, labels
    FROM image_analysis
    WHERE error IS NULL
    ORDER BY czas"""
LABELS_PL = {
    "person": "osoba", "bicycle": "rower", "car": "samochod", "motorcycle": "motocykl",
    "airplane": "samolot", "bus": "autobus", "train": "pociag", "truck": "ciezarowka",
    "boat": "lodz", "traffic light": "sygnalizacja swietlna", "fire hydrant": "hydrant",
    "stop sign": "znak stop", "parking meter": "parkometr", "bench": "lawka", "bird": "ptak",
    "cat": "kot", "dog": "pies", "horse": "kon", "sheep": "owca", "cow": "krowa",
    "elephant": "slon", "bear": "niedzwiedz", "zebra": "zebra", "giraffe": "zyrafa",
    "backpack": "plecak", "umbrella": "parasol", "handbag": "torebka", "tie": "krawat",
    "suitcase": "walizka", "frisbee": "frisbee", "skis": "narty", "snowboard": "snowboard",
    "sports ball": "pilka", "kite": "latawiec", "baseball bat": "kij baseballowy",
    "baseball glove": "rekawica baseballowa", "skateboard": "deskorolka", "surfboard": "deska surfingowa",
    "tennis racket": "rakieta tenisowa", "bottle": "butelka", "wine glass": "kieliszek",
    "cup": "kubek", "fork": "widelec", "knife": "noz", "spoon": "lyzka", "bowl": "miska",
    "banana": "banan", "apple": "jablko", "sandwich": "kanapka", "orange": "pomarancza",
    "broccoli": "brokul", "carrot": "marchewka", "hot dog": "hot dog", "pizza": "pizza",
    "donut": "paczek", "cake": "ciasto", "chair": "krzeslo", "couch": "kanapa",
    "potted plant": "roslina doniczkowa", "bed": "lozko", "dining table": "stol", "toilet": "toaleta",
    "tv": "telewizor", "laptop": "laptop", "mouse": "myszka", "remote": "pilot",
    "keyboard": "klawiatura", "cell phone": "telefon komorkowy", "microwave": "mikrofalowka",
    "oven": "piekarnik", "toaster": "toster", "sink": "zlew", "refrigerator": "lodowka",
    "book": "ksiazka", "clock": "zegar", "vase": "wazon", "scissors": "nozyczki",
    "teddy bear": "mis pluszowy", "hair drier": "suszarka", "toothbrush": "szczoteczka do zebow",
}
TOKEN = re.compile(r"[A-Za-z0-9+/=_\-]{24,}")
MAPS_PACKAGE = "com.google.android.apps.maps"
MAPS_CACHE_MAX_BYTES = 64 * 1024 * 1024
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
RAT = {"13": "LTE", "20": "5G NR", "3": "3G", "1": "2G", "18": "Wi-Fi calling"}
SERVICE_START = re.compile(r"^(\d{2})/(\d{2})/(\d{4}) (\d{2}:\d{2}:\d{2})\.\d+\s+> Created")
ISO6709 = re.compile(rb"\xa9xyz.{4}([+-]\d{1,2}(?:\.\d+)?)([+-]\d{1,3}(?:\.\d+)?)", re.S)
VIDEO_GPS_MAX_BYTES = 512 * 1024 * 1024
TRANSCRIPTIONS = """CREATE TABLE IF NOT EXISTS transcriptions (
    artifact, path, app, name, language, language_prob REAL, text,
    avg_confidence REAL, low_conf_segments INTEGER, segments INTEGER,
    duration_s INTEGER, model, file_time_utc, error, translated_text, translation_model)"""

MESSENGERS = {
    "com.android.providers.telephony": "SMS/MMS (system)", "com.google.android.apps.messaging": "Google Messages",
    "com.samsung.android.messaging": "Samsung Messages", "com.whatsapp": "WhatsApp",
    "com.whatsapp.w4b": "WhatsApp Business", "org.telegram.messenger": "Telegram",
    "org.thoughtcrime.securesms": "Signal", "com.facebook.orca": "Messenger", "com.instagram.android": "Instagram",
    "com.viber.voip": "Viber", "com.snapchat.android": "Snapchat", "com.discord": "Discord",
    "com.microsoft.teams": "Microsoft Teams", "com.skype.raider": "Skype", "jp.naver.line.android": "LINE",
    "com.tencent.mm": "WeChat", "ch.threema.app": "Threema", "com.google.android.apps.dynamite": "Google Chat",
}
BROWSERS = {
    "com.android.chrome": "Chrome", "com.sec.android.app.sbrowser": "Samsung Internet", "com.brave.browser": "Brave",
    "com.microsoft.emmx": "Edge", "com.opera.browser": "Opera", "org.mozilla.firefox": "Firefox",
}
APP_NAMES = {**MESSENGERS, **BROWSERS}
TABLES = {
    "messages": "time_utc, source, direction, contact, contact_name, body, type, attachment, attachment_in_extraction, "
                "notes, delivered_utc, read_utc, played_utc, artifact",
    "calls": "time_utc, source, direction, number, contact_name, duration_s INTEGER, artifact",
    "contacts": "name, value, type, source, artifact",
    "accounts": "name, type, source, artifact",
    "browser_history": "time_utc, browser, url, title, artifact",
    "searches": "time_utc, browser, term, url, artifact",
    "typed_urls": "browser, typed_text, url, hits INTEGER, artifact",
    "downloads": "time_utc, browser, path, page_url, bytes INTEGER, artifact",
    "saved_logins": "created_utc, browser, url, username, artifact",
    "autofill": "first_used_utc, last_used_utc, browser, field, value, times_used INTEGER, artifact",
    "cookies": "browser, host, name, created_utc, last_access_utc, artifact",
    "calendar_events": "start_utc, end_utc, title, location, description, calendar, account, artifact",
    "routines": "time_utc, name, state, artifact",
    "locations": "time_utc, latitude REAL, longitude REAL, app, time_column, raw_time, artifact, place, source, "
                 "reliability, locality",
    "device_state": "time_utc, event, details, source, artifact",
    "bluetooth_devices": "mac_address, name, paired_utc, device_class, device_type, all_fields, source_file",
    "installed_apps": "package, uid INTEGER, name, source_file",
    "app_usage": "time_utc, end_utc, package, app_name, event, details, source, artifact",
    "permission_access": "time_utc, package, app_name, permission, background, source, artifact",
    "media": "added_utc, modified_utc, taken_utc, device_path, name, mime_type, size INTEGER, latitude REAL, "
             "longitude REAL, owner, trashed, path_in_extraction, source, artifact",
    "photos": "file_time_utc, taken_utc, app, name, path, size INTEGER, "
              "latitude REAL, longitude REAL, has_gps INTEGER, exported_path, artifact",
    "voices": "file_time_utc, app, name, path, size INTEGER, duration_s INTEGER, exported_path, artifact",
    "transcriptions": "artifact, path, app, name, language, language_prob REAL, text, "
                      "avg_confidence REAL, low_conf_segments INTEGER, segments INTEGER, "
                      "duration_s INTEGER, model, file_time_utc, error, translated_text, translation_model",
    "messengers": "package, name, detected_by, installed, files INTEGER, records INTEGER",
    "events": "time_utc, app, source, time_column, summary, data, artifact",
    "settings": "app, source, key, value, artifact",
    "app_data": "app, source, kind, used_in, summary, data, artifact",
    "table_catalog": "copy_table, app, db_file, original_table, records INTEGER, columns, kind, "
                     "time_column, oldest_utc, newest_utc, used_in",
}


@dataclass(frozen=True)
class OptionalTable:
    table: str
    columns: str


@dataclass(frozen=True)
class Adapter:
    description: str
    target: str | None
    files: list
    tables: dict
    sql: str


MESSAGE = "messages (time_utc, source, direction, contact, body, type, attachment, artifact)"
USAGE = "app_usage (time_utc, end_utc, package, event, details, source, artifact)"
EVENT_CODE = """CASE {col} WHEN 1 THEN 'foreground' WHEN 2 THEN 'background' WHEN 23 THEN 'stopped'
    WHEN 24 THEN 'destroyed' WHEN 7 THEN 'user interaction' WHEN 8 THEN 'shortcut'
    WHEN 10 THEN 'notification seen' WHEN 11 THEN 'standby bucket changed' WHEN 12 THEN 'notification'
    WHEN 15 THEN 'screen on' WHEN 16 THEN 'screen off' WHEN 17 THEN 'keyguard shown'
    WHEN 18 THEN 'unlocked' WHEN 19 THEN 'foreground service start'
    WHEN 20 THEN 'foreground service stop' WHEN 26 THEN 'device shutdown'
    WHEN 27 THEN 'device startup' ELSE 'code ' || {col} END"""
ADAPTERS = [
    Adapter("SMS", MESSAGE, ["mmssms.db"], {"sms": "sms"}, """
        SELECT utc(date), 'SMS', CASE type WHEN 1 THEN 'received' WHEN 2 THEN 'sent' ELSE 'other' END,
               address, body, 'text', NULL, '{sms}:' || {sms_id} FROM {sms}"""),
    Adapter("MMS", MESSAGE, ["mmssms.db"],
            {"pdu": "pdu", "part": "part", "addr": OptionalTable("addr", "msg_id, address, type")}, """
        SELECT utc(p.date), 'MMS', CASE p.msg_box WHEN 1 THEN 'received' WHEN 2 THEN 'sent' ELSE 'other' END,
               (SELECT address FROM {addr} WHERE msg_id = p._id
                AND type = CASE p.msg_box WHEN 1 THEN 137 ELSE 151 END LIMIT 1),
               pt.text, CASE pt.ct WHEN 'text/plain' THEN 'text' ELSE pt.ct END, pt._data, '{part}:' || pt.{part_id}
        FROM {pdu} p JOIN {part} pt ON pt.mid = p._id WHERE pt.ct != 'application/smil'"""),
    Adapter("WhatsApp", MESSAGE, ["msgstore.db"],
            {"m": "message", "c": OptionalTable("chat", "_id, jid_row_id"),
             "j": OptionalTable("jid", "_id, raw_string")}, """
        SELECT utc(m.timestamp), '{app}', CASE m.from_me WHEN 1 THEN 'sent' ELSE 'received' END,
               j.raw_string, m.text_data, 'text', NULL, '{m}:' || m.{m_id}
        FROM {m} m LEFT JOIN {c} c ON c._id = m.chat_row_id LEFT JOIN {j} j ON j._id = c.jid_row_id"""),
    Adapter("WhatsApp – attachments", None, ["msgstore.db"], {"m": "message", "mm": "message_media"}, """
        UPDATE messages SET type = COALESCE(mm.mime_type, 'unknown'), attachment = mm.file_path
        FROM {mm} mm WHERE messages.artifact = '{m}:' || mm.message_row_id"""),
    Adapter("WhatsApp – revoked", None, ["msgstore.db"], {"m": "message", "r": "message_revoked"}, """
        UPDATE messages SET notes = 'revoked by sender' FROM {r} r
        WHERE messages.artifact = '{m}:' || r.message_row_id"""),
    Adapter("WhatsApp – edited", None, ["msgstore.db"], {"m": "message", "e": "message_edit_info"}, """
        UPDATE messages SET notes = 'edited' FROM {e} e WHERE messages.artifact = '{m}:' || e.message_row_id"""),
    Adapter("Calls", "calls (time_utc, source, direction, number, duration_s, artifact)",
            ["calllog.db", "contacts2.db"], {"c": "calls"}, """
        SELECT utc(date), 'Phone', CASE type WHEN 1 THEN 'incoming' WHEN 2 THEN 'outgoing'
               WHEN 3 THEN 'missed' WHEN 5 THEN 'rejected' WHEN 6 THEN 'blocked' ELSE 'other' END,
               number, duration, '{c}:' || {c_id} FROM {c}"""),
    Adapter("Contacts", "contacts", ["contacts2.db"],
            {"d": "data", "mt": "mimetypes", "rc": OptionalTable("raw_contacts", "_id, display_name")}, """
        SELECT rc.display_name, d.data1, CASE mt.mimetype WHEN 'vnd.android.cursor.item/phone_v2' THEN 'phone'
               ELSE 'email' END, 'Contacts', '{d}:' || d.{d_id}
        FROM {d} d JOIN {mt} mt ON mt._id = d.mimetype_id LEFT JOIN {rc} rc ON rc._id = d.raw_contact_id
        WHERE mt.mimetype IN ('vnd.android.cursor.item/phone_v2', 'vnd.android.cursor.item/email_v2')"""),
    Adapter("WhatsApp contacts", "contacts", ["wa.db"], {"w": "wa_contacts"}, """
        SELECT COALESCE(display_name, wa_name), jid, 'whatsapp', '{app}', '{w}:' || {w_id}
        FROM {w} WHERE jid IS NOT NULL"""),
    Adapter("Accounts", "accounts", ["accounts_ce.db", "accounts_de.db", "accounts.db"], {"a": "accounts"}, """
        SELECT name, type, '{db}', '{a}:' || {a_id} FROM {a}"""),
    Adapter("History", "browser_history", ["History"], {"v": "visits", "u": "urls"}, """
        SELECT webkit_utc(v.visit_time), '{app}', u.url, u.title, '{v}:' || v.{v_id}
        FROM {v} v JOIN {u} u ON u.id = v.url"""),
    Adapter("History", "browser_history", ["places.sqlite"], {"v": "moz_historyvisits", "p": "moz_places"}, """
        SELECT utc(v.visit_date), '{app}', p.url, p.title, '{v}:' || v.{v_id}
        FROM {v} v JOIN {p} p ON p.id = v.place_id"""),
    Adapter("Searches", "searches", ["History"], {"k": "keyword_search_terms", "u": "urls"}, """
        SELECT webkit_utc(u.last_visit_time), '{app}', k.term, u.url, '{k}:' || k.{k_id}
        FROM {k} k LEFT JOIN {u} u ON u.id = k.url_id"""),
    Adapter("Typed URLs", "typed_urls", ["Network Action Predictor"], {"n": "network_action_predictor"}, """
        SELECT '{app}', user_text, url, number_of_hits, '{n}:' || {n_id} FROM {n}"""),
    Adapter("Downloads", "downloads", ["History"], {"d": "downloads"}, """
        SELECT webkit_utc(start_time), '{app}', target_path, tab_url, total_bytes, '{d}:' || {d_id} FROM {d}"""),
    Adapter("Saved logins (no passwords)", "saved_logins", ["Login Data"], {"l": "logins"}, """
        SELECT webkit_utc(date_created), '{app}', origin_url, username_value, '{l}:' || {l_id} FROM {l}"""),
    Adapter("Autofill", "autofill", ["Web Data"], {"a": "autofill"}, """
        SELECT utc(date_created), utc(date_last_used), '{app}', name, value, count, '{a}:' || {a_id} FROM {a}"""),
    Adapter("Cookies", "cookies", ["Cookies"], {"c": "cookies"}, """
        SELECT '{app}', host_key, name, webkit_utc(creation_utc), webkit_utc(last_access_utc), '{c}:' || {c_id} FROM {c}"""),
    Adapter("Cookies", "cookies", ["cookies.sqlite"], {"c": "moz_cookies"}, """
        SELECT '{app}', host, name, utc(creationTime), utc(lastAccessed), '{c}:' || {c_id} FROM {c}"""),
    Adapter("Calendar", "calendar_events", ["calendar.db"],
            {"e": "Events", "k": OptionalTable("Calendars", "_id, calendar_displayName, account_name")}, """
        SELECT utc(e.dtstart), utc(e.dtend), e.title, e.eventLocation, e.description,
               k.calendar_displayName, k.account_name, '{e}:' || e.{e_id}
        FROM {e} e LEFT JOIN {k} k ON k._id = e.calendar_id"""),
    Adapter("Routines", "routines", ["routine.db"], {"r": "routine_history"}, """
        SELECT utc(timestamp), name, CASE is_running WHEN 1 THEN 'on' ELSE 'off' END, '{r}:' || {r_id}
        FROM {r}"""),
    Adapter("WhatsApp – receipts", None, ["msgstore.db"], {"m": "message", "r": "receipt_user"}, """
        UPDATE messages SET delivered_utc = r.d, read_utc = r.p, played_utc = r.o
        FROM (SELECT message_row_id, utc(MIN(NULLIF(receipt_timestamp, 0))) AS d,
                     utc(MIN(NULLIF(read_timestamp, 0))) AS p, utc(MIN(NULLIF(played_timestamp, 0))) AS o
              FROM {r} GROUP BY message_row_id) r
        WHERE messages.artifact = '{m}:' || r.message_row_id"""),
    Adapter("App names", None, ["applist.db"], {"a": "appinfo"}, """
        UPDATE installed_apps SET name = a.app_title FROM {a} a
        WHERE a.package_name = installed_apps.package"""),
    Adapter("App usage", USAGE, ["dwbCommon.db"],
            {"u": "usageEvents", "p": OptionalTable("foundPackages", "pkgId, name")}, """
        SELECT utc(u.timeStamp), NULL, p.name, """ + EVENT_CODE.format(col="u.eventType") + """, u.className,
               'Digital Wellbeing (Samsung)', '{u}:' || u.{u_id}
        FROM {u} u LEFT JOIN {p} p ON p.pkgId = u.pkgId"""),
    Adapter("App usage", USAGE, ["app_usage"],
            {"e": "events", "p": OptionalTable("packages", "_id, package_name")}, """
        SELECT utc(e.timestamp), NULL, p.package_name, """ + EVENT_CODE.format(col="e.type") + """, NULL,
               'Digital Wellbeing (Google)', '{e}:' || e.{e_id}
        FROM {e} e LEFT JOIN {p} p ON p._id = e.package_id"""),
    Adapter("App launches", USAGE, ["PkgPredictions.db"], {"s": "tbl_Sample"}, """
        SELECT utc(launch_time), NULL, running_pkg, 'launch', activity_name,
               'App prediction (Samsung)', '{s}:' || {s_id} FROM {s}"""),
    Adapter("App battery usage", USAGE, ["sec_batterystats_history"], {"h": "APP_HISTORY"}, """
        SELECT utc(h.start_time), utc(h.end_time), COALESCE(a.package, 'uid ' || h.uid), 'usage period',
               'fg_time=' || h.fg_time || ', bg_time=' || h.bg_time || ', gps_time=' || h.gps_time ||
               ', audio_time=' || h.audio_time || ', mobile_packet=' || h.mobile_packet ||
               ', wifi_packet=' || h.wifi_packet,
               'Battery history (Samsung)', '{h}:' || h.{h_id}
        FROM {h} h LEFT JOIN installed_apps a ON a.uid = h.uid"""),
    Adapter("Battery / charging", "device_state (time_utc, event, details, source, artifact)",
            ["sec_batterystats_history"], {"b": "BATTERY_EVENT_HISTORY"}, """
        SELECT utc(update_time),
               CASE event_type WHEN 1 THEN 'battery level' WHEN 2 THEN
                    CASE event_value WHEN 1 THEN 'charger connected' ELSE 'charger disconnected' END
                    ELSE 'battery event ' || event_type END,
               CASE event_type WHEN 1 THEN event_value || '%' ELSE 'value=' || event_value END,
               'Battery history (Samsung)', '{b}:' || {b_id}
        FROM {b}"""),
    Adapter("Permission access", "permission_access (time_utc, package, permission, background, source, artifact)",
            ["permission_db"], {"d": "permissionAccessInformations"}, """
        SELECT utc(ACCESS_TIME), PACKAGE_NAME,
               COALESCE(REPLACE(PERMISSION_GROUP_ID, 'android.permission-group.', ''), 'operation ' || OPERATION_CODE),
               CASE BACKGROUND WHEN 1 THEN 'yes' ELSE 'no' END, 'Privacy dashboard (Samsung)', '{d}:' || {d_id}
        FROM {d}"""),
    Adapter("Media", "media (added_utc, modified_utc, taken_utc, device_path, name, mime_type, size, "
                     "latitude, longitude, owner, trashed, source, artifact)",
            ["external.db", "internal.db"], {"f": "files"}, """
        SELECT utc(date_added), utc(date_modified), utc(datetaken), _data, _display_name, mime_type, _size,
               NULLIF(latitude, 0), NULLIF(longitude, 0), owner_package_name,
               CASE is_trashed WHEN 1 THEN 'yes' ELSE 'no' END, 'MediaStore ({db})', '{f}:' || {f_id}
        FROM {f} WHERE mime_type IS NOT NULL"""),
]

FINAL_ADAPTERS = [
    Adapter("Bluetooth (bluetooth_db)", "bluetooth_devices (mac_address, all_fields, source_file)", ["bluetooth_db"],
            {"b": "metadata"}, """
        SELECT address, 'last_active_time=' || last_active_time, '{file}' FROM {b}
        WHERE lower(address) NOT IN (SELECT lower(mac_address) FROM bluetooth_devices)"""),
    Adapter("WhatsApp – location time", None, ["msgstore.db"], {"m": "message", "l": "message_location"}, """
        UPDATE locations SET time_utc = w.time_utc, time_column = 'WhatsApp message time' FROM {l} l
        JOIN messages w ON w.artifact = '{m}:' || l.message_row_id
        WHERE locations.artifact = '{l}:' || l.{l_id}"""),
]

VIEWS = {
    "messages_with_attachments": "SELECT * FROM messages WHERE type != 'text'",
    "transkrypcje_nagran": """
        SELECT COALESCE(t.file_time_utc, v.file_time_utc) AS czas,
               t.app, t.name, t.language, t.text, t.translated_text,
               t.avg_confidence,
               t.low_conf_segments, t.duration_s, t.model, t.error, t.artifact
        FROM transcriptions t
        LEFT JOIN voices v ON v.artifact = t.artifact
        ORDER BY czas""",
    "all_records": """
        SELECT artifact, app, source, 'events' AS stored_in, data FROM events
        UNION ALL SELECT artifact, app, source, 'settings', json_object(key, value) FROM settings
        UNION ALL SELECT artifact, app, source, 'app_data', data FROM app_data""",
    "lokalizacje_istotne": """
        SELECT time_utc, latitude, longitude, locality, place, source, reliability, artifact
        FROM locations
        WHERE reliability IN ('fizyczna', 'aktywność użytkownika')
        ORDER BY time_utc IS NULL, time_utc""",
    "os_czasu": """
        SELECT time_utc, 'location' AS kind,
               COALESCE(place, locality, round(latitude, 5) || ', ' || round(longitude, 5)) AS detail,
               source AS extra, artifact
        FROM locations WHERE time_utc IS NOT NULL AND reliability IN ('fizyczna', 'aktywność użytkownika')
        UNION ALL
        SELECT time_utc, 'app', COALESCE(app_name, package), event, artifact
        FROM app_usage WHERE time_utc IS NOT NULL AND event IN ('foreground', 'launch', 'unlocked')
        UNION ALL
        SELECT time_utc, 'device', event, details, artifact
        FROM app_usage WHERE time_utc IS NOT NULL AND event IN ('screen on', 'device shutdown', 'device startup')
        UNION ALL
        SELECT time_utc, 'device', event, details || ' (' || source || ')', artifact
        FROM device_state WHERE time_utc IS NOT NULL AND event != 'battery level'
        UNION ALL
        SELECT time_utc, 'location access', COALESCE(app_name, package),
               CASE background WHEN 'yes' THEN 'background' ELSE 'foreground' END, artifact
        FROM permission_access WHERE time_utc IS NOT NULL AND permission = 'LOCATION'
        UNION ALL
        SELECT time_utc, 'message', COALESCE(contact_name, contact),
               direction || CASE WHEN body IS NOT NULL THEN ': ' || substr(body, 1, 80) ELSE '' END, artifact
        FROM messages WHERE time_utc IS NOT NULL
        UNION ALL
        SELECT time_utc, 'call', COALESCE(contact_name, number),
               direction || CASE WHEN duration_s IS NOT NULL THEN ' (' || duration_s || 's)' ELSE '' END, artifact
        FROM calls WHERE time_utc IS NOT NULL
        ORDER BY time_utc""",
    "kontekst_lokalizacji": """
        SELECT l.time_utc AS lokalizacja_czas, l.place, l.latitude, l.longitude, l.source,
               e.time_utc AS zdarzenie_czas, e.kind, e.detail,
               CAST(round((julianday(e.time_utc) - julianday(l.time_utc)) * 86400) AS INTEGER) AS offset_s,
               e.artifact
        FROM locations l
        JOIN os_czasu e ON e.kind != 'location'
             AND abs(julianday(e.time_utc) - julianday(l.time_utc)) * 86400 <= 600
        WHERE l.time_utc IS NOT NULL
        ORDER BY l.time_utc, e.time_utc""",
    "ostatnie_slady": """
        SELECT 'last position (with time)' AS what, MAX(time_utc) AS time_utc,
               (SELECT COALESCE(place, locality, '') || ' @ ' || round(latitude, 6) || ', ' || round(longitude, 6)
                       || ' – ' || source
                FROM locations WHERE time_utc IS NOT NULL ORDER BY time_utc DESC LIMIT 1) AS detail
        FROM locations
        UNION ALL SELECT 'last device position (Maps "your location")', MAX(time_utc),
               (SELECT round(latitude, 6) || ', ' || round(longitude, 6) FROM locations
                WHERE source LIKE '%device position%' AND time_utc IS NOT NULL ORDER BY time_utc DESC LIMIT 1)
        FROM locations WHERE source LIKE '%device position%'
        UNION ALL SELECT 'last unlock', MAX(time_utc), NULL FROM app_usage WHERE event = 'unlocked'
        UNION ALL SELECT 'last screen on', MAX(time_utc), NULL FROM app_usage WHERE event = 'screen on'
        UNION ALL SELECT 'last message sent', MAX(time_utc),
               (SELECT source || ' -> ' || COALESCE(contact_name, contact) || ': ' || substr(body, 1, 60)
                FROM messages WHERE direction = 'sent' ORDER BY time_utc DESC LIMIT 1)
        FROM messages WHERE direction = 'sent'
        UNION ALL SELECT 'last location access by an app', MAX(time_utc),
               (SELECT package FROM permission_access WHERE permission = 'LOCATION' ORDER BY time_utc DESC LIMIT 1)
        FROM permission_access WHERE permission = 'LOCATION'
        UNION ALL SELECT 'last charging start', MAX(time_utc), NULL FROM device_state WHERE event = 'charger connected'
        UNION ALL SELECT 'last battery reading', MAX(time_utc),
               (SELECT details FROM device_state WHERE event = 'battery level' ORDER BY time_utc DESC LIMIT 1)
        FROM device_state WHERE event = 'battery level'
        UNION ALL SELECT 'last network registration (IMS)', MAX(time_utc), NULL
        FROM device_state WHERE event LIKE 'network registered%'
        UNION ALL SELECT 'phone start-ups (boots)', GROUP_CONCAT(time_utc, ' | '), NULL
        FROM (SELECT time_utc FROM device_state WHERE event = 'phone started' ORDER BY time_utc)""",
    "sources_detailed": """
        SELECT REPLACE(z.db_file, RTRIM(z.db_file, REPLACE(z.db_file, '/', '')), '') AS file,
               z.app, z.original_table,
               CASE WHEN z.copy_table IS NOT NULL THEN 'copied'
                    WHEN z.records = 0 THEN 'empty – not copied'
                    WHEN z.error LIKE '%skipped' THEN z.error
                    WHEN z.error IS NOT NULL THEN 'read error'
                    ELSE 'unknown' END AS status,
               z.records, o.kind, o.time_column, o.oldest_utc, o.newest_utc, o.used_in,
               z.copy_table, o.columns, z.error,
               p.size AS file_size_b,
               EXISTS (SELECT 1 FROM files w WHERE w.path = z.db_file || '-wal') AS has_wal,
               SUBSTR(z.db_file, LENGTH('{prefix}') + 1) AS path_in_extraction,
               z.db_file AS full_path
        FROM sources z
        LEFT JOIN files p ON p.path = z.db_file
        LEFT JOIN table_catalog o ON o.copy_table = z.copy_table""",
    "database_files": """
        SELECT REPLACE(z.db_file, RTRIM(z.db_file, REPLACE(z.db_file, '/', '')), '') AS file,
               z.app, p.size AS file_size_b,
               COUNT(z.copy_table) AS tables_copied,
               SUM(z.records = 0) AS tables_empty,
               SUM(z.error LIKE '%skipped') AS tables_skipped,
               SUM(z.error IS NOT NULL AND z.error NOT LIKE '%skipped') AS errors,
               COALESCE(SUM(z.records), 0) AS records,
               GROUP_CONCAT(z.copy_table, ', ') AS copy_tables,
               GROUP_CONCAT(CASE WHEN z.error NOT LIKE '%skipped' THEN z.error END, '; ') AS error_details,
               SUBSTR(z.db_file, LENGTH('{prefix}') + 1) AS path_in_extraction,
               z.db_file AS full_path
        FROM sources z LEFT JOIN files p ON p.path = z.db_file
        GROUP BY z.db_file ORDER BY records DESC""",
}
