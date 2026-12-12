# Phone Forensics LLM

## 1. Opis projektu

**Temat pracy inżynierskiej:** „System wspomagania analizy śledczej urządzeń mobilnych
z wykorzystaniem modeli językowych w analizie komunikacji i danych geolokalizacyjnych”.

Ekstrakcja telefonu z Androidem to tysiące plików i baz SQLite różnych aplikacji, których
ręczny przegląd zajmuje śledczemu wiele godzin. System odczytuje ekstrakcję systemu plików
(FFS), sprowadza wiadomości, połączenia, kontakty, lokalizacje, zdjęcia i nagrania do jednej
bazy SQLite z czasem w UTC, wzbogaca je o transkrypcje, opisy zdjęć, tekst z obrazów
i tłumaczenia, a następnie udostępnia w przeglądarkowym GUI z czatem, w którym model językowy
Bielik odpowiada na pytania o sprawę na podstawie wpisów znalezionych w bazie i podaje ich
źródła. Wszystkie modele działają lokalnie – dane z telefonów nie opuszczają komputera.

## Spis treści

1. Opis projektu (powyżej)
2. [Najważniejsze funkcje](#2-najważniejsze-funkcje)
3. [Architektura](#3-architektura)
4. [Wymagania](#4-wymagania)
5. [Instalacja od zera (Ubuntu / WSL2)](#5-instalacja-od-zera-ubuntu--wsl2)
6. [Układ katalogów i konfiguracja](#6-układ-katalogów-i-konfiguracja)
7. [Szybki start](#7-szybki-start)
8. [GUI](#8-gui)
9. [Dane](#9-dane)
10. [Ograniczenia i znane problemy](#10-ograniczenia-i-znane-problemy)
11. [Struktura repozytorium](#11-struktura-repozytorium)

Szczegóły agentów LLM, pamięci decyzji i pracy offline: [docs/agenci.md](docs/agenci.md).
Wizualny opis przepływu danych: [docs/phone_forensics.html](docs/phone_forensics.html).

## 2. Najważniejsze funkcje

- **Ekstrakcja do jednej bazy** – kopiuje tabele wszystkich baz SQLite z ekstrakcji
  (ok. 1000 tabel na telefon) i odczytuje z nich adapterami wiadomości (SMS, MMS, WhatsApp),
  połączenia, kontakty, konta, historię przeglądarki, użycie aplikacji, stan urządzenia,
  kalendarz i media. Czasy są zapisywane w UTC.
- **Lokalizacje z plików binarnych** – dekodery buforów i tras Google Maps, EXIF zdjęć,
  metadanych filmów i ostatniej pozycji chipu GPS MediaTek, z oceną wiarygodności każdej pozycji.
- **Drugie, niezależne źródło: ALEAPP** – uruchamiany bez sieci, na ekstrakcji zamontowanej
  tylko do odczytu; dokłada m.in. schowek, reakcje, usunięte i edytowane wiadomości WhatsApp,
  pocztę Gmail i wyszukiwania. Rekordy znalezione przez oba narzędzia są łączone, a zgodność
  zapisywana w osobnej tabeli.
- **Analiza mediów** – opis sceny zdjęcia (BLIP), wykrywanie obiektów (YOLO), tekst na obrazach
  (Tesseract OCR), transkrypcja nagrań głosowych (Whisper), tłumaczenie na polski (Bielik).
- **Wspólne tabele `dane_*`** – jedna tabela na rodzaj danych z kolumną `metoda` (adapter,
  dekoder, ALEAPP, agent, analiza mediów) i kontrolą, że żaden wiersz ani wartość ze źródeł
  nie zginęły.
- **GUI w przeglądarce** – sprawy, telefony z oznaczeniem związku ze sprawą, przegląd rozmów,
  połączeń, osób, lokalizacji, zdjęć i nagrań, skupiska miejsc, tematy rozmów, powiązania
  między telefonami i sieć kontaktów.
- **Czat o sprawie** – Bielik odpowiada na pytania w języku naturalnym (RAG), a kod sprawdza
  każde zdanie odpowiedzi z cytowanym wpisem i usuwa zdania bez pokrycia w danych.
- **Agenci LLM (opcjonalni)** – Bielik sam przegląda wszystkie tabele aplikacji i wyszukuje
  dane, których nie obejmują adaptery (opis: [docs/agenci.md](docs/agenci.md)).

## 3. Architektura

### Przepływ danych

```mermaid
flowchart TD
    A["Ekstrakcja FFS telefonu<br/>(folder Dump albo archiwum)"] --> B["Ekstrakcja<br/>collect_extracted_data.py"]
    A --> C["ALEAPP<br/>aleapp.py (bez sieci, tylko odczyt)"]
    B --> D[("data.db<br/>tabele adapterów, files, table_catalog")]
    C --> D
    D --> E["Zdjęcia: BLIP + YOLO<br/>images.py, OCR: ocr.py"]
    E --> F["Nagrania: Whisper<br/>transcription.py"]
    F --> G["Tłumaczenie: Bielik<br/>translation.py"]
    G -.->|opcjonalnie| H["Agenci LLM<br/>agents.py"]
    G --> I["Wspólne tabele dane_*<br/>unified.py"]
    H -.-> I
    I --> J["GUI + czat<br/>gui/server.py"]
    J <--> K["Ollama: Bielik, bge-m3<br/>127.0.0.1:11434"]
```

`src/pipeline.py` wykonuje te etapy po kolei (`[1/4]` ekstrakcja z ALEAPP, `[2/4]` analiza
obrazów i OCR, `[3/4]` transkrypcja, `[4/4]` tłumaczenie, następnie agenci, jeśli włączeni,
i budowa wspólnych tabel). Każdy etap można też uruchomić osobno (rozdział 7).

### Jak powstaje odpowiedź w czacie

1. Kod rozpoznaje rodzaj pytania (właściciel telefonu, cytat, schowek i usunięte wiadomości,
   groźby, zdjęcia, kontakty, miejsca, wiadomości i połączenia) i wyszukuje pasujące wpisy
   zapytaniem do tabel `dane_*`. Liczby (np. liczbę wiadomości) liczy baza, nie model.
2. Pozostałe pytania obsługuje indeks RAG sprawy (`src/gui/rag.py`): wyszukiwanie po znaczeniu
   (embeddingi bge-m3) i po słowach (SQLite FTS5), połączone metodą Reciprocal Rank Fusion.
3. Bielik dostaje ponumerowane wpisy i pisze odpowiedź; każde zdanie musi wskazać źródło
   i dosłowny cytat (wymuszony format JSON).
4. Kod sprawdza każde zdanie: istnienie cytatu we wpisie, zgodność osób, dat, godzin, numerów
   i autora wiadomości z wpisem, brak przypuszczeń oraz zgodność znaczeniową z wpisem
   (podobieństwo embeddingów). Zdania odrzucone wracają do Bielika z opisem błędu do poprawy;
   te, które dalej się nie zgadzają, są usuwane.
5. Pod odpowiedzią GUI pokazuje źródła, wpisy, których Bielik nie opisał, i wszystkie znalezione
   wpisy – dosłownie z bazy.

Pytania o przebieg rozmowy dwóch osób („O czym X rozmawiał z Y?”) Bielik streszcza, czytając
całą rozmowę partiami. Reguły odpowiedzi dla modelu są w `prompts/case_chat.md`.

### Rola modułów w `src/`

| Moduł | Rola |
|---|---|
| `pipeline.py` | Uruchamia wszystkie etapy przetwarzania jednego telefonu. |
| `collect_extracted_data.py` | Ekstrakcja: kopiuje bazy SQLite i katalog plików do `data.db`, uruchamia adaptery i dekodery, eksportuje zdjęcia i nagrania do `Photos/` i `Voices/`. |
| `adapters.py` | Stałe konfiguracyjne (modele, ścieżki, progi) i definicje adapterów SQL dla aplikacji. |
| `file_artifacts.py` | Dekodery plików binarnych: bufory i trasy Google Maps (protobuf), EXIF, pozycja GPS MediaTek, logi IMS. |
| `file_times.py` | Wykrywa i poprawia czasy plików przesunięte o godzinę letnią przy rozpakowaniu archiwum. |
| `geo.py` | Odległości, strefa czasowa telefonu, ocena wiarygodności trafień dekodera GPS. |
| `timeutil.py` | Zamiana znaczników czasu (Unix, WebKit) na UTC. |
| `contact_names.py` | Normalizacja numerów, mapowanie identyfikatorów WhatsApp LID na numery, nazwy kontaktów. |
| `databases.py` | Funkcje pomocnicze SQLite. |
| `aleapp.py` | Uruchamia ALEAPP w izolacji (`unshare`) i importuje wybrane tabele raportu do `data.db`. |
| `images.py` | Opis zdjęć (BLIP) i wykrywanie obiektów (YOLO). |
| `ocr.py` | Tekst na obrazach (Tesseract, język polski i angielski). |
| `transcription.py` | Transkrypcja nagrań głosowych (faster-whisper). |
| `translation.py` | Tłumaczenie wiadomości, transkrypcji i opisów zdjęć na polski (Bielik) z kontrolą jakości przekładu. |
| `unified.py` | Buduje wspólne tabele `dane_*`, łączy rekordy z różnych źródeł, oznacza duplikaty i kontroluje kompletność. |
| `agents.py`, `agent_domains.py`, `agent_fields.py`, `content_profile.py`, `agent_memory.py`, `agent_clusters.py`, `agent_coverage.py` | Agenci LLM (opcjonalni) – opis w [docs/agenci.md](docs/agenci.md). |
| `ollama_env.py` | Szacowanie długości promptu, wykrywanie obcięcia kontekstu, obsługa `OLLAMA_NUM_PARALLEL`. |
| `offline_mode.py` | Ustawia zmienne środowiskowe wyłączające połączenia sieciowe bibliotek. |
| `gui_app.py` | Punkt wejścia GUI. |
| `gui/server.py` | Serwer HTTP (biblioteka standardowa Pythona) i API JSON dla interfejsu. |
| `gui/store.py`, `gui/jobs.py` | Magazyn spraw i telefonów (`data/app/cases.db`); kolejka przetwarzania, przesyłanie i rozpakowywanie ekstrakcji. |
| `gui/records.py`, `gui/tabs.py` | Odczyt tabel `dane_*` dla czatu i zakładek GUI. |
| `gui/tools.py` | Rozpoznanie pytania i wybór wyszukiwania dla czatu. |
| `gui/rag.py` | Indeks RAG sprawy, zapytanie do Bielika i kontrola zdań odpowiedzi. |
| `gui/owners.py`, `gui/facts.py`, `gui/talks.py`, `gui/threats.py`, `gui/pictures.py`, `gui/places.py`, `gui/traces.py`, `gui/quotes.py` | Wyszukiwanie wpisów dla poszczególnych rodzajów pytań: właściciel telefonu, kontakty i powiązania, wiadomości i streszczenia, groźby, zdjęcia, miejsca, schowek/reakcje/zmiany/poczta, cytaty. |
| `gui/people.py`, `gui/periods.py`, `gui/timeframe.py`, `gui/spelling.py` | Rozpoznawanie osób, dat i pór dnia w pytaniu (czas lokalny telefonu), poprawa literówek. |
| `gui/embeddings.py`, `gui/topics.py`, `gui/clusters.py` | Embeddingi bge-m3 z pamięcią podręczną, tematy rozmów (KMeans), skupiska miejsc (DBSCAN) i sieć kontaktów. |
| `gui/analysis.py` | Funkcje pomocnicze (odczyt bazy tylko do odczytu, normalizacja tekstu). |
| `gui/static/` | Interfejs w przeglądarce (HTML, JavaScript, CSS, lokalna kopia Bootstrapa). |

## 4. Wymagania

Środowisko, w którym system przetestowano: Windows + WSL2 z Ubuntu 24.04.1, NVIDIA GeForce
RTX 4060 8 GB (sterownik 610.60), Python 3.12.9, Ollama 0.40.1, ALEAPP 2026.5.0.

| Składnik | Wymaganie |
|---|---|
| System | Linux (testowano Ubuntu 24.04 w WSL2). Etap ALEAPP wymaga programu `unshare` (pakiet util-linux). |
| Python | **3.12 lub nowszy** – kod używa składni f-stringów z Pythona 3.12 (`src/gui/rag.py`). |
| GPU | Karta NVIDIA z CUDA; testowano 8 GB VRAM. `torch` z `requirements.txt` to wersja dla CUDA 13 (`2.14.1+cu130`), więc sterownik musi obsługiwać CUDA 13. Bez GPU analiza zdjęć i Whisper liczą na CPU, a Bielik w Ollamie działa bardzo wolno. |
| Dysk | Na wynik przetwarzania jednego telefonu: baza `data.db` (setki MB), kopie zdjęć i nagrań, raport ALEAPP (ok. 0,5 GB w testach). |
| Ollama | Serwer na `127.0.0.1:11434`. |

### Modele

| Model | Nazwa / tag | Do czego | Gdzie w kodzie |
|---|---|---|---|
| Bielik 11B v3.0 Instruct, kwantyzacja Q4_K_M (Ollama, 6,7 GB) | `SpeakLeash/bielik-11b-v3.0-instruct:Q4_K_M` | czat, tłumaczenie, agenci, nazwy tematów | `BIELIK_MODEL` w `src/adapters.py` |
| bge-m3 (Ollama, 1,2 GB) | `bge-m3` | embeddingi: wyszukiwanie w czacie, tematy, kontrola przekładów i odpowiedzi | `EMBED_MODEL` w `src/gui/embeddings.py` |
| Whisper small (faster-whisper) | `small` → repozytorium Hugging Face `Systran/faster-whisper-small` | transkrypcja nagrań | `WHISPER_MODEL` w `src/adapters.py` |
| BLIP base | `Salesforce/blip-image-captioning-base` (Hugging Face) | opis sceny zdjęcia | `CAPTION_MODEL` w `src/adapters.py` |
| YOLO26 nano (Ultralytics) | plik wag `yolo26n.pt` | wykrywanie obiektów na zdjęciach | `YOLO_WAGI` w `src/adapters.py` |

Plik `yolo26n.pt` jest wczytywany ze ścieżki względnej, czyli z bieżącego katalogu – skrypty
uruchamiaj z katalogu głównego repozytorium. Pliki `*.pt` są w `.gitignore`.

### Programy systemowe

| Program | Pakiet Ubuntu | Uwagi |
|---|---|---|
| Tesseract z językiem polskim | `tesseract-ocr`, `tesseract-ocr-pol` | Bez niego etap OCR jest pomijany z komunikatem. |
| libmagic | `libmagic1t64` (Ubuntu 24.04) | Wymagany przez pakiet `python-magic` (rozpoznawanie typów plików). |
| `unshare` | `util-linux` (zwykle zainstalowany) | Izolacja ALEAPP: brak sieci, ekstrakcja tylko do odczytu. |
| ALEAPP | – | Repozytorium https://github.com/abrignoni/ALEAPP, commit `43818524e23137810a98966963ceac816aa2a993`. Pipeline wywołuje polecenie `aleapp` z `PATH`. Bez niego etap ALEAPP jest pomijany z komunikatem. |
| exiftool (opcjonalnie) | `libimage-exiftool-perl` | Odczyt GPS i daty z EXIF zdjęć z aparatu; bez niego kod używa biblioteki Pillow. |

## 5. Instalacja od zera (Ubuntu / WSL2)

Polecenia zakładają czystą instalację Ubuntu 24.04 (także w WSL2). W WSL2 sterownik NVIDIA
instaluje się w Windows, nie w Ubuntu.

### 5.1. Pakiety systemowe i Ollama

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip \
    tesseract-ocr tesseract-ocr-pol libmagic1t64 libimage-exiftool-perl util-linux
curl -fsSL https://ollama.com/install.sh | sh
```

### 5.2. Repozytorium i środowisko Pythona

Projekt używa `requirements.txt` (nie ma `pyproject.toml` ani `uv.lock`).

```bash
git clone git@github.com:hcketjow/phone-forensics-llm.git
cd phone-forensics-llm
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install scikit-learn
```

`scikit-learn` (KMeans, DBSCAN) jest importowany przez kod, ale nie ma go w `requirements.txt`,
dlatego jest instalowany osobno.

### 5.3. Modele (jednorazowo, z dostępem do internetu)

Kod przetwarzający dane ustawia tryb offline (`src/offline_mode.py`), więc modele trzeba
pobrać wcześniej. Poniższe polecenia jawnie włączają sieć tylko na czas pobrania. Uruchom je
z katalogu głównego repozytorium (tam trafi plik `yolo26n.pt`):

```bash
HF_HUB_OFFLINE=0 python -c "from huggingface_hub import snapshot_download as d; \
d('Salesforce/blip-image-captioning-base'); d('Systran/faster-whisper-small')"
YOLO_OFFLINE=0 python -c "from ultralytics import YOLO; YOLO('yolo26n.pt')"
ollama pull SpeakLeash/bielik-11b-v3.0-instruct:Q4_K_M
ollama pull bge-m3
```

Zamiast tego można raz uruchomić pipeline z siecią:
`HF_HUB_OFFLINE=0 YOLO_OFFLINE=0 python src/pipeline.py "<ekstrakcja>"` – modele zostaną
pobrane przy pierwszym użyciu. Modele Hugging Face trafiają do `~/.cache/huggingface/hub`,
modele Ollamy do katalogu Ollamy.

### 5.4. ALEAPP

Pipeline wywołuje polecenie `aleapp` (`src/aleapp.py`), więc po instalacji musi ono być
w `PATH`. Wersja wskazana dla pracy (commit `43818524e23137810a98966963ceac816aa2a993`), ze źródeł,
w osobnym środowisku:

```bash
sudo apt install -y python3-tk
git clone https://github.com/abrignoni/ALEAPP.git ~/tools/ALEAPP
cd ~/tools/ALEAPP
git checkout 43818524e23137810a98966963ceac816aa2a993
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p ~/.local/bin
printf '#!/bin/sh\nexec %s/.venv/bin/python %s/aleapp.py "$@"\n' "$PWD" "$PWD" > ~/.local/bin/aleapp
chmod +x ~/.local/bin/aleapp
aleapp --version
```

Jeśli `aleapp --version` zgłasza „command not found”, dodaj `~/.local/bin` do `PATH`
(np. otwórz nowy terminal albo wykonaj `export PATH="$HOME/.local/bin:$PATH"`).

Test systemu przeprowadzono z gotowym pakietem ALEAPP 2026.5.0 z
https://github.com/abrignoni/ALEAPP/releases (plik `ALEAPP-2026.5.0-linux-x64.deb`,
instalacja: `sudo apt install ./ALEAPP-2026.5.0-linux-x64.deb`), który również udostępnia
polecenie `aleapp`.

### 5.5. Ustawienia Ollamy

Zostaw `OLLAMA_NUM_PARALLEL` nieustawione albo równe 1 (uzasadnienie: rozdział 10).
Sprawdzenie, czy modele są dostępne:

```bash
ollama list
```

## 6. Układ katalogów i konfiguracja

System nie ma pliku konfiguracyjnego. Ścieżki podaje się w argumentach poleceń
(`python src/pipeline.py --help`), a stałe (nazwy modeli, katalog wyników, próg YOLO, okno
kontekstu) są w `src/adapters.py`.

```
phone-forensics-llm/
├── data/                         # poza repozytorium (.gitignore)
│   ├── <EKSTRAKCJA>/Dump/        # ekstrakcja FFS telefonu (np. data/TELEFON_1/Dump)
│   ├── extractions/              # ekstrakcje przesłane przez GUI
│   ├── results/                  # wyniki przetwarzania (domyślnie)
│   │   └── <nazwa>_<RRRR-MM-DD_GGMMSS>/
│   │       ├── data.db           # baza wynikowa
│   │       ├── Photos/  Voices/  # kopie zdjęć i nagrań użytkownika
│   │       └── aleapp/           # raport ALEAPP (raport/_lava_artifacts.db, aleapp.log)
│   ├── app/                      # dane GUI: cases.db, logs/, embeddings.db, topics.db, assessments.db
│   └── agent_memory.db           # pamięć decyzji agentów
└── yolo26n.pt                    # wagi YOLO (pobierane, poza repozytorium)
```

- **Ekstrakcja:** `python src/pipeline.py <folder>` przyjmuje folder z rozpakowanym systemem
  plików Androida. GUI przyjmuje też folder zawierający podkatalog `Dump`, archiwum
  (`.zip`, `.tar`, `.tar.gz`, `.tgz`, `.tar.bz2`, `.tar.xz`) albo gotową bazę `data.db`.
- **Katalog wyników:** `--results <katalog>` (domyślnie `data/results`).
- **Model i Ollama:** `--model` i `--ollama` w `src/pipeline.py`; GUI łączy się zawsze
  z `http://127.0.0.1:11434` (`OLLAMA` w `src/gui/server.py`).
- **Port GUI:** `python src/gui_app.py --port <numer>` (domyślnie 8765).

## 7. Szybki start

Z katalogu głównego repozytorium, z aktywnym środowiskiem (`source .venv/bin/activate`)
i działającą Ollamą:

```bash
# 1. przetworzenie telefonu: ekstrakcja, ALEAPP, zdjęcia, OCR, Whisper, tłumaczenie, dane_*
python src/pipeline.py "data/TELEFON_1/Dump"

# 2. GUI (otwiera http://127.0.0.1:8765 w przeglądarce)
python src/gui_app.py
```

W GUI utwórz sprawę („Nowa sprawa”), a w zakładce „Telefony” dodaj telefon („+ Dodaj
telefon”): wskaż gotową bazę `data/results/<nazwa>_<data>/data.db` z kroku 1 albo od razu folder
ekstrakcji – wtedy GUI samo uruchomi `pipeline.py` w tle i pokaże postęp. Po przetworzeniu
telefonu dostępne są jego zakładki i „Rozmowa z Bielikiem”.

Na RTX 4060 8 GB pełny pipeline (bez agentów) dla ekstrakcji o rozmiarze ok. 5 GB trwał
ok. 14 minut (jeden pomiar).

### Uruchamianie etapów osobno

| Polecenie | Etap |
|---|---|
| `python src/collect_extracted_data.py "<ekstrakcja>" [--results R] [--no-media] [--transcribe] [--translate]` | tylko ekstrakcja (opcjonalnie z transkrypcją i tłumaczeniem) |
| `python src/pipeline.py --database "<data.db>"` | pipeline na istniejącej bazie (bez ekstrakcji i ALEAPP); wynik to nowa kopia w `data/results`, plik wejściowy się nie zmienia |
| `python src/pipeline.py "<ekstrakcja>" --skip-images --skip-transcription --skip-translation --skip-aleapp` | wybrane etapy pominięte |
| `python src/pipeline.py "<ekstrakcja>" --with-agents [--agents lokalizacje,osoby] [--no-memory]` | pipeline z agentami LLM |
| `python src/images.py [data.db]`, `python src/ocr.py [data.db] [--redo]`, `python src/transcription.py [data.db]`, `python src/translation.py [data.db]` | pojedynczy etap analizy mediów lub tłumaczenia |
| `python src/aleapp.py <data.db> <_lava_artifacts.db>` | import gotowego raportu ALEAPP |
| `python src/unified.py <data.db> [data.db ...]` | przebudowa tabel `dane_*` |
| `python src/agents.py [data.db]` | agenci LLM ([docs/agenci.md](docs/agenci.md)) |

Polecenia z opcjonalnym `[data.db]` bez argumentu biorą najnowszą bazę z `data/results`.
Pełne listy flag: `--help` przy każdym skrypcie. Po zmianie danych źródłowych (np. imporcie
ALEAPP albo ponownym tłumaczeniu) przebuduj tabele `dane_*` poleceniem `src/unified.py`.

## 8. GUI

GUI działa w przeglądarce, ale tylko lokalnie: serwer słucha na `127.0.0.1` i korzysta
z biblioteki standardowej Pythona oraz lokalnej Ollamy.

- **Sprawy** – lista po lewej; opis sprawy Bielik dostaje jako kontekst.
- **Telefony** – dodawanie ekstrakcji (przeciągnięcie folderu lub archiwum, ścieżka na dysku,
  także `C:\…` z Windows, gotowa baza `data.db`), przetwarzanie w tle po jednym telefonie
  naraz z paskiem postępu i logiem, związek ze sprawą („powiązany ze sprawą”, „możliwe
  podejrzenie”, „niezweryfikowany”) i notatka śledczego.
- **Zakładka telefonu** – Konwersacje (z tłumaczeniem, załącznikami i transkrypcją nagrań),
  Tematy rozmów (KMeans na embeddingach, nazwy od Bielika), Połączenia, Osoby, Lokalizacje
  (z rodzajem i wiarygodnością pozycji), Skupiska miejsc (DBSCAN, promień 150 m, pora dnia
  w czasie lokalnym telefonu), Nagrania, Zdjęcia (opis, obiekty, tekst OCR), Inne ślady
  (schowek, reakcje, usunięte i edytowane wiadomości, poczta, wyszukiwania), Log przetwarzania.
- **Powiązania** – wspólne numery telefonów, wspólne miejsca (ta sama nazwa albo do 1 km),
  wspólne skupiska (do 300 m) i sieć kontaktów z bezpośrednią komunikacją między telefonami.
- **Rozmowa z Bielikiem** – czat opisany w rozdziale 3, z okresem analizy (zakres dat albo data
  rozpoznana z pytania) i źródłami pod każdą odpowiedzią.

Usunięcie sprawy lub telefonu w GUI nie usuwa danych z dysku.

<!-- Zrzuty ekranu: pliki do dodania w docs/img/ -->
![Lista spraw i telefony w sprawie](docs/img/telefony.png)
![Zakładka telefonu – konwersacje](docs/img/konwersacje.png)
![Lokalizacje i skupiska miejsc](docs/img/lokalizacje.png)
![Powiązania między telefonami](docs/img/powiazania.png)
![Rozmowa z Bielikiem ze źródłami odpowiedzi](docs/img/czat.png)

## 9. Dane

Repozytorium **nie zawiera danych z telefonów** – cały katalog `data/` jest wyłączony
w `.gitignore`. Ekstrakcje użyte w testach to materiał dowodowy lub testowy z danymi
osobowymi, a wyniki (`data.db`, zdjęcia, nagrania, raporty ALEAPP) zawierają ich kopie.

System oczekuje **ekstrakcji systemu plików (FFS) telefonu z Androidem** w postaci
rozpakowanego katalogu z drzewem systemu plików, w którym są m.in. `data/data/<pakiet>/`
(prywatne dane aplikacji), `data/user/0/` lub `data/user_de/0/` oraz `data/media/0/`
(pamięć użytkownika: zdjęcia, nagrania, pobrane pliki). Narzędzia ekstrakcyjne zapisują
takie drzewo zwykle w podkatalogu `Dump`. GUI rozpoznaje go automatycznie
(`find_extraction_root` w `src/gui/jobs.py`) i rozpakowuje archiwa `.zip` i `.tar`.

Bazy wynikowe to pliki SQLite; najważniejsze tabele:

| Tabele | Zawartość |
|---|---|
| `messages`, `calls`, `contacts`, `accounts`, `locations`, `browser_history`, `searches`, `app_usage`, `device_state`, `media`, `photos`, `voices`, … | dane z adapterów i dekoderów |
| `files`, `table_catalog`, `app_data`, `events`, `settings` | katalog plików i kopie wszystkich tabel aplikacji |
| `image_analysis`, `detections`, `transcriptions` | wyniki BLIP/YOLO/OCR i Whispera |
| `aleapp_*`, `aleapp_kontrola` | dane zaimportowane z ALEAPP i kontrola importu |
| `dane_wiadomosci`, `dane_polaczenia`, `dane_osoby`, `dane_konta`, `dane_miejsca`, `dane_przegladanie`, `dane_aktywnosc`, `dane_urzadzenie`, `dane_kalendarz`, `dane_reakcje`, `dane_zmiany`, `dane_schowek`, `dane_poczta`, `dane_media` | wspólne tabele, z których korzystają GUI i czat |
| `dane_pochodzenie`, `dane_kontrola`, `dane_zgodnosc_aleapp` | z którego wiersza źródła powstał rekord, kontrola kompletności, zgodność adapterów z ALEAPP |
| `agent_*` | wyniki i dziennik agentów (tylko po `--with-agents`) |

## 10. Ograniczenia i znane problemy

- **8 GB VRAM:** Bielik Q4_K_M zajmuje prawie całą pamięć karty, dlatego modele są ładowane
  kolejno (BLIP/YOLO → Whisper → Bielik) i zwalniane między etapami. Na czas przetwarzania
  telefonu czat w GUI odpowiada wolniej, bo korzysta z tej samej karty. Telefony są
  przetwarzane po jednym.
- **`OLLAMA_NUM_PARALLEL` musi wynosić 1:** przy większej wartości Ollama dzieli okno kontekstu
  jednego zapytania na części, a zamówienie pełnego okna dla kilku slotów nie mieści się
  w 8 GB VRAM (`src/ollama_env.py` wypisuje ostrzeżenie).
- **ALEAPP tylko na Linuksie:** izolacja (`unshare -rnm`, montowanie tylko do odczytu) wymaga
  przestrzeni nazw użytkownika w jądrze Linuksa. Gdy `aleapp` albo `unshare` nie jest dostępny
  lub izolacja się nie powiedzie, pipeline pomija ALEAPP z komunikatem i działa dalej.
  Etap przetestowano tylko w WSL2.
- **Tylko Android:** ekstrakcje iPhone'a nie są obsługiwane.
- **Zakres aplikacji:** z raportu ALEAPP importowane są wiadomości WhatsApp (rozmowy 1:1),
  SMS i MMS, połączenia, kontakty, konta, historia i wyszukiwania Chrome i Google, reakcje,
  usunięte i edytowane wiadomości WhatsApp, schowek klawiatury Samsung i poczta Gmail. Inne
  komunikatory (np. Telegram, Signal, Messenger) zostają tylko w raporcie ALEAPP i nie trafiają
  do tabel `dane_*` ani do czatu.
- **Część dekoderów jest specyficzna dla urządzeń:** schowek dotyczy klawiatury Samsung, część
  zdarzeń urządzenia pochodzi z logów Samsung, pozycja GPS z chipu MediaTek. Na innych telefonach
  tych danych będzie mniej.
- **Czat:** Bielik może pominąć wpis albo źle go opisać; kontrola usuwa zdania niezgodne z danymi,
  ale nie sprawdza sensu wniosków. Rozpoznawanie rodzaju pytania opiera się na regułach
  dla języka polskiego. Odpowiedź trwa zwykle od kilku do kilkudziesięciu sekund.
- **OCR** rozpoznaje tylko tekst polski i angielski.
- **Agenci LLM** są wolni (dlatego domyślnie wyłączeni) i dają szum w osobach i kontach.
- **Domyślna ścieżka ekstrakcji** w `src/adapters.py` (`EXTRACTION_DIR`) wskazuje na katalog
  testowy; ekstrakcję należy zawsze podawać w argumencie.

## 11. Struktura repozytorium

```
phone-forensics-llm/
├── README.md
├── requirements.txt             # zależności Pythona (pip)
├── docs/
│   ├── agenci.md                # agenci LLM, pamięć decyzji, praca offline
│   ├── phone_forensics.html     # wizualny opis przepływu danych
│   └── img/                     # zrzuty ekranu GUI (do dodania)
├── prompts/
│   ├── case_chat.md             # reguły odpowiedzi czatu dla Bielika
│   └── agent_rules.md           # reguły odrzucania szumu dla agentów
└── src/
    ├── pipeline.py              # całe przetwarzanie telefonu
    ├── collect_extracted_data.py, adapters.py, file_artifacts.py, file_times.py,
    │   geo.py, timeutil.py, contact_names.py, databases.py      # ekstrakcja
    ├── aleapp.py                # ALEAPP: uruchomienie i import
    ├── images.py, ocr.py, transcription.py, translation.py    # analiza mediów, tłumaczenie
    ├── unified.py               # wspólne tabele dane_*
    ├── agents.py, agent_*.py, content_profile.py               # agenci LLM (opcjonalni)
    ├── ollama_env.py, offline_mode.py                          # Ollama, tryb offline
    ├── gui_app.py               # start GUI
    └── gui/
        ├── server.py, store.py, jobs.py                         # serwer, sprawy, kolejka
        ├── tools.py, rag.py                                     # czat: wybór wyszukiwania, RAG, kontrola
        ├── records.py, tabs.py                                  # odczyt tabel dane_*
        ├── owners.py, facts.py, talks.py, threats.py, pictures.py,
        │   places.py, traces.py, quotes.py                      # wyszukiwanie dla rodzajów pytań
        ├── people.py, periods.py, timeframe.py, spelling.py     # analiza pytania
        ├── embeddings.py, topics.py, clusters.py, analysis.py   # embeddingi, tematy, skupiska
        └── static/                                              # HTML, JS, CSS
```
