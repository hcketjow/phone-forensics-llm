from enum import IntEnum, StrEnum


class Reliability(StrEnum):
    HIGH = "wysoka"
    MEDIUM = "średnia"
    LOW = "niska"


class Stage(StrEnum):
    SELECTION = "selekcja"
    TABLE = "tabela"
    VERIFICATION = "weryfikacja"
    TEXT = "tekst"
    ARTIFACT = "artefakt"


class FoundBy(StrEnum):
    TABLE = "tabela"
    TEXT = "tekst"
    ARTIFACT = "artefakt"


class Verdict(StrEnum):
    KEEP = "zapisz"
    NOISE = "szum"


class Decision(StrEnum):
    SAVED = "zapisano"
    SAVED_DESPITE_MODEL = "zapisano mimo oceny modelu (niska)"
    NOISE = "szum"
    NOISE_VALIDATION = "szum (walidacja)"
    NOISE_EMPTY = "szum (puste wartości)"
    NOISE_VERIFICATION = "szum (weryfikacja)"
    CONFIRMED = "potwierdzona"
    KEPT_LOW = "zachowana (niska)"
    SKIPPED = "pominięta"
    SKIPPED_SENDERS = "pominięte"
    EMPTY = "pusta"
    NO_POSITIONS = "brak pozycji"
    NO_MENTIONS = "brak wzmianek"
    ERROR = "błąd"


class TableKind(StrEnum):
    FULL_TEXT = "full-text index (FTS) – copy of text from another table, may contain deleted data"
    KEY_VALUE = "key-value (settings, metadata)"
    TIMESTAMPED = "timestamped events"
    UNTIMESTAMPED = "data without timestamps"


class LocationTier(StrEnum):
    PHYSICAL = "fizyczna"
    USER_ACTIVITY = "aktywność użytkownika"
    CACHE = "cache / sugestia"
    DECODER_NOISE = "szum dekodera"


class Method(StrEnum):
    ADAPTER = "adapter"
    ALEAPP = "aleapp"
    AGENT = "agent"
    AGENT_TEXT = "agent (tekst)"
    DECODER = "dekoder"
    YOLO = "yolo"
    WHISPER = "whisper"
    BLIP = "blip"
    OCR = "ocr"
    IMAGE_ANALYSIS = "analiza obrazu"


class Direction(StrEnum):
    SENT = "sent"
    RECEIVED = "received"
    OUTGOING = "outgoing"
    INCOMING = "incoming"
    MISSED = "missed"
    REJECTED = "rejected"
    BLOCKED = "blocked"


class AccountKind(StrEnum):
    OWN_NUMBER = "numer własny"
    OWN_PROFILE = "profil własny"
    LID = "WhatsApp LID"


class PlaceCategory(IntEnum):
    DEVICE = 0
    UNTIMED = 1
    BUFFER = 2
    SEARCHED = 3
    ROUTE = 4
    SUGGESTED = 5


class PhoneStatus(StrEnum):
    ADDED = "dodany"
    QUEUED = "w kolejce"
    PROCESSING = "przetwarzanie"
    READY = "gotowe"
    ERROR = "błąd"
    INTERRUPTED = "przerwane"


class TopicStatus(StrEnum):
    COUNTING = "liczenie"
    READY = "gotowe"
    ERROR = "błąd"


class JobKind(StrEnum):
    UNPACK = "unpack"
    PIPELINE = "pipeline"


class ThreatKind(StrEnum):
    THREAT = "groźba"
    PRESSURE = "nacisk"
    INSULT = "obelga"
    NONE = "brak"
