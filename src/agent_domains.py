from agent_fields import Domain, Field
from enums import Reliability

LOCATIONS = Domain(
    name="lokalizacje",
    unified_domain="miejsca",
    goal=("danych o położeniu użytkownika lub urządzenia: współrzędnych GPS, nazw odwiedzanych, zapisanych "
          "lub wyszukiwanych miejsc, adresów, a także sieci Wi-Fi i stacji bazowych wskazujących miejsce"),
    fields=(
        Field("time", "time", "czas, w którym urządzenie było w miejscu albo miejsce zostało zapisane"),
        Field("latitude", "latitude", "szerokość geograficzna", column="latitude"),
        Field("longitude", "longitude", "długość geograficzna", column="longitude"),
        Field("accuracy_m", "number", "dokładność pozycji w metrach", column="dokladnosc_m"),
        Field("place", "label", "nazwa miejsca", column="nazwa"),
        Field("address", "label", "adres", column="adres"),
        Field("network", "text", "SSID lub BSSID sieci Wi-Fi albo identyfikator komórki sieci", column="siec"),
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
        ("użytkownik jest lub był w tym miejscu", Reliability.MEDIUM),
        ("plan, spotkanie lub cel podróży użytkownika", Reliability.LOW),
        ("miejsce związane z inną osobą (rozmówcą, rodziną)", Reliability.LOW),
        ("ogólna wzmianka (wiadomości, temat rozmowy, reklama)", None),
    ),
    mention_value="wyłącznie nazwa miejsca, adres lub współrzędne – nie czas, nie termin, nie osoba",
    mention_reject=(r"(?i)^(w\s+|we\s+|o\s+|na\s+)?(poniedziałek|wtorek|środ|czwart|piąt|sobot|niedziel|weekend|"
                    r"jutro|dziś|dzisiaj|wczoraj|rano|wieczor|wieczór|po\s+pracy|godzin|\d{1,2}[:.]\d{2})"
                    r"|^(miasto|miasta|mieście|dom|domu|praca|pracy|ulica|ulicy|ulice|tam|tu|tutaj|city|home|work|"
                    r"here|there)$"
                    r"|^(to|ta|ten|tej|tym|tę|tego|te|tamt\w+|jakie\w*|jakiś|jakaś|this|that|some)\s"
                    r"|^(restaurac\w+|restaurant|uczelni\w*|university|uniwersytet\w*|szkoł\w+|szkole|school|"
                    r"impre\w+|party|kawiarni\w*|cafe|café|bar|sklep\w*|shop|store|miejsc\w*|place|location|"
                    r"lokal\w*|mieszkani\w*|apartment|hotel\w*|przyjaci\w+|znajom\w+|friend\w*)$"),
    mention_require=r"[A-ZĄĆĘŁŃÓŚŹŻ]|\d",
    mention_allow=r"(?i)^(siłowni\w*|siłownię|gym)$",
    artifacts=True,
    verify_label="miejsca związane z użytkownikiem (pozycje, wizyty, miejsca zapisane lub wyszukane przez niego)",
    verify=("Czy rekordy to miejsca, w których był użytkownik lub urządzenie, albo miejsca przez niego zapisane lub "
            "wyszukane, a nie słownik nazw geograficznych, lista miast lub krajów wbudowana w aplikację?"),
)

PEOPLE = Domain(
    name="osoby",
    goal=("danych identyfikujących osoby, z którymi kontaktował się użytkownik, oraz konta samego "
          "użytkownika: imion i nazwisk, numerów telefonów, adresów e-mail, nazw w komunikatorach"),
    fields=(
        Field("time", "time", "czas kontaktu albo utworzenia wpisu"),
        Field("name", "label", "imię, nazwisko lub nazwa wyświetlana osoby", column="nazwa"),
        Field("phone", "phone", "numer telefonu", column="telefon"),
        Field("email", "email", "adres e-mail", column="email"),
        Field("handle", "handle", "login, nazwa użytkownika albo identyfikator w komunikatorze (np. JID)", column="login"),
    ),
    required_any=(("name",), ("phone",), ("email",), ("handle",)),
    hard_groups=(("phone",), ("email",)),
    keywords=("phone", "email", "mail", "jid", "contact", "displayname", "sender", "recipient",
              "participant", "nick", "nickname", "username"),
    strong_keywords=("email", "jid", "displayname", "nickname", "username", "phonenumber"),
    mention_goal="imiona, nazwiska, pseudonimy, numery telefonów i adresy e-mail osób",
    mention_field="name",
    mention_roles=(
        ("rozmówca lub kontakt użytkownika", Reliability.MEDIUM),
        ("osoba wspomniana w rozmowie", Reliability.LOW),
        ("ogólna wzmianka (osoba publiczna, reklama, stopka)", None),
    ),
    mention_value="imię, nazwisko, pseudonim, numer telefonu lub e-mail – nie sama rola, zawód ani relacja",
    mention_reject=(r"(?i)^(pan|pani|profesor\w*|doktor\w*|szef\w*|mama|mamcia|tata|córeczk\w*|syn\w*|"
                    r"brat\w*|siostr\w*|kolega|koleżank\w*|chłopak\w*|dziewczyn\w*|mała|mały|kochanie|ex|były|była|"
                    r"friend|mom|dad|boyfriend|girlfriend)$"),
    verify_label="osoby lub konta związane z użytkownikiem (kontakty, rozmówcy, jego konta)",
    verify=("Czy rekordy to osoby, z którymi kontaktował się użytkownik, albo jego własne konta, a nie słownik nazw, "
            "lista przykładowa, adresy serwisowe ani dane wbudowane w aplikację?"),
)


ACCOUNTS = Domain(
    name="konta",
    goal="kont użytkownika w aplikacjach i usługach: loginów, adresów kont, nazw profilu i rodzaju usługi",
    fields=(
        Field("time", "time", "czas utworzenia konta albo ostatniego logowania"),
        Field("login", "handle", "login, adres konta albo identyfikator użytkownika", column="login"),
        Field("service", "short", "usługa lub rodzaj konta, np. com.google, WhatsApp, Samsung Account", column="usluga"),
        Field("name", "label", "nazwa wyświetlana właściciela konta", column="nazwa"),
    ),
    required_any=(("login",),),
    hard_groups=(),
    verify_label="konta użytkownika w usługach (login lub adres konta)",
    verify=("Czy rekordy to konta, na które użytkownik telefonu jest zalogowany albo które założył (login lub adres "
            "konta w usłudze), a nie lista zakupionych aplikacji, klucze, certyfikaty, tokeny ani kontakty innych osób?"),
    keywords=("account", "accounts", "login", "username", "user", "signin", "auth", "profile", "owner"),
    strong_keywords=("account", "accounts", "username", "login", "signin"),
)

MESSAGES = Domain(
    name="wiadomosci",
    goal=("wiadomości wysłanych i odebranych przez użytkownika: SMS, MMS, czaty komunikatorów, e-maile, "
          "komentarze – z treścią, rozmówcą, kierunkiem i czasem"),
    fields=(
        Field("time", "time", "czas wysłania lub odebrania wiadomości"),
        Field("direction", "code", "kierunek: przychodząca/wychodząca albo kolumna to rozróżniająca (np. type, from_me)", column="kierunek"),
        Field("contact", "handle", "numer, login lub identyfikator rozmówcy albo wątku", column="kontakt"),
        Field("contact_name", "label", "nazwa rozmówcy", column="nazwa_kontaktu"),
        Field("body", "body", "treść wiadomości napisana przez człowieka", column="tresc"),
        Field("attachment", "path", "nazwa lub ścieżka załącznika", column="zalacznik"),
    ),
    required_any=(("time", "body"), ("time", "attachment")),
    hard_groups=(),
    verify_label="wiadomości między ludźmi (SMS, czat, e-mail)",
    verify=("Czy każdy rekord to pojedyncza wiadomość wysłana lub odebrana przez człowieka (z treścią albo załącznikiem), "
            "a nie lista kontaktów, wątków lub identyfikatorów, indeks wyszukiwania, szablon ani powiadomienie systemowe?"),
    keywords=("message", "messages", "msg", "body", "text", "sms", "mms", "chat", "conversation", "thread",
              "snippet", "mail", "comment", "content"),
    strong_keywords=("message", "messages", "msg", "sms", "mms", "body", "chat"),
    sender_fields=("contact",),
)

CALLS = Domain(
    name="polaczenia",
    goal="połączeń głosowych i wideo: numeru lub rozmówcy, kierunku, czasu i długości rozmowy",
    fields=(
        Field("time", "time", "czas rozpoczęcia połączenia"),
        Field("direction", "code", "kierunek lub typ: przychodzące/wychodzące/nieodebrane albo kolumna z kodem typu", column="kierunek"),
        Field("number", "phone", "numer telefonu rozmówcy", column="numer"),
        Field("contact", "handle", "login lub identyfikator rozmówcy w komunikatorze, gdy brak numeru"),
        Field("contact_name", "label", "nazwa rozmówcy", column="nazwa_kontaktu"),
        Field("duration_s", "duration", "długość połączenia w sekundach", column="czas_s"),
    ),
    required_any=(("time", "number"), ("time", "contact")),
    hard_groups=(),
    verify_label="rejestr połączeń głosowych lub wideo",
    verify=("Czy każdy rekord to pojedyncze połączenie głosowe lub wideo z rozmówcą, a nie wiadomość, kontakt z książki "
            "adresowej, ustawienie ani lista blokowanych numerów?"),
    keywords=("call", "calls", "calllog", "duration", "number", "voip", "dial", "caller", "missed"),
    strong_keywords=("call", "calls", "calllog", "duration", "caller"),
    sender_fields=("number", "contact"),
)

BROWSING = Domain(
    name="przegladanie",
    goal=("aktywności użytkownika w internecie: odwiedzonych stron, wpisanych adresów, wyszukiwanych fraz, "
          "zakładek i pobrań"),
    fields=(
        Field("time", "time", "czas odwiedzin lub wyszukiwania"),
        Field("url", "url", "adres odwiedzonej strony (http/https)", column="url"),
        Field("title", "short", "tytuł strony", column="tytul"),
        Field("search_term", "short", "fraza wpisana przez użytkownika w wyszukiwarkę", column="fraza"),
    ),
    required_any=(("url",), ("search_term",)),
    hard_groups=(),
    verify_label="strony odwiedzone przez użytkownika lub frazy przez niego wpisane",
    verify=("Czy rekordy to strony faktycznie odwiedzone, zapisane w zakładkach albo frazy wpisane przez użytkownika, "
            "a nie ikony stron, adresy serwerów, raporty techniczne, prognoza pogody, podpowiedzi ani reklamy?"),
    keywords=("url", "uri", "link", "history", "visit", "title", "search", "query", "term", "keyword",
              "bookmark", "download", "typed"),
    strong_keywords=("url", "visit", "history", "search", "query", "bookmark", "typed"),
)

ACTIVITY = Domain(
    name="aktywnosc",
    goal=("aktywności użytkownika w aplikacjach: uruchomień i czasu użycia aplikacji, instalacji, użycia "
          "uprawnień (aparat, mikrofon, lokalizacja), powiadomień i działań wykonanych w aplikacjach"),
    fields=(
        Field("time", "time", "czas zdarzenia lub początku użycia"),
        Field("end_time", "timestamp", "czas końca użycia, jeśli jest", column="koniec_utc"),
        Field("package", "package", "nazwa pakietu aplikacji, np. com.whatsapp", column="pakiet"),
        Field("app_name", "label", "nazwa aplikacji", column="nazwa"),
        Field("event", "short", "rodzaj zdarzenia, np. uruchomienie, instalacja, użycie mikrofonu", column="zdarzenie"),
        Field("details", "long", "szczegóły zdarzenia", column="opis"),
    ),
    required_any=(("time", "package"), ("time", "app_name")),
    hard_groups=(),
    verify_label="zdarzenia użycia aplikacji przez użytkownika w czasie",
    verify=("Czy każdy rekord to zdarzenie z określonym czasem dotyczące działania użytkownika lub aplikacji na tym "
            "telefonie (uruchomienie, użycie, instalacja, użycie uprawnienia lub danych), a nie indeks ustawień, lista "
            "dozwolonych lub znalezionych aplikacji, konfiguracja, eksperyment ani pamięć podręczna?"),
    keywords=("package", "pkg", "app", "usage", "event", "foreground", "launch", "install", "permission",
              "notification", "activity", "used"),
    strong_keywords=("package", "pkg", "usage", "foreground", "permission", "notification"),
)

DEVICE = Domain(
    name="urzadzenie",
    goal=("stanu i otoczenia urządzenia: włączeń i wyłączeń, ładowania, trybu samolotowego, kart SIM, "
          "sparowanych urządzeń Bluetooth, podłączonych sieci i akcesoriów"),
    fields=(
        Field("time", "time", "czas zdarzenia lub sparowania"),
        Field("event", "short", "rodzaj zdarzenia, np. uruchomienie systemu, wymiana SIM, sparowanie", column="zdarzenie"),
        Field("details", "long", "szczegóły zdarzenia", column="opis"),
        Field("device_name", "label", "nazwa urządzenia zewnętrznego (słuchawki, samochód, zegarek)", column="nazwa"),
        Field("mac", "mac", "adres MAC urządzenia Bluetooth lub sieci", column="mac"),
    ),
    required_any=(("time", "event"), ("device_name",), ("mac",)),
    hard_groups=(),
    verify_label="zdarzenia stanu urządzenia albo sparowane urządzenia",
    verify=("Czy rekordy to zdarzenia stanu tego urządzenia (włączenie, ładowanie, karta SIM, tryb samolotowy, połączenie "
            "z siecią) albo urządzenia sparowane z telefonem, a nie konfiguracja, wartości domyślne, statystyki ani dane "
            "diagnostyczne?"),
    keywords=("boot", "battery", "power", "bluetooth", "device", "sim", "iccid", "imsi", "airplane", "screen",
              "charging", "mac", "paired", "shutdown"),
    strong_keywords=("bluetooth", "boot", "paired", "iccid", "imsi", "airplane", "shutdown"),
)

CALENDAR = Domain(
    name="kalendarz",
    goal="wydarzeń w kalendarzu, przypomnień, alarmów, notatek i zadań zapisanych przez użytkownika",
    fields=(
        Field("time", "time", "czas rozpoczęcia wydarzenia albo przypomnienia"),
        Field("end_time", "timestamp", "czas zakończenia", column="koniec_utc"),
        Field("title", "short", "tytuł wydarzenia, notatki lub zadania", column="tytul"),
        Field("location", "short", "miejsce wydarzenia", column="miejsce"),
        Field("description", "long", "opis lub treść notatki", column="opis"),
    ),
    required_any=(("title",), ("description",)),
    hard_groups=(),
    verify_label="wydarzenia, przypomnienia lub notatki użytkownika",
    verify=("Czy rekordy to wydarzenia, przypomnienia, alarmy, zadania lub notatki utworzone przez użytkownika, a nie "
            "kolory, ustawienia, święta, szablony ani wbudowane przykłady?"),
    keywords=("calendar", "event", "events", "title", "dtstart", "reminder", "alarm", "note", "notes", "task",
              "memo", "todo"),
    strong_keywords=("calendar", "dtstart", "reminder", "alarm", "memo", "todo"),
)

MEDIA = Domain(
    name="media",
    goal=("plików multimedialnych i dokumentów użytkownika: zdjęć, nagrań, filmów, pobranych plików – "
          "z nazwą, ścieżką, czasem wykonania i miejscem"),
    fields=(
        Field("time", "time", "czas wykonania lub dodania pliku"),
        Field("name", "path", "nazwa pliku", column="nazwa"),
        Field("path", "path", "ścieżka pliku", column="sciezka"),
        Field("mime_type", "short", "typ pliku, np. image/jpeg", column="typ"),
        Field("size", "number", "rozmiar w bajtach", column="rozmiar"),
        Field("latitude", "latitude", "szerokość geograficzna miejsca wykonania", column="latitude"),
        Field("longitude", "longitude", "długość geograficzna miejsca wykonania", column="longitude"),
    ),
    required_any=(("name",), ("path",)),
    hard_groups=(),
    verify_label="pliki użytkownika (zdjęcia, nagrania, filmy, dokumenty)",
    verify=("Czy rekordy to pliki użytkownika (zdjęcia, nagrania, filmy, dokumenty, pobrane pliki, załączniki), a nie "
            "naklejki, ikony, miniatury, zasoby aplikacji ani pliki systemowe?"),
    keywords=("media", "image", "images", "photo", "video", "picture", "file", "files", "path", "mime",
              "display", "bucket", "dcim", "download"),
    strong_keywords=("mime", "dcim", "photo", "image", "images", "video"),
)

DOMAINS = {domain.name: domain for domain in (LOCATIONS, PEOPLE, ACCOUNTS, MESSAGES, CALLS, BROWSING, ACTIVITY,
                                              DEVICE, CALENDAR, MEDIA)}
