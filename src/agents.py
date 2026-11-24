"""Agenci LLM, którzy sami wyszukują w data.db dane z danej dziedziny (lokalizacje, osoby)
i zapisują je do tabel agent_<dziedzina>, odrzucając szum.

Każdy agent pracuje w trzech krokach:
  1. selekcja  – model przegląda katalog wszystkich skopiowanych tabel (nazwy i kolumny)
                 i wskazuje kandydatów; dla pewności dochodzą tabele z kolumnami pasującymi
                 do słów kluczowych dziedziny,
  2. tabele    – dla każdego kandydata model ogląda przykładowe rekordy, decyduje
                 "zapisz" / "szum" i wskazuje, które kolumny odpowiadają polom tabeli
                 wynikowej; Python stosuje to mapowanie do WSZYSTKICH rekordów i odrzuca
                 wartości niepoprawne (współrzędne poza zakresem, (0, 0), tokeny, puste),
  3. teksty    – model czyta treści wiadomości, transkrypcji, wydarzeń kalendarza i wyszukiwań
                 i wypisuje wzmianki; zapisywane są tylko te, których cytat naprawdę
                 występuje w tekście źródłowym.

Każda decyzja (także odrzucenie) trafia do tabeli agent_decisions, więc nic nie znika
bez śladu. Wspólne reguły odrzucania szumu są w prompts/agent_rules.md.
"""
import argparse
import json
import os
import importlib
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime

import requests

from adapters import (BIELIK_MODEL, EXTRACTION_DIR, OLLAMA_NUM_CTX, OLLAMA_NUM_GPU, OLLAMA_WORKERS,
                      PROJECT_DIR, RESULTS_DIR, TOKEN)
from geo import device_zone, plausible_point
from ollama_env import estimate_tokens, request_ctx, was_truncated
from timeutil import to_utc

RULES_PATH = os.path.join(PROJECT_DIR, "prompts", "agent_rules.md")
TRIAGE_BATCH = 20
TRIAGE_TOKENS = 2200     # tokenów listy tabel w jednej partii (reszta okna: zasady, instrukcja, odpowiedź)
SAMPLE_RECORDS = 5
SAMPLE_VALUE_CHARS = 100
SAMPLE_RECORD_CHARS = 700
KV_SAMPLE_KEYS = 50
AGENT_NUM_CTX = OLLAMA_NUM_CTX  # próbki rekordów są przycinane, by zmieścić się w tym kontekście
TEXT_BATCH_CHARS = 3500
TEXT_BATCH_ITEMS = 15
TEXT_ITEM_CHARS = 600
# Limit długości odpowiedzi: bez niego model potrafił zapętlić się na liście wzmianek
# i generować przez kilkanaście minut. Ucięta odpowiedź nie jest poprawnym JSON-em i jest ponawiana.
MAX_ANSWER_TOKENS = 2048
LLM_TIMEOUT_S = 300
RELIABILITY = ["wysoka", "średnia", "niska"]
PLACEHOLDERS = {"", "null", "none", "unknown", "undefined", "nan", "n/a", "-", "0", "0.0", "default"}
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}")
COORDS = re.compile(r"(-?\d{1,2}\.\d{3,})\s*[,;]\s*(-?\d{1,3}\.\d{3,})")

# Teksty, w których agenci szukają wzmianek:
# (tabela, wyrażenie czasu, kolumna aplikacji, kolumny tekstu, kolumna nadawcy lub None)
TEXT_SOURCES = (
    ("messages", "time_utc", "source", ("body", "translated_text"), "contact"),
    ("transcriptions", "file_time_utc", "app", ("text", "translated_text"), None),
    ("calendar_events", "start_utc", "calendar", ("title", "location", "description"), None),
    ("searches", "time_utc", "browser", ("term",), None),
    ("browser_history", "time_utc", "browser", ("title",), None),
)


# Etap "artefakty": wiersze tabeli `locations`, które zapisują dekodery plików binarnych
# (file_artifacts.py: chip GPS, bufory Google Maps, EXIF, filmy). Tych plików nie ma w katalogu
# tabel, więc bez tego etapu agent ich nie widzi.
ARTIFACT_RELIABILITY = {"fizyczna": "wysoka", "aktywność użytkownika": "średnia", "cache / sugestia": "niska"}
# Dekodery przeszukujące plik bajt po bajcie: każda para liczb wyglądająca jak współrzędne staje się
# "pozycją", więc większość ich trafień to szum (np. punkty w Zatoce Gwinejskiej z mtkgps.dat).
BLIND_DECODERS = ("GPS HAL",)
# Miejsca tylko wyświetlone w Mapach, bez czasu – źródło samo opisuje je jako "not proof of a visit".
SKIPPED_ARTIFACT_SOURCES = ("place cache",)
ARTIFACT_MODEL = "dekoder (bez modelu)"  # wpis w kolumnie model: te pozycje nie pochodzą od LLM
def locality_names(points):
    """Najbliższa miejscowość dla każdego punktu (offline, baza GeoNames w pakiecie reverse_geocoder).
    Bez pakietu zwraca None – punkty zostają zapisane bez nazwy."""
    if not points:
        return []
    try:
        rg = importlib.import_module("reverse_geocoder")
    except ImportError:
        return None
    return [", ".join(p for p in (r.get("name"), r.get("admin2"), r.get("cc")) if p)
            for r in rg.search(points, mode=1)]


def system_sender(sender):
    """Nadawca systemowy lub komercyjny: nazwa zamiast numeru ("PLAY", "ALERT RCB") albo krótki
    numer usługowy ("100", "8001"). Ich wiadomości (alerty, reklamy, saldo) nie mówią nic o miejscach
    ani osobach użytkownika. Prawdziwy nadawca ma pełny numer lub identyfikator komunikatora."""
    if sender is None or not str(sender).strip():
        return False
    return len(re.sub(r"\D", "", str(sender).split("@")[0])) < 7


@dataclass(frozen=True)
class Field:
    name: str
    kind: str  # time | latitude | longitude | number | text | label | handle | phone | email
    description: str


@dataclass(frozen=True)
class Domain:
    name: str
    goal: str
    fields: tuple
    required_any: tuple
    # Grupy pól weryfikowalnych bez interpretacji (współrzędne, telefon, e-mail). Tylko one mogą
    # uratować rekord z tabeli, którą model uznał za szum; pola tekstowe wtedy nie wystarczą.
    hard_groups: tuple
    keywords: tuple
    # Słowa w nazwach kolumn, które same (bez oceny modelu) kierują tabelę do sprawdzenia.
    # Słabsze słowa z `keywords` (np. "address", które w SMS-ach oznacza numer) służą tylko
    # do wyboru przykładowych rekordów.
    strong_keywords: tuple
    mention_goal: str
    mention_field: str
    # Rola wzmianki w tekście -> wiarygodność nadawana przez kod (None = szum, nie zapisuj).
    # Model wybiera tylko rolę z zamkniętej listy; sam nie ocenia wiarygodności, bo mniejszy
    # model dawał "wysoka" nawet wzmiankom z newsów.
    mention_roles: tuple = ()
    # Czym ma być value wzmianki (prompt) i czego nie wolno zapisać jako wartości (walidacja).
    mention_value: str = ""
    mention_reject: str = ""
    # Jeśli ustawione: wartość wzmianki przechodzi tylko, gdy pasuje do mention_require (np. zawiera
    # nazwę własną albo numer) albo do mention_allow (ogólne miejsca, które niosą informację).
    mention_require: str = ""
    mention_allow: str = ""
    # Czy agent przegląda też tabelę `locations` z dekoderów plików binarnych.
    artifacts: bool = False

    @property
    def table(self):
        return f"agent_{self.name}"

    @property
    def output_fields(self):
        return [f for f in self.fields if f.kind != "time"]


LOCATIONS = Domain(
    name="lokalizacje",
    goal=("danych o położeniu użytkownika lub urządzenia: współrzędnych GPS, nazw odwiedzanych, zapisanych "
          "lub wyszukiwanych miejsc, adresów, a także sieci Wi-Fi i stacji bazowych wskazujących miejsce"),
    fields=(
        Field("time", "time", "czas, w którym urządzenie było w miejscu albo miejsce zostało zapisane"),
        Field("latitude", "latitude", "szerokość geograficzna"),
        Field("longitude", "longitude", "długość geograficzna"),
        Field("accuracy_m", "number", "dokładność pozycji w metrach"),
        Field("place", "label", "nazwa miejsca"),
        Field("address", "label", "adres"),
        Field("network", "text", "SSID lub BSSID sieci Wi-Fi albo identyfikator komórki sieci"),
    ),
    required_any=(("latitude", "longitude"), ("place",), ("address",), ("network",)),
    hard_groups=(("latitude", "longitude"),),
    keywords=("latitude", "longitude", "lat", "lng", "lon", "geo", "geohash", "locat", "place", "address",
              "addr", "street", "city", "venue", "gps", "coord", "ssid", "bssid", "cellid", "geofence"),
    strong_keywords=("latitude", "longitude", "lat", "lng", "geo", "geohash", "gps", "coord", "bssid",
                     "geofence"),
    mention_goal="nazwy miejsc, adresy, współrzędne i opisy położenia (np. 'jestem pod dworcem')",
    mention_field="place",
    mention_roles=(
        ("użytkownik jest lub był w tym miejscu", "średnia"),
        ("plan, spotkanie lub cel podróży użytkownika", "niska"),
        ("miejsce związane z inną osobą (rozmówcą, rodziną)", "niska"),
        ("ogólna wzmianka (wiadomości, temat rozmowy, reklama)", None),
    ),
    mention_value="wyłącznie nazwa miejsca, adres lub współrzędne – nie czas, nie termin, nie osoba",
    # Wyrażenia czasu, które model wpisywał jako miejsca ("Niedziela o 21:00", "weekend").
    mention_reject=(r"(?i)^(w\s+|we\s+|o\s+|na\s+)?(poniedziałek|wtorek|środ|czwart|piąt|sobot|niedziel|weekend|"
                    r"jutro|dziś|dzisiaj|wczoraj|rano|wieczor|wieczór|po\s+pracy|godzin|\d{1,2}[:.]\d{2})"
                    # same ogólne słowa bez nazwy własnej
                    r"|^(miasto|miasta|mieście|dom|domu|praca|pracy|ulica|ulicy|ulice|tam|tu|tutaj|city|home|work|"
                    r"here|there)$"
                    # określenie wskazujące zamiast nazwy ("to piękne miejsce", "ta impreza", "this place")
                    r"|^(to|ta|ten|tej|tym|tę|tego|te|tamt\w+|jakie\w*|jakiś|jakaś|this|that|some)\s"
                    # ogólny rzeczownik bez nazwy własnej; osoby wpisane jako miejsce
                    r"|^(restaurac\w+|restaurant|uczelni\w*|university|uniwersytet\w*|szkoł\w+|szkole|school|"
                    r"impre\w+|party|kawiarni\w*|cafe|café|bar|sklep\w*|shop|store|miejsc\w*|place|location|"
                    r"lokal\w*|mieszkani\w*|apartment|hotel\w*|przyjaci\w+|znajom\w+|friend\w*)$"),
    # Zasada odwrotna do listy ogólników: miejsce z tekstu musi zawierać nazwę własną (wielką literę)
    # albo numer ("autobus 511"). Model w każdym przebiegu formułuje ogólniki inaczej ("randka",
    # "coffee with you"), więc sama lista odrzucanych słów zawsze byłaby niepełna.
    mention_require=r"[A-ZĄĆĘŁŃÓŚŹŻ]|\d",
    # Ogólne miejsca, które mimo braku nazwy mówią coś o aktywności użytkownika.
    mention_allow=r"(?i)^(siłowni\w*|siłownię|gym)$",
    artifacts=True,
)

PEOPLE = Domain(
    name="osoby",
    goal=("danych identyfikujących osoby, z którymi kontaktował się użytkownik, oraz konta samego "
          "użytkownika: imion i nazwisk, numerów telefonów, adresów e-mail, nazw w komunikatorach"),
    fields=(
        Field("time", "time", "czas kontaktu albo utworzenia wpisu"),
        Field("name", "label", "imię, nazwisko lub nazwa wyświetlana osoby"),
        Field("phone", "phone", "numer telefonu"),
        Field("email", "email", "adres e-mail"),
        Field("handle", "handle", "login, nazwa użytkownika albo identyfikator w komunikatorze (np. JID)"),
    ),
    required_any=(("name",), ("phone",), ("email",), ("handle",)),
    hard_groups=(("phone",), ("email",)),
    keywords=("phone", "email", "mail", "jid", "contact", "displayname", "sender", "recipient",
              "participant", "nick", "nickname", "username"),
    strong_keywords=("email", "jid", "displayname", "nickname", "username", "phonenumber"),
    mention_goal="imiona, nazwiska, pseudonimy, numery telefonów i adresy e-mail osób",
    mention_field="name",
    mention_roles=(
        ("rozmówca lub kontakt użytkownika", "średnia"),
        ("osoba wspomniana w rozmowie", "niska"),
        ("ogólna wzmianka (osoba publiczna, reklama, stopka)", None),
    ),
    mention_value="imię, nazwisko, pseudonim, numer telefonu lub e-mail – nie sama rola, zawód ani relacja",
    # Same role i relacje bez imienia ("profesor", "mama") nie identyfikują osoby.
    mention_reject=(r"(?i)^(pan|pani|profesor\w*|doktor\w*|szef\w*|mama|mamcia|tata|córeczk\w*|syn\w*|"
                    r"brat\w*|siostr\w*|kolega|koleżank\w*|chłopak\w*|dziewczyn\w*|mała|mały|kochanie|ex|były|była|"
                    r"friend|mom|dad|boyfriend|girlfriend)$"),
)

DOMAINS = {d.name: d for d in (LOCATIONS, PEOPLE)}


class OllamaJSON:
    """Klient Ollamy wymuszający odpowiedź zgodną ze schematem JSON (parametr `format`)."""

    def __init__(self, model_name=BIELIK_MODEL, endpoint="http://127.0.0.1:11434",
                 timeout=LLM_TIMEOUT_S, retries=3, num_ctx=AGENT_NUM_CTX, num_gpu=OLLAMA_NUM_GPU):
        self.model_name = model_name
        self.num_gpu = num_gpu  # liczba warstw na GPU; None = Ollama decyduje sama
        self.endpoint = endpoint.rstrip("/")
        self.timeout, self.retries, self.num_ctx = timeout, retries, num_ctx

    def window(self, system, user):
        """Okno kontekstu dla tego zapytania: zwykle self.num_ctx, a gdy prompt z zapasem na odpowiedź
        by się nie zmieścił – większe (zaokrąglone do 1024), żeby Ollama nie obcięła instrukcji."""
        needed = estimate_tokens(system) + estimate_tokens(user) + min(MAX_ANSWER_TOKENS, 1024) + 64
        if needed <= self.num_ctx:
            return self.num_ctx, needed
        return -(-needed // 1024) * 1024, needed

    def ask(self, system, user, schema):
        last_error = None
        num_ctx, estimated = self.window(system, user)
        for attempt in range(1, self.retries + 1):
            try:
                sent_ctx = request_ctx(num_ctx)
                response = requests.post(f"{self.endpoint}/api/chat", json={
                    "model": self.model_name,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                    "format": schema,
                    "stream": False,
                    # Przy ponowieniu lekko podnosimy temperaturę, żeby nie powtórzyć tej samej pętli.
                    "options": {"temperature": 0 if attempt == 1 else 0.3, "num_ctx": sent_ctx,
                                "num_predict": MAX_ANSWER_TOKENS, "repeat_penalty": 1.15,
                                **({"num_gpu": self.num_gpu} if self.num_gpu is not None else {})},
                }, timeout=self.timeout)
                if response.status_code == 500 and self.num_gpu is not None:
                    # np. inny proces zajął VRAM i cały model się nie mieści – zamiast błędu
                    # przechodzimy na automatyczny podział GPU/CPU (wolniej, ale działa)
                    print(f"    Ollama nie załadowała modelu z num_gpu={self.num_gpu} – "
                          "przechodzę na automatyczny podział GPU/CPU")
                    self.num_gpu = None
                response.raise_for_status()
                body = response.json()
                if was_truncated(body.get("prompt_eval_count"), sent_ctx, estimated):
                    # Ollama obcięła prompt (model nie widział instrukcji) – ponawiamy z dwa razy większym oknem
                    num_ctx *= 2
                    raise ValueError(f"Ollama obcięła prompt do {body.get('prompt_eval_count')} tokenów "
                                     f"(szacunek {estimated}) – ponawiam z num_ctx={num_ctx}")
                if body.get("done_reason") == "length":
                    raise ValueError(f"odpowiedź ucięta po {MAX_ANSWER_TOKENS} tokenach")
                return json.loads(body["message"]["content"])
            except (requests.RequestException, ValueError, KeyError) as error:
                last_error = error
                if attempt < self.retries:
                    print(f"    ponawiam zapytanie do modelu ({attempt}/{self.retries}): {error}")
        raise RuntimeError(f"model nie odpowiedział poprawnie po {self.retries} próbach: {last_error}")


# ---------- walidacja wartości (deterministyczny filtr szumu) ----------

def clean_text(value, limit=300):
    if value is None or isinstance(value, (dict, list, bytes)):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if text.lower() in PLACEHOLDERS or not re.search(r"[^\W_]", text) or TOKEN.fullmatch(text):
        return None
    return text[:limit]


HEX_LIKE = re.compile(r"(?=.*\d)[0-9A-Fa-f.\- ]{8,}")
# Kolumna wskazana przez model jest odrzucana, gdy poprawnych wartości jest mniej niż tyle.
# Niżej niż 50%, bo niektóre kolumny są mieszane (np. contacts2.db/data.data1: telefon albo e-mail).
COLUMN_MIN_VALID = 0.35


def clean_label(value):
    """Nazwa miejsca, adres, imię: krótka etykieta z literami. Odrzuca same cyfry ("8"), zakodowane
    klucze wyszukiwania ("423A2E382A3240") i całe treści wiadomości wpisane jako "imię"."""
    text = clean_text(value, limit=1000)
    if not text or len(re.findall(r"[^\W\d_]", text)) < 2 or HEX_LIKE.fullmatch(text):
        return None
    if len(text) > 100 or len(text.split()) > 8:
        return None
    # pytania, wykrzyknienia i emoji to treść wiadomości, nie nazwa
    if re.search(r"[?!…]|[\U0001F300-\U0001FAFF\u2600-\u27BF]", text):
        return None
    return text


def clean_handle(value):
    """Login / JID / identyfikator: bez spacji, z literą, '@' albo co najmniej 7 cyframi.
    Odrzuca numery wierszy bazy ("11", "-1")."""
    text = clean_text(value, limit=1000)
    if not text or len(text) > 100 or " " in text:
        return None
    return text if re.search(r"[^\W\d_]|@", text) or len(re.sub(r"\D", "", text)) >= 7 else None


def clean_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def clean_phone(value):
    """Numer telefonu: same cyfry i znaki + - ( ) . oraz spacje (część przed '@' w JID).
    Odrzuca dowolny tekst, w którym tylko występują cyfry (np. SMS operatora z kwotą)."""
    text = clean_text(value)
    if not text:
        return None
    number = text.split("@")[0].strip()
    if not re.fullmatch(r"[\d\s+()\-./]{7,25}", number):
        return None
    digits = re.sub(r"\D", "", number)
    return text if 7 <= len(digits) <= 15 else None


# Identyfikatory komunikatorów wyglądają jak adresy e-mail, ale nimi nie są (należą do pola handle).
MESSENGER_DOMAINS = ("s.whatsapp.net", "g.us", "lid", "broadcast", "newsletter", "c.us")


def clean_email(value):
    text = clean_text(value)
    if not text or not EMAIL.fullmatch(text):
        return None
    domain = text.rsplit("@", 1)[1].lower()
    return None if any(domain == d or domain.endswith("." + d) for d in MESSENGER_DOMAINS) else text


def clean_coordinates(latitude, longitude):
    latitude, longitude = clean_number(latitude), clean_number(longitude)
    if latitude is None or longitude is None:
        return None, None
    for divisor in (1, 1e6, 1e7):
        la, lo = latitude / divisor, longitude / divisor
        if -90 <= la <= 90 and -180 <= lo <= 180:
            if abs(la) < 1e-6 and abs(lo) < 1e-6:
                return None, None
            return round(la, 7), round(lo, 7)
    return None, None


CLEANERS = {"time": to_utc, "number": clean_number, "text": clean_text, "label": clean_label,
            "handle": clean_handle, "phone": clean_phone, "email": clean_email}


def build_row(domain, mapping, record, hard_only=False):
    """Zamienia rekord źródłowy na wiersz tabeli agenta według mapowania wskazanego przez model.
    Zwraca None, jeśli po walidacji nie zostaje żadna kompletna informacja (rekord = szum)."""
    row = {}
    for field in domain.fields:
        if field.kind in ("latitude", "longitude"):
            continue
        column = mapping.get(field.name)
        row[field.name] = CLEANERS[field.kind](record.get(column)) if column else None
    latitude = next((f.name for f in domain.fields if f.kind == "latitude"), None)
    longitude = next((f.name for f in domain.fields if f.kind == "longitude"), None)
    if latitude and longitude:
        row[latitude], row[longitude] = (
            clean_coordinates(record.get(mapping.get(latitude)), record.get(mapping.get(longitude)))
            if mapping.get(latitude) and mapping.get(longitude) else (None, None))
    if hard_only:
        # Model uznał tabelę za szum: zostają tylko twarde dane, pola tekstowe są czyszczone.
        hard = {name for group in domain.hard_groups for name in group}
        row = {k: (v if k in hard or k == "time" else None) for k, v in row.items()}
    groups = domain.hard_groups if hard_only else domain.required_any
    if not any(all(row.get(name) is not None for name in group) for group in groups):
        return None
    return row


def mention_row(domain, value):
    """Umieszcza znormalizowaną wzmiankę z tekstu w odpowiednim polu tabeli agenta."""
    names = {f.name: f for f in domain.fields}
    row = {name: None for name in names}
    if "email" in names and clean_email(value):
        row["email"] = clean_email(value)
    elif "phone" in names and clean_phone(value) and re.fullmatch(r"[\d\s+()\-./]+", value.strip()):
        row["phone"] = clean_phone(value)
    elif "latitude" in names and (match := COORDS.search(value)):
        row["latitude"], row["longitude"] = clean_coordinates(*match.groups())
        if row["latitude"] is None:
            row[domain.mention_field] = clean_text(value)
    else:
        row[domain.mention_field] = clean_text(value)
    return row if any(all(row.get(n) is not None for n in g) for g in domain.required_any) else None


def column_words(name):
    """'latitude_e6' -> [latitude, e6]; 'mLastLatitude' -> [m, last, latitude]; 'display_name' i
    'displayName' dają też złączone 'displayname'."""
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", str(name).strip())
    words = [p.lower() for p in parts]
    return words + ["".join(words[i:i + 2]) for i in range(len(words) - 1)]


def resolve_column(value, available):
    """Nazwa kolumny wskazana przez model: dokładna albo pierwsza istniejąca z listy / z dopiskiem.
    Model podawał np. "display_name, given_name" albo "user (np. 48790500500)"."""
    if not value:
        return None
    value = str(value).strip()
    if value in available:
        return value
    for candidate in re.split(r"[,;/|]|\s+lub\s+|\s+or\s+", re.sub(r"\(.*?\)", "", value)):
        candidate = candidate.strip().strip("'\"`")
        if candidate in available:
            return candidate
    return None


def meaningful(value):
    """Wartość niosąca informację: nie pusta, nie zero, nie placeholder, nie blob."""
    if value is None or isinstance(value, (dict, list, bytes)):
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() not in PLACEHOLDERS


def normalized(text):
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def source_sentence(text, value):
    """Zdanie z tekstu źródłowego, w którym występuje wartość (cytat zawsze pochodzi ze źródła)."""
    for sentence in re.split(r"(?<=[.!?|])\s+", str(text or "")):
        if value_grounded(value, sentence):
            return sentence.strip(" |")
    return None


def value_grounded(value, quote):
    """Wartość musi wynikać z cytatu: występuje w nim dosłownie albo (po odmianie, np.
    'Marszałkowskiej' -> 'Marszałkowska') każde jej słowo ma w cytacie słowo o tym samym rdzeniu."""
    value, quote = normalized(value), normalized(quote)
    if not value:
        return False
    if value in quote:
        return True
    quote_words = re.findall(r"[^\W_]+", quote)
    value_words = [w for w in re.findall(r"[^\W_]+", value) if len(w) > 2]
    return bool(value_words) and all(
        any(q[:max(3, len(w) - 3)] == w[:max(3, len(w) - 3)] for q in quote_words) for w in value_words)


# ---------- dostęp do danych w data.db ----------

def table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
                      (name,)).fetchone() is not None


def table_columns(db, name):
    return [r[1] for r in db.execute(f'PRAGMA table_info("{name}")')]


def load_records(db, copy_table, kind):
    """Rekordy skopiowanej tabeli zapisane w zbiorczych tabelach events / app_data / settings
    (collect_remaining w collect_extracted_data.py). Tabela klucz-wartość jest zwracana jako
    jeden rekord {klucz: wartość}."""
    low, high = copy_table + ":", copy_table + ";"
    if kind.startswith("key-value"):
        merged = {}
        for key, value in db.execute("SELECT key, value FROM settings WHERE artifact >= ? AND artifact < ?",
                                     (low, high)):
            if key is not None:
                merged.setdefault(str(key), value)
        return [(copy_table, merged)] if merged else []
    records = []
    for table in ("events", "app_data"):
        for artifact, data in db.execute(
                f"SELECT artifact, data FROM {table} WHERE artifact >= ? AND artifact < ?", (low, high)):
            try:
                records.append((artifact, json.loads(data)))
            except (TypeError, ValueError):
                continue
    return records


def render_value(value):
    if isinstance(value, dict) and "blob_bytes" in value:
        strings = [s[:40] for s in value.get("strings", [])[:2]]
        return f"<blob {value['blob_bytes']} B{': ' + ' | '.join(strings) if strings else ''}>"
    text = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
    return text if len(text) <= SAMPLE_VALUE_CHARS else text[:SAMPLE_VALUE_CHARS] + "…"


def render_sample(keywords, records, key_value):
    if key_value:
        merged = records[0][1]
        keys = sorted(merged, key=lambda k: not any(w in k.lower() for w in keywords))
        return "\n".join(f"{k} = {render_value(merged[k])}" for k in keys[:KV_SAMPLE_KEYS])
    # Część przykładów to rekordy z niepustymi, niezerowymi wartościami w kolumnach pasujących
    # do dziedziny, żeby model nie ocenił tabeli po samych pustych rekordach; reszta jest
    # rozłożona równomiernie po tabeli.
    def meaningful(record):
        return sum(1 for k, v in record.items() if any(w in k.lower() for w in keywords)
                   and v not in (None, "", 0, 0.0, "0") and not isinstance(v, dict))
    best = sorted(range(len(records)), key=lambda i: -meaningful(records[i][1]))[:SAMPLE_RECORDS // 2 + 1]
    step = max(1, len(records) // SAMPLE_RECORDS)
    chosen = list(dict.fromkeys(best + list(range(0, len(records), step))))[:SAMPLE_RECORDS]
    lines = []
    for _, record in (records[i] for i in sorted(chosen)):
        text = "; ".join(f"{k}={render_value(v)}" for k, v in record.items() if v not in (None, ""))
        lines.append("- " + (text[:SAMPLE_RECORD_CHARS] + "…" if len(text) > SAMPLE_RECORD_CHARS else text))
    return "\n".join(lines)


# ---------- agent ----------

class DomainAgent:
    def __init__(self, db, llm, domain, rules, max_tables=None, workers=1):
        self.db, self.llm, self.domain, self.max_tables = db, llm, domain, max_tables
        self.workers = workers
        self.system = f"{rules}\n\nTwoja dziedzina: szukasz {domain.goal}."
        self.seen = set()
        self.run_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # -- zapis --

    def prepare_tables(self, use_tables=True, use_texts=True):
        """Pełny przebieg tworzy tabelę od nowa. Przebieg jednego etapu (np. tylko teksty) usuwa
        wyłącznie wyniki i decyzje tego etapu, a wyniki drugiego zostają."""
        fields = ", ".join(f"{f.name} REAL" if f.kind in ("latitude", "longitude", "number") else f.name
                           for f in self.domain.output_fields)
        self.db.execute("""CREATE TABLE IF NOT EXISTS agent_decisions (run_at, domain, stage, target, app,
            decision, reason, details, rows_saved INTEGER, rows_rejected INTEGER, model)""")
        partial = (use_tables != use_texts) and table_exists(self.db, self.domain.table)
        if partial:
            found_by, stages = ((("tabela", "artefakt"), ("selekcja", "tabela", "artefakt")) if use_tables
                                else (("tekst",), ("tekst",)))
            self.db.execute(f"DELETE FROM {self.domain.table} WHERE found_by IN "
                            f"({', '.join('?' * len(found_by))})", found_by)
            self.db.execute(f"DELETE FROM agent_decisions WHERE domain = ? AND stage IN "
                            f"({', '.join('?' * len(stages))})", (self.domain.name, *stages))
            names = ["time_utc"] + [f.name for f in self.domain.output_fields]
            for row in self.db.execute(f"SELECT {', '.join(names)} FROM {self.domain.table}"):
                self.seen.add(self.row_key(row[0], row[1:]))
        else:
            self.db.execute(f"DROP TABLE IF EXISTS {self.domain.table}")
            self.db.execute(f"""CREATE TABLE {self.domain.table} (time_utc, {fields}, category, reliability,
                reason, quote, found_by, app, source, artifact, model)""")
            self.db.execute("DELETE FROM agent_decisions WHERE domain = ?", (self.domain.name,))
        for table in ("events", "app_data", "settings"):
            self.db.execute(f"CREATE INDEX IF NOT EXISTS {table}_artifact ON {table} (artifact)")

    def decide(self, stage, target, app, decision, reason, details=None, saved=0, rejected=0, model=None):
        self.db.execute("INSERT INTO agent_decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            self.run_at, self.domain.name, stage, target, app, decision, reason,
            json.dumps(details, ensure_ascii=False) if details is not None else None,
            saved, rejected, model or self.llm.model_name))
        self.db.commit()

    @staticmethod
    def row_key(time_utc, values):
        return (time_utc, *[round(v, 5) if isinstance(v, float) else normalized(v) for v in values])

    def save(self, row, time_utc, category, reliability, reason, quote, found_by, app, source, artifact,
             model=None):
        values = [row.get(f.name) for f in self.domain.output_fields]
        key = self.row_key(time_utc, values)
        if key in self.seen:
            return False
        self.seen.add(key)
        self.db.execute(f"INSERT INTO {self.domain.table} VALUES ({', '.join('?' * (len(values) + 10))})", (
            time_utc, *values, category, reliability, reason, quote, found_by, app, source, artifact,
            model or self.llm.model_name))
        return True

    # -- krok 1: selekcja tabel --

    def catalog(self):
        rows = self.db.execute("""SELECT copy_table, app, db_file, original_table, records, columns, kind,
                                         time_column, oldest_utc, newest_utc
                                  FROM table_catalog WHERE kind NOT LIKE 'full-text%'
                                  ORDER BY app, db_file, original_table""").fetchall()
        keys = ("copy_table", "app", "db_file", "original_table", "records", "columns", "kind",
                "time_column", "oldest_utc", "newest_utc")
        return [dict(zip(keys, r)) for r in rows]

    def keyword_hit(self, table):
        """Słowo kluczowe musi być całym słowem nazwy kolumny (latitude_e6, mLatitude, COL_LAT),
        a nie dowolnym fragmentem: wcześniej "city" trafiało w "capacity", a "address" w "ip_address"."""
        for name in [table["original_table"], *table["columns"].split(",")]:
            words = column_words(name)
            if set(words) & {"ip", "mac", "email", "server", "proxy"} and self.domain.name == "lokalizacje":
                continue
            if any(word == key or (len(key) >= 4 and word.startswith(key))
                   for word in words for key in self.domain.strong_keywords):
                return True
        return False

    # -- krok 2: analiza kandydatów --

    def inspect_schema(self):
        mapping = {f.name: {"type": "string"} for f in self.domain.fields}
        return {"type": "object", "required": ["decision", "reason", "category", "reliability", "mapping"],
                "properties": {
                    "decision": {"type": "string", "enum": ["zapisz", "szum"]},
                    "reason": {"type": "string", "maxLength": 200},
                    "category": {"type": "string", "maxLength": 60},
                    "reliability": {"type": "string", "enum": RELIABILITY},
                    "mapping": {"type": "object", "required": list(mapping), "properties": mapping}}}

    def domain_columns(self, columns):
        """Kolumny (lub klucze), których nazwa zawiera słowo kluczowe dziedziny."""
        return [c for c in columns
                if any(w == k or (len(k) >= 4 and w.startswith(k))
                       for w in column_words(c) for k in self.domain.keywords)]

    def has_domain_values(self, records):
        """Odsiew przed modelem: jeśli tabela ma kolumny dziedziny, a wszystkie ich wartości są
        puste, zerowe lub zastępcze (np. współrzędne (0, 0)), walidacja i tak odrzuciłaby każdy
        rekord, więc pytanie modelu nic nie da. Tabela bez takich kolumn idzie do modelu."""
        columns = self.domain_columns(list(records[0][1]))
        if not columns:
            return True
        return any(meaningful(record.get(c)) for _, record in records for c in columns)

    def clean_answer(self, answer, available):
        answer = dict(answer or {})
        mapping = {}
        for name, column in (answer.get("mapping") or {}).items():
            column = resolve_column(column, available)
            if column:
                mapping[name] = column
            elif (answer.get("mapping") or {}).get(name):
                print(f"    model wskazał nieistniejącą kolumnę {answer['mapping'][name]!r} dla pola {name} – pomijam")
        answer["mapping"] = mapping
        if answer.get("reliability") not in RELIABILITY:
            answer["reliability"] = "niska"
        return answer

    def check_columns(self, mapping, records):
        """Kontrola całej kolumny: jeśli większość niepustych wartości wskazanej kolumny nie przechodzi
        walidacji pola (np. model wskazał treść SMS-ów jako "imię"), kolumna jest odrzucana w całości,
        zamiast przepuszczać pojedyncze krótkie wiadomości ("Okej") jako imiona."""
        kinds = {f.name: f.kind for f in self.domain.fields}
        kept, dropped = dict(mapping), {}
        for name, column in mapping.items():
            if kinds.get(name) not in ("label", "handle", "phone", "email"):
                continue
            values = [r.get(column) for _, r in records if meaningful(r.get(column))]
            if not values:
                continue
            valid = sum(CLEANERS[kinds[name]](v) is not None for v in values)
            if valid / len(values) < COLUMN_MIN_VALID:
                dropped[name] = f"{column} ({valid}/{len(values)} poprawnych)"
                del kept[name]
        return kept, dropped

    def apply_answer(self, table, records, answer, why, position):
        label = f"{table['app'] or 'system'} / {table['original_table']}"
        mapping, dropped = self.check_columns(answer["mapping"], records)
        answer = {**answer, "mapping": mapping}
        details = {"selected_by": why, "mapping": answer["mapping"], "category": answer.get("category"),
                   "model_decision": answer.get("decision"), "model_reason": answer.get("reason"),
                   **({"dropped_columns": dropped} if dropped else {})}
        model_keeps = answer.get("decision") == "zapisz"
        if not answer["mapping"]:
            reason = answer.get("reason") or "brak kolumn z danymi dziedziny"
            self.decide("tabela", table["copy_table"], table["app"], "szum", reason, details)
            print(f"  {position} {self.domain.name} – {label}: szum – {reason}")
            return
        # Model widział tylko kilka przykładów. Gdy uznał tabelę za szum, ale wskazał kolumny,
        # rekordy i tak przechodzą walidację; zostają tylko twarde dane z wiarygodnością "niska".
        reliability = answer["reliability"] if model_keeps else "niska"
        reason = (answer.get("reason") if model_keeps else
                  f"model ocenił tabelę jako szum na podstawie przykładów ({answer.get('reason')}), "
                  "ale rekord przeszedł walidację wartości")
        saved = rejected = 0
        source = f"{os.path.basename(table['db_file'])} / {table['original_table']}"
        for artifact, record in records:
            row = build_row(self.domain, answer["mapping"], record, hard_only=not model_keeps)
            if row is None:
                rejected += 1
            elif self.save(row, row.get("time"), answer.get("category"), reliability, reason, None,
                           "tabela", table["app"], source, artifact):
                saved += 1
            else:
                rejected += 1
        if saved:
            decision = "zapisano" if model_keeps else "zapisano mimo oceny modelu (niska)"
        else:
            decision = "szum (walidacja)" if model_keeps else "szum"
        summary = reason if saved else (answer.get("reason") if not model_keeps
                                        else "żaden rekord nie przeszedł walidacji wartości")
        self.decide("tabela", table["copy_table"], table["app"], decision, summary, details, saved, rejected)
        print(f"  {position} {self.domain.name} – {label}: {decision} – zapisano {saved}, odrzucono {rejected}")

    # -- krok 3: wzmianki w tekstach --

    def text_items(self):
        self.skipped_senders = {}
        for table, time_sql, app_column, text_columns, sender_column in TEXT_SOURCES:
            if not table_exists(self.db, table):
                continue
            columns = set(table_columns(self.db, table))
            texts = [c for c in text_columns if c in columns]
            if not texts:
                continue
            artifact = "artifact" if "artifact" in columns else f"'{table}:' || rowid"
            app = app_column if app_column in columns else "NULL"
            sender = sender_column if sender_column in columns else "NULL"
            for row in self.db.execute(
                    f"SELECT {artifact}, {time_sql}, {app}, {sender}, {', '.join(texts)} FROM {table}"):
                if system_sender(row[3]):
                    self.skipped_senders[row[3]] = self.skipped_senders.get(row[3], 0) + 1
                    continue
                parts = [str(v).strip()[:TEXT_ITEM_CHARS] for v in row[4:] if v is not None and str(v).strip()]
                unique = list(dict.fromkeys(parts))
                if unique:
                    text = " | ".join(unique)
                    yield {"artifact": row[0], "time": to_utc(row[1]), "app": row[2], "source": table,
                           "text": text}

    def text_batches(self):
        batch, size = [], 0
        for item in self.text_items():
            if batch and (size + len(item["text"]) > TEXT_BATCH_CHARS or len(batch) >= TEXT_BATCH_ITEMS):
                yield batch
                batch, size = [], 0
            batch.append(item)
            size += len(item["text"])
        if batch:
            yield batch

    def process_artifacts(self):
        """Pozycje z dekoderów plików binarnych (tabela `locations`) – bez modelu, bo to już liczby
        wyciągnięte z pliku. Odsiew: miejsca tylko wyświetlone w Mapach (bez czasu) oraz trafienia
        dekoderów "na ślepo", które leżą daleko od strefy czasowej urządzenia i od innych pozycji."""
        if not table_exists(self.db, "locations"):
            return
        rows = self.db.execute("""SELECT time_utc, latitude, longitude, app, place, source, reliability, artifact
                                  FROM locations WHERE latitude IS NOT NULL AND longitude IS NOT NULL""").fetchall()
        zone = device_zone(self.db)
        blind = [any(d in (r[5] or "") for d in BLIND_DECODERS) for r in rows]
        evidence = [(r[1], r[2]) for r, b in zip(rows, blind)
                    if not b and r[6] in ("fizyczna", "aktywność użytkownika")]
        names = locality_names([(r[1], r[2]) for r in rows])
        if names is None:
            print("  brak pakietu reverse_geocoder – pozycje bez nazwy miejscowości "
                  "(pip install reverse_geocoder)")
        saved, skipped_cache, rejected = 0, 0, []
        for index, (time_utc, lat, lon, app, place, source, reliability, artifact) in enumerate(rows):
            source = source or ""
            locality = names[index] if names else None
            if any(s in source for s in SKIPPED_ARTIFACT_SOURCES):
                skipped_cache += 1
                continue
            if reliability == "szum dekodera":
                rejected.append({"artifact": artifact, "lat": round(lat, 5), "lon": round(lon, 5),
                                 "why": "oznaczone przez ekstrakcję jako szum dekodera"})
                continue
            latitude, longitude = clean_coordinates(lat, lon)
            if latitude is None:
                rejected.append({"artifact": artifact, "why": "niepoprawne współrzędne"})
                continue
            note = ""
            if blind[index]:
                plausible, why = plausible_point(latitude, longitude, zone, evidence)
                if not plausible:
                    rejected.append({"artifact": artifact, "lat": round(latitude, 5), "lon": round(longitude, 5),
                                     "locality": locality, "why": why})
                    continue
                note = f"; {why}"
            label = None if blind[index] else clean_label(place)
            row = {"time": time_utc, "latitude": latitude, "longitude": longitude, "accuracy_m": None,
                   "place": label or locality, "address": locality if label else None, "network": None}
            reason = source + (f"; najbliższa miejscowość: {locality}" if locality else "") + note
            if self.save(row, time_utc, source[:60], ARTIFACT_RELIABILITY.get(reliability, "niska"), reason,
                         None, "artefakt", app, "locations", artifact, model=ARTIFACT_MODEL):
                saved += 1
        self.decide("artefakt", "locations", None, "zapisano" if saved else "brak pozycji",
                    f"pozycje z dekoderów plików binarnych; pominięte miejsca tylko wyświetlone w Mapach: "
                    f"{skipped_cache}; odrzucone trafienia dekoderów: {len(rejected)}",
                    {"device_zone": zone, "rejected": rejected}, saved, skipped_cache + len(rejected),
                    model=ARTIFACT_MODEL)
        print(f"  artefakty: zapisano {saved}, pominięto {skipped_cache} (place cache Map), "
              f"odrzucono {len(rejected)} (fałszywe trafienia dekodera)")

    def process_texts(self):
        roles = dict(self.domain.mention_roles)
        schema = {"type": "object", "required": ["mentions"], "properties": {"mentions": {
            "type": "array", "items": {"type": "object",
                                       "required": ["id", "quote", "value", "role", "category", "reason"],
                                       "properties": {
                                           "id": {"type": "integer"}, "quote": {"type": "string"},
                                           "value": {"type": "string"},
                                           "role": {"type": "string", "enum": list(roles)},
                                           "category": {"type": "string", "maxLength": 60},
                                           "reason": {"type": "string", "maxLength": 120}}}}}}
        totals = [0, 0]
        role_list = "\n".join(f"- {role}" for role in roles)
        batches = list(self.text_batches())
        if self.skipped_senders:
            self.decide("tekst", "nadawcy systemowi", None, "pominięte",
                        "wiadomości od nadawców bez numeru (operator, alerty, reklamy) nie trafiają do modelu",
                        self.skipped_senders, 0, sum(self.skipped_senders.values()))
            print(f"  pominięto wiadomości od nadawców systemowych: {self.skipped_senders}")
        prompts = []
        for batch in batches:
            listing = "\n".join(f"[{i}] ({item['source']}) {item['text']}" for i, item in enumerate(batch, 1))
            prompts.append(f"Przeczytaj teksty z telefonu i wypisz {self.domain.mention_goal}.\n"
                      "Każda wartość to osobna wzmianka: dwa miejsca lub dwie osoby w jednym zdaniu "
                      "to dwie pozycje na liście, nigdy jedna wartość z przecinkiem.\n"
                      "quote: krótki dosłowny fragment tekstu z tą wzmianką (jedno zdanie, skopiuj bez zmian);\n"
                      f"value: {self.domain.mention_value};\n"
                      f"role: jedna z ról:\n{role_list}\n"
                      "category: krótko, czego dotyczy wzmianka; reason: jedno krótkie zdanie.\n"
                      "Pomiń teksty bez takich wzmianek, reklamy, spam, kody weryfikacyjne i stopki.\n\n"
                      f"{listing}")
        answers = parallel_ask(self.llm, [(self.system, p, schema) for p in prompts], self.workers)
        for number, (batch, answer) in enumerate(zip(batches, answers), 1):
            if isinstance(answer, RuntimeError):
                self.decide("tekst", f"partia {number}", None, "błąd", str(answer))
                print(f"  teksty, partia {number}/{len(batches)}: BŁĄD {answer}")
                continue
            mentions = answer.get("mentions", [])
            saved, rejected = 0, []
            expanded = []
            for mention in mentions:
                value = str(mention.get("value") or "")
                # "Łuk Triumfalny, Grande Arche" -> dwie wzmianki, o ile żadna część nie wygląda na adres
                parts = [p.strip() for p in re.split(r",|\s+i\s+|\s+oraz\s+", value) if p.strip()]
                if len(parts) > 1 and not re.search(r"\d", value):
                    expanded += [{**mention, "value": part} for part in parts]
                else:
                    expanded.append(mention)
            for mention in expanded:
                index = mention.get("id")
                item = batch[index - 1] if isinstance(index, int) and 1 <= index <= len(batch) else None
                quote, value = str(mention.get("quote") or ""), str(mention.get("value") or "")
                role = mention.get("role")
                # Mniejszy model często parafrazuje cytat (np. tłumaczy go), więc dowodem jest wartość:
                # musi występować w tekście źródłowym, a jako cytat zapisywane jest zdanie ze źródła.
                # Model bywa, że podaje zły numer tekstu (np. numeruje zdania), więc gdy wartości nie ma
                # we wskazanym tekście, szukamy jej w pozostałych tekstach tej samej partii.
                sentence = None
                if item is not None and normalized(quote) and normalized(quote) in normalized(item["text"]) \
                        and value_grounded(value, quote):
                    sentence = quote
                else:
                    for candidate in ([item] if item is not None else []) + [i for i in batch if i is not item]:
                        sentence = source_sentence(candidate["text"], value)
                        if sentence:
                            item = candidate
                            break
                if not value.strip():
                    why = "pusta wartość"
                elif sentence is None:
                    why = "wartości nie ma w tekście źródłowym"
                elif self.domain.mention_reject and re.search(self.domain.mention_reject, value.strip()):
                    why = "wartość nie należy do dziedziny (np. czas zamiast miejsca, rola zamiast osoby)"
                elif self.domain.mention_require and not (
                        re.search(self.domain.mention_require, value.strip())
                        or (self.domain.mention_allow and re.search(self.domain.mention_allow, value.strip()))):
                    why = "brak nazwy własnej ani numeru – wartość ogólna"
                elif role not in roles:
                    why = "nieznana rola"
                elif roles[role] is None:
                    why = f"szum: {role}"
                else:
                    row = mention_row(self.domain, value)
                    if row is None:
                        why = "niepoprawna wartość"
                    elif not self.save(row, item["time"], mention.get("category"), roles[role],
                                       f"{role}: {mention.get('reason')}", sentence, "tekst", item["app"],
                                       item["source"], item["artifact"]):
                        why = "duplikat"
                    else:
                        saved += 1
                        continue
                rejected.append({"value": value, "role": role, "quote": quote, "why": why})
            self.decide("tekst", f"partia {number}", None, "zapisano" if saved else "brak wzmianek",
                        f"{len(batch)} tekstów", {"artifacts": [i["artifact"] for i in batch],
                                                  "rejected": rejected}, saved, len(rejected))
            self.db.commit()
            totals[0] += saved
            totals[1] += len(rejected)
            reasons = ", ".join(sorted({r["why"] for r in rejected})) or "-"
            print(f"  teksty, partia {number}: zapisano {saved}, odrzucono {len(rejected)} ({reasons})")
        return totals


def token_batches(items, render, max_items, max_tokens):
    """Partie o ograniczonej liczbie elementów i tokenów – żeby prompt zawsze mieścił się w oknie."""
    batches, current, size = [], [], 0
    for item in items:
        tokens = estimate_tokens(render(item))
        if current and (len(current) >= max_items or size + tokens > max_tokens):
            batches.append(current)
            current, size = [], 0
        current.append(item)
        size += tokens
    if current:
        batches.append(current)
    return batches


def structure_groups(tables):
    """Tabele tej samej aplikacji o identycznych kolumnach (np. ~130 tabel baterii Samsunga
    nazwanych numerami UID) model ocenia raz, a werdykt dotyczy całej grupy."""
    groups = {}
    for table in tables:
        groups.setdefault((table["app"], table["columns"], table["kind"]), []).append(table)
    return list(groups.values())


def parallel_ask(llm, calls, workers=1):
    """Wysyła zapytania (system, prompt, schema) w `workers` wątkach i zwraca odpowiedzi w kolejności
    zapytań, w miarę jak spływają (błąd = obiekt RuntimeError). Zapis do bazy zostaje w wątku
    głównym, więc wynik nie zależy od liczby wątków. Ollama musi mieć tyle slotów
    (OLLAMA_NUM_PARALLEL), inaczej zapytania i tak czekają w kolejce."""
    def one(call):
        try:
            return llm.ask(*call)
        except RuntimeError as error:
            return error
    if workers <= 1:
        for call in calls:
            yield one(call)
        return
    with ThreadPoolExecutor(workers) as pool:
        yield from pool.map(one, calls)


def joint_system(rules, agents):
    goals = "\n".join(f"- {agent.domain.name}: {agent.domain.goal}" for agent in agents)
    return f"{rules}\n\nSzukasz jednocześnie danych z kilku dziedzin:\n{goals}"


def inspect_joint(llm, rules, agents, table, records):
    """Jedno zapytanie ocenia tabelę dla wszystkich dziedzin, dla których jest kandydatem
    (np. kontakty z adresami są kandydatem i dla lokalizacji, i dla osób)."""
    key_value = table["kind"].startswith("key-value")
    keywords = tuple(k for agent in agents for k in agent.domain.keywords)
    domains = "\n".join(
        f"- {agent.domain.name} – pola: " + "; ".join(f"{f.name} ({f.description})" for f in agent.domain.fields)
        for agent in agents)
    prompt = (
        f"Tabela: {table['app'] or 'system'} / {os.path.basename(table['db_file'])} / "
        f"{table['original_table']}\nLiczba rekordów: {table['records']}\n"
        f"Rodzaj: {table['kind']}; zakres czasu: {table['oldest_utc'] or '?'} – {table['newest_utc'] or '?'}\n"
        f"{'Pary klucz = wartość' if key_value else 'Kolumny: ' + table['columns']}\n\n"
        f"{'Zawartość' if key_value else 'Przykładowe rekordy'}:\n{render_sample(keywords, records, key_value)}\n\n"
        "Oceń tabelę osobno dla każdej dziedziny. decision: \"zapisz\", jeśli tabela zawiera dane tej "
        "dziedziny dotyczące użytkownika lub urządzenia, inaczej \"szum\". reason: jedno krótkie zdanie. "
        "category: krótko rodzaj danych, np. \"lokalizacja udostępniona w czacie\". mapping: dla każdego "
        f"pola dokładna nazwa {'klucza' if key_value else 'kolumny'}, z której należy je odczytać, albo pusty napis.\n"
        f"Dziedziny:\n{domains}")
    names = [agent.domain.name for agent in agents]
    schema = {"type": "object", "required": names,
              "properties": {agent.domain.name: agent.inspect_schema() for agent in agents}}
    system = joint_system(rules, agents)
    # Szerokie tabele (setki kolumn, długie wartości) mogą dać prompt dłuższy niż okno – wtedy mniej przykładów.
    for count in (3, 1):
        if estimate_tokens(system) + estimate_tokens(prompt) + 1100 <= getattr(llm, "num_ctx", AGENT_NUM_CTX):
            break
        prompt = prompt.replace(render_sample(keywords, records, key_value),
                                render_sample(keywords, records[:count] if not key_value else records, key_value)[:3000])
    answer = llm.ask(system, prompt, schema)
    available = set(records[0][1]) if key_value else {c.strip() for c in table["columns"].split(",")}
    return {agent.domain.name: agent.clean_answer(answer.get(agent.domain.name), available) for agent in agents}


def process_candidates(db, llm, rules, agents, candidates, max_tables=None, workers=1):
    """Krok 2 dla wszystkich agentów: każda tabela jest oceniana raz, nawet jeśli jest kandydatem
    dla kilku dziedzin. Ta sama aplikacja i te same kolumny = ta sama decyzja. Najpierw odsiew
    i lista unikalnych zapytań, potem zapytania (równolegle), potem zapis w kolejności tabel."""
    by_name = {agent.domain.name: agent for agent in agents}
    order, wanted = [], {}
    for name, found in candidates.items():
        for table, why in found:
            if table["copy_table"] not in wanted:
                order.append(table)
                wanted[table["copy_table"]] = {}
            wanted[table["copy_table"]][name] = why
    if max_tables:
        order = order[:max_tables]

    plan, jobs, skipped = [], {}, 0
    for table in order:
        domains = wanted[table["copy_table"]]
        records = load_records(db, table["copy_table"], table["kind"])
        if not records:
            for name in domains:
                by_name[name].decide("tabela", table["copy_table"], table["app"], "pusta",
                                     "brak rekordów do analizy")
            continue
        active = []
        for name in domains:
            agent = by_name[name]
            if agent.has_domain_values(records):
                active.append(agent)
            else:
                skipped += 1
                agent.decide("tabela", table["copy_table"], table["app"], "szum (puste wartości)",
                             "wszystkie wartości w kolumnach dziedziny są puste, zerowe lub zastępcze – "
                             "tabela odrzucona bez pytania modelu",
                             {"selected_by": domains[name], "columns": agent.domain_columns(list(records[0][1]))},
                             0, len(records))
        if active:
            signature = (table["app"], table["columns"], table["kind"], tuple(a.domain.name for a in active))
            jobs.setdefault(signature, (table, records, active))
            plan.append((table, signature, active))
    print(f"  odsiew pustych wartości: {skipped} ocen bez modelu; zapytań do modelu: {len(jobs)}")

    def ask(job):
        table, records, active = job
        try:
            return inspect_joint(llm, rules, active, table, records)
        except RuntimeError as error:
            return error
    signatures = list(jobs)
    with ThreadPoolExecutor(max(1, workers)) as pool:
        futures = {sig: pool.submit(ask, jobs[sig]) for sig in signatures}
        for number, (table, signature, active) in enumerate(plan, 1):
            position = f"[{number}/{len(plan)}]"
            answers = futures[signature].result()
            if isinstance(answers, RuntimeError):
                for agent in active:
                    agent.decide("tabela", table["copy_table"], table["app"], "błąd", str(answers))
                print(f"  {position} {table['app'] or 'system'} / {table['original_table']}: BŁĄD {answers}")
                continue
            records = load_records(db, table["copy_table"], table["kind"])
            for agent in active:
                agent.apply_answer(table, records, answers[agent.domain.name], wanted[table["copy_table"]][agent.domain.name],
                                   position)
            db.commit()


def select_shared(llm, agents, rules, tables, workers=1):
    """Krok 1 dla wszystkich agentów naraz: jedno zapytanie daje werdykt dla każdej dziedziny,
    zamiast osobnego przejścia katalogu przez każdego agenta."""
    groups = structure_groups(tables)
    names = [agent.domain.name for agent in agents]
    # Osobny, wymagany klucz t1..tN dla każdej grupy: przy liście "kandydatów" model wpisywał na nią
    # tabele, które sam uznawał za niezwiązane, a przy tablicy werdyktów zwracał pustą tablicę.
    verdict = {"type": "object", "required": [*names, "why"], "properties": {
        **{name: {"type": "boolean"} for name in names}, "why": {"type": "string", "maxLength": 80}}}
    system = joint_system(rules, agents)
    chosen = {name: {} for name in names}
    batches = token_batches(groups, lambda g: f"{g[0]['app']} / {g[0]['db_file']} / {g[0]['original_table']}: "
                                              f"{g[0]['columns'][:250]}", TRIAGE_BATCH, TRIAGE_TOKENS)
    print(f"  katalog: {len(tables)} tabel, {len(groups)} unikalnych struktur, {len(batches)} partii")
    calls = []
    for batch in batches:
        schema = {"type": "object", "required": [f"t{i}" for i in range(1, len(batch) + 1)],
                  "properties": {f"t{i}": verdict for i in range(1, len(batch) + 1)}}
        listing = "\n".join(
            f"t{i}. {g[0]['app'] or 'system'} / {os.path.basename(g[0]['db_file'])} / {g[0]['original_table']} "
            f"({g[0]['records']} rek.{f', +{len(g) - 1} tabel o tej samej strukturze' if len(g) > 1 else ''}): "
            f"{g[0]['columns'][:250]}" for i, g in enumerate(batch, 1))
        prompt = ("Poniżej katalog tabel z telefonu (aplikacja / plik / tabela: kolumny).\n"
                  f"Dla każdej tabeli ustaw każdą z dziedzin ({', '.join(names)}) na true tylko wtedy, gdy "
                  "nazwa tabeli lub kolumn wprost wskazuje, że tabela zawiera dane tej dziedziny. false dla "
                  "tabel konfiguracji, statystyk, pamięci podręcznej, logów, synchronizacji, eksperymentów, "
                  "słowników i wszystkich, w których temat pojawia się tylko pośrednio.\n"
                  "why: najwyżej 6 słów i tylko wtedy, gdy któraś dziedzina ma true; inaczej pusty napis.\n\n"
                  f"{listing}")
        calls.append((system, prompt, schema))
    for number, (batch, answer) in enumerate(zip(batches, parallel_ask(llm, calls, workers)), 1):
        if isinstance(answer, RuntimeError):
            print(f"  selekcja {number}/{len(batches)}: BŁĄD {answer} – zostają tylko słowa kluczowe")
            answer = {}
        for i, group in enumerate(batch, 1):
            verdicts = answer.get(f"t{i}") if isinstance(answer.get(f"t{i}"), dict) else {}
            for agent in agents:
                name = agent.domain.name
                for table in group:
                    if verdicts.get(name) is True:
                        chosen[name][table["copy_table"]] = (table, f"model: {verdicts.get('why', '')}")
                    elif agent.keyword_hit(table):
                        chosen[name][table["copy_table"]] = (table, "słowa kluczowe w nazwach kolumn")
                    else:
                        agent.decide("selekcja", table["copy_table"], table["app"], "pominięta",
                                     "ani model, ani słowa kluczowe nie wskazały związku z dziedziną")
        print(f"  selekcja {number}/{len(batches)}: kandydaci – "
              + ", ".join(f"{name} {len(found)}" for name, found in chosen.items()))
    return {name: list(found.values()) for name, found in chosen.items()}


def run_agents(database_path, names=tuple(DOMAINS), model=BIELIK_MODEL, endpoint="http://127.0.0.1:11434",
               max_tables=None, use_tables=True, use_texts=True, num_gpu=OLLAMA_NUM_GPU, workers=OLLAMA_WORKERS):
    unknown = [n for n in names if n not in DOMAINS]
    if unknown:
        raise ValueError(f"nieznani agenci: {', '.join(unknown)}; dostępni: {', '.join(DOMAINS)}")
    with open(RULES_PATH, encoding="utf-8") as f:
        rules = f.read().strip()
    llm = OllamaJSON(model, endpoint, num_gpu=num_gpu)
    db = sqlite3.connect(database_path, timeout=30)
    try:
        agents = [DomainAgent(db, llm, DOMAINS[name], rules, max_tables, workers) for name in names]
        for agent in agents:
            agent.prepare_tables(use_tables, use_texts)
        timings = []
        if use_tables and table_exists(db, "table_catalog"):
            print(f"\nSelekcja tabel dla agentów: {', '.join(names)}")
            started = time.monotonic()
            candidates = select_shared(llm, agents, rules, agents[0].catalog(), workers)
            timings.append(("selekcja", time.monotonic() - started))
            print(f"\nAnaliza kandydatów: " + ", ".join(f"{n} {len(c)}" for n, c in candidates.items()))
            started = time.monotonic()
            process_candidates(db, llm, rules, agents, candidates, max_tables, workers)
            timings.append(("analiza tabel", time.monotonic() - started))
            for agent in agents:
                if agent.domain.artifacts:
                    print(f"\nAgent: {agent.domain.name} – artefakty z dekoderów plików binarnych")
                    agent.process_artifacts()
        if use_texts:
            for agent in agents:
                print(f"\nAgent: {agent.domain.name} – wzmianki w tekstach")
                started = time.monotonic()
                agent.process_texts()
                timings.append((f"teksty – {agent.domain.name}", time.monotonic() - started))
        print("\nCzas etapów:")
        for stage, seconds in timings:
            print(f"  {stage:30} {seconds / 60:6.1f} min")
        print()
        for agent in agents:
            count = db.execute(f"SELECT COUNT(*) FROM {agent.domain.table}").fetchone()[0]
            print(f"  {agent.domain.table}: {count} rekordów")
    finally:
        db.commit()
        db.close()


def run_artifacts_only(database_path, names=tuple(DOMAINS)):
    """Przelicza tylko etap artefaktów (bez modelu), np. po doinstalowaniu reverse_geocoder.
    Pozostałe wyniki agentów zostają."""
    db = sqlite3.connect(database_path, timeout=30)
    try:
        for name in names:
            domain = DOMAINS[name]
            if not domain.artifacts:
                continue
            agent = DomainAgent(db, OllamaJSON(), domain, "")  # model nie jest wywoływany
            if not table_exists(db, domain.table):
                agent.prepare_tables()
            db.execute(f"DELETE FROM {domain.table} WHERE found_by = 'artefakt'")
            db.execute("DELETE FROM agent_decisions WHERE domain = ? AND stage = 'artefakt'", (name,))
            columns = ["time_utc"] + [f.name for f in domain.output_fields]
            for row in db.execute(f"SELECT {', '.join(columns)} FROM {domain.table}"):
                agent.seen.add(agent.row_key(row[0], row[1:]))
            print(f"\nAgent: {name} – artefakty z dekoderów plików binarnych")
            agent.process_artifacts()
            db.commit()
    finally:
        db.close()


def gpu_layers(value):
    """Argument --num-gpu: liczba warstw albo 'auto' (Ollama sama dzieli model między GPU i CPU)."""
    return None if str(value).lower() == "auto" else int(value)


def main():
    from translation import newest_db
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("db", nargs="?", help="data.db runu (domyślnie: najnowszy wynik)")
    parser.add_argument("--agents", default=",".join(DOMAINS),
                        help=f"lista agentów oddzielona przecinkami (dostępni: {', '.join(DOMAINS)})")
    parser.add_argument("--model", default=BIELIK_MODEL, help="model w Ollama")
    parser.add_argument("--ollama", default="http://127.0.0.1:11434", help="adres API Ollamy")
    parser.add_argument("--max-tables", type=int, help="analizuj najwyżej N kandydatów (do testów)")
    parser.add_argument("--skip-tables", action="store_true", help="pomija przegląd tabel aplikacji")
    parser.add_argument("--skip-texts", action="store_true", help="pomija wyszukiwanie wzmianek w tekstach")
    parser.add_argument("--num-gpu", type=gpu_layers, default=OLLAMA_NUM_GPU,
                        help="warstwy modelu na GPU (domyślnie %(default)s = wszystkie; 'auto' = Ollama decyduje)")
    parser.add_argument("--artifacts-only", action="store_true",
                        help="przelicz tylko pozycje z dekoderów plików binarnych (bez modelu)")
    parser.add_argument("--workers", type=int, default=OLLAMA_WORKERS,
                        help="równoległe zapytania do modelu; wymaga OLLAMA_NUM_PARALLEL >= workers")
    args = parser.parse_args()
    database_path = args.db or newest_db(RESULTS_DIR, EXTRACTION_DIR)
    if not database_path or not os.path.exists(database_path):
        parser.error("nie znaleziono data.db - uruchom najpierw collect_extracted_data.py")
    names = [n.strip() for n in args.agents.split(",") if n.strip()]
    if args.artifacts_only:
        run_artifacts_only(database_path, names)
        print(f"\nWyniki agentów zapisano w {database_path}")
        return
    try:
        run_agents(database_path, names, args.model, args.ollama, args.max_tables,
                   not args.skip_tables, not args.skip_texts, args.num_gpu, args.workers)
    except ValueError as error:
        parser.error(str(error))
    print(f"\nWyniki agentów zapisano w {database_path}")


if __name__ == "__main__":
    main()
