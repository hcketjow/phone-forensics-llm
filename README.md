## System wspomagania analizy śledczej urządzeń mobilnych z wykorzystaniem modeli językowych w analizie komunikacji i danych geolokalizacyjnych.
- Celem pracy byłoby opracowanie systemu analizującego dane z urządzenia mobilnego, takie jak:
  - historia połączeń,
  - wiadomości i
  - dane lokalizacyjne, na wspólnej osi czasu.

System wykorzystywałby model językowy do wspomagania analizy zgromadzonych informacji oraz umożliwiałby zadawanie pytań dotyczących danych w języku naturalnym.

## Ekstrakcja i transkrypcja nagrań

Po przygotowaniu katalogu ze zdjęciami systemowym uruchom ekstrakcję i transkrypcję Whisper:

```bash
python src/collect_extracted_data.py "/ścieżka/do/ekstrakcji" --transcribe
```

Treść każdego nagrania jest zapisywana w tabeli `transcriptions` w utworzonej bazie `data.db`.
Widok `transkrypcje_nagran` łączy transkrypcję z metadanymi nagrania i nagranie można odszukać
po kolumnach `name`, `app`, `czas` i `artifact`. Flaga `--translate` dodatkowo tłumaczy przez
lokalny model LLM Bielik treści wiadomości, transkrypcje nagrań i opisy obrazów. Wyniki zapisują
kolumny `translated_text` i `translation_model` w tabelach `messages`, `transcriptions` oraz
`image_analysis`. Wymaga działającego serwera Ollama z pobranym modelem Bielik.

## Wspólny pipeline

Uruchamia kolejno ekstrakcję, analizę obrazów, transkrypcję nagrań i tłumaczenie:

```bash
python src/pipeline.py "/ścieżka/do/ekstrakcji"
```

Istniejącą bazę można przetworzyć bez ponownej ekstrakcji:

```bash
python src/pipeline.py --database "/ścieżka/do/data.db"
```

Tryb `--database` nie zmienia pliku wejściowego. Tworzy w katalogu `data/results`
nową wersję bazy `data.db` wraz z kopiami katalogów `Photos` i `Voices`, jeśli istnieją.

Dostępne są przełączniki `--skip-images`, `--skip-transcription` i `--skip-translation`.

Na Linuksie pipeline uruchamia też ALEAPP (wymaga programów `aleapp` i `unshare`, można go wyłączyć przez `--skip-aleapp`).
Wiadomości, połączenia, kontakty, konta i historię przeglądania czytają wtedy dwa niezależne narzędzia: nasze adaptery i ALEAPP.
Tabela `dane_zgodnosc_aleapp` pokazuje, ile rekordów znalazły oba, ile tylko adapter, a ile tylko ALEAPP.
W GUI wiadomość potwierdzona przez oba źródła ma dopisek „potwierdzone przez ALEAPP”.

## Agenci LLM

Zamiast ręcznie wskazywać tabele i kolumny, agenci sami przeszukują wszystkie tabele skopiowane
z `Dump` (`table_catalog`, ok. 1000 tabel na telefon) i zapisują znalezione dane do własnych tabel.
Każdy agent szuka jednego rodzaju danych – tych samych, które wyciągają ręcznie pisane adaptery:

| agent | tabela | odpowiednik z adapterów |
|---|---|---|
| lokalizacje | `agent_lokalizacje` | `locations` |
| osoby | `agent_osoby` | `contacts` |
| konta | `agent_konta` | `accounts` |
| wiadomosci | `agent_wiadomosci` | `messages` |
| polaczenia | `agent_polaczenia` | `calls` |
| przegladanie | `agent_przegladanie` | `browser_history`, `searches` |
| aktywnosc | `agent_aktywnosc` | `app_usage`, `permission_access`, `installed_apps` |
| urzadzenie | `agent_urzadzenie` | `device_state`, `bluetooth_devices` |
| kalendarz | `agent_kalendarz` | `calendar_events` |
| media | `agent_media` | `media` |

Definicje dziedzin (pola, słowa kluczowe, cel) są w `src/agent_domains.py`, walidatory pól
w `src/agent_fields.py`.

```bash
python src/agents.py "/ścieżka/do/data.db"                     # wszyscy agenci
python src/agents.py "/ścieżka/do/data.db" --agents lokalizacje
python src/agents.py "/ścieżka/do/data.db" --max-tables 10     # szybki test
python src/agents.py "/ścieżka/do/data.db" --skip-tables       # ponownie tylko teksty
```

Przebieg jednego etapu (`--skip-tables` albo `--skip-texts`) zastępuje tylko wyniki tego etapu;
wyniki drugiego zostają w tabeli.

Agenci nie uruchamiają się domyślnie w pipeline. Włącz ich flagą `--with-agents`
(opcjonalnie wybierz zakres przez `--agents lokalizacje,osoby,...`) albo uruchom osobno
przez `src/agents.py`.

Przebieg:

0. **profil treści** (bez modelu, kilka sekund) – kod przegląda wartości każdej tabeli, także
   JSON i tekst zakodowany w URL-u wewnątrz pól, i wykrywa współrzędne, e-maile, numery
   międzynarodowe, adresy URL, adresy MAC i zdania pisane przez człowieka (`src/content_profile.py`).
   Dzięki temu np. współrzędne kina zapisane w ciasteczku Chrome trafiają do analizy, choć nazwa
   tabeli (`cookies`) nic o lokalizacji nie mówi,
1. **selekcja** – model przegląda katalog tabel raz dla wszystkich agentów: nazwę tabeli, kolumny
   i wykrytą zawartość; tabele tej samej aplikacji o identycznych kolumnach ocenia jednym
   werdyktem. Do analizy trafia też każda tabela z kolumnami pasującymi do mocnych słów
   kluczowych dziedziny (np. `latitude`, `jid`) i każda, w której profil treści wykrył
   współrzędne, e-maile, numery lub adresy MAC,
2. **tabele** – tabele, w których wszystkie wartości w kolumnach dziedziny są puste lub zerowe,
   trafiają do logu bez pytania modelu. Pozostałe model ogląda na przykładowych rekordach (jedno
   zapytanie dla wszystkich dziedzin, których tabela dotyczy), decyduje „zapisz” albo „szum”
   i wskazuje kolumny. Mapowanie stosuje Python do wszystkich rekordów, więc model nie przepisuje
   danych i nie może ich zmyślić. Walidowane są pojedyncze wartości (współrzędne w zakresie, bez
   (0, 0), tokenów, placeholderów, treści wiadomości jako imion) i całe kolumny (kolumna, której
   wartości w większości nie pasują do pola, jest odrzucana). Model dostaje w próbce przede
   wszystkim rekordy z wykrytymi wartościami. Gdy model sam opisze dane jako konfigurację,
   pamięć podręczną, telemetrię itp., tabela jest szumem mimo decyzji „zapisz”. Wiadomości
   i połączenia od nadawców bez numeru (operator, alerty) albo bez rozmówcy są odrzucane,
3. **teksty** – model wyszukuje wzmianki w wiadomościach, transkrypcjach, kalendarzu,
   wyszukiwaniach i historii przeglądarki. Wzmianka jest zapisywana tylko wtedy, gdy wartość
   występuje w tekście źródłowym; jako cytat zapisywane jest zdanie ze źródła. Wiarygodność wynika
   z roli wzmianki (np. ogólne wzmianki z wiadomości prasowych są odrzucane). Miejsce z tekstu
   musi zawierać nazwę własną albo numer („Metro Politechnika”, „autobus 511”); ogólniki
   („randka”, „restauracja”) są odrzucane. Wiadomości od nadawców bez numeru (operator, alerty
   RCB, reklamy) nie trafiają do modelu.

4. **artefakty** (tylko lokalizacje, bez modelu) – pozycje z dekoderów plików binarnych
   (tabela `locations`: chip GPS `data/vendor/gps/mtkgps.dat`, bufory Google Maps, EXIF, filmy).
   Miejsca tylko wyświetlone w Mapach (bez czasu) są pomijane. Dekoder chipu GPS przeszukuje plik
   na ślepo, więc jego trafienie zostaje tylko wtedy, gdy leży do 500 km od punktu strefy czasowej
   telefonu (np. Europe/Warsaw) albo do 50 km od innej pozycji z telefonu; reszta trafia do logu
   jako szum dekodera. Nazwę najbliższej miejscowości (offline) daje pakiet `reverse_geocoder`.
   Sam ten etap można przeliczyć bez modelu: `python src/agents.py data.db --artifacts-only`.
   Ta sama reguła (`src/geo.py`) działa w ekstrakcji: odrzucone trafienia chipu GPS trafiają do
   `locations` z wiarygodnością „szum dekodera”, której widoki nie pokazują.

5. **łączenie znalezisk** (bez modelu, `src/agent_clusters.py`):
   - `agent_miejsca` – pozycje do 150 m od siebie i wpisy o tej samej nazwie to jedno miejsce
     (kolumna `cluster_id` w `agent_lokalizacje`),
   - `agent_tozsamosci` – numer, e-mail, login i nazwa z tego samego rekordu to jedna osoba
     (kolumna `identity_id` w `agent_osoby`, `agent_konta`, `agent_wiadomosci`, `agent_polaczenia`),
   - duplikaty – ta sama wiadomość lub połączenie znalezione w kilku tabelach (np. SMS w bazie
     SMS i w logu Samsunga) dostaje `duplicate_of`,
6. **indeks** – `agent_indeks` (SQLite FTS5, bez polskich znaków) z każdym rekordem agentów
   w postaci tekstu, z nazwą miejsca i osoby, oraz indeksy po czasie. Czat w GUI wyszukuje w nim
   rekordy pasujące do pytania i dostaje podsumowania osób i miejsc, zamiast czytać wszystko,
7. **pokrycie** – `agent_pokrycie` (`src/agent_coverage.py`): ile wartości z tabel adapterów
   agenci znaleźli sami i ile znaleźli ponad nie.

**Pamięć decyzji między telefonami** (`data/agent_memory.db`, `src/agent_memory.py`): decyzje modelu
(selekcja, mapowanie kolumn, weryfikacja) są zapamiętywane dla struktury tabeli (aplikacja, tabela, kolumny).
Kolejny telefon z tymi samymi aplikacjami nie pyta modelu o znane struktury – kod stosuje zapamiętane
mapowanie i jak zawsze waliduje wartości tego telefonu. Tabela uznana wcześniej za szum, w której nowy
telefon ma wykryte współrzędne, numery lub e-maile, jest oceniana od nowa. Decyzje z pamięci mają w
`agent_decisions` pole `from_memory`. Wyłączenie: `--no-memory`. Zasilenie pamięci z już policzonych baz:
`python src/agent_memory.py data.db [data.db ...]`.

Etapy 5–7 można przeliczyć bez modelu: `python src/agent_clusters.py data.db`,
`python src/agent_coverage.py data.db`.

Domyślnie cały flow liczy na GPU: Whisper i analiza zdjęć (CUDA), a tłumaczenie i agenci ładują
cały model Ollamy do VRAM (`--num-gpu 99`, kontekst 4096). Na RTX 4060 8 GB to ok. 1,5× szybciej niż
automatyczny podział GPU/CPU. Gdy model się nie zmieści (np. inna aplikacja zajmie VRAM), klient sam
przechodzi na automatyczny podział; `--num-gpu auto` zostawia podział Ollamie.

Każde zapytanie jest sprawdzane pod kątem długości (`src/ollama_env.py`): Ollama po cichu obcina prompt
dłuższy niż okno kontekstu (model traci wtedy instrukcje i fakty), więc prompt, który by się nie zmieścił,
dostaje większe okno, a obcięcie wykryte w odpowiedzi powoduje ponowienie. Nie ustawiaj
`OLLAMA_NUM_PARALLEL` powyżej 1 – Ollama dzieli wtedy okno jednego zapytania na części, a pełne okno
dla kilku slotów nie mieści się w 8 GB VRAM (wszystko robi się wolniejsze).

Wspólne reguły odrzucania szumu, które dostaje każdy agent, są w `prompts/agent_rules.md`.
Każda decyzja, także odrzucenie tabeli jako szumu, trafia do `agent_decisions` (z powodem
i mapowaniem kolumn), więc wynik można zweryfikować. To dziennik pracy agenta, nie wyniki: oceniany
obiekt opisują kolumny `copied_table` (kopia tabeli z bazy telefonu, `aplikacja__plik__tabela`),
`db_file` i `original_table` (skąd tabela pochodzi) albo `text_batch` (partia przeczytanych tekstów).
Nowego agenta dodaje się jako kolejny
`Domain` w `src/agent_domains.py`. Dane z binarnych plików (np. bufory Google Maps, EXIF) dalej
dekodują funkcje z `file_artifacts.py`, a ich wynik jest w tabeli `locations`.

## Praca offline

Dane z telefonów nie opuszczają komputera: Bielik i model embeddingów działają w lokalnej Ollamie
(`127.0.0.1:11434`), GUI słucha tylko na `127.0.0.1`, a nazwy miejscowości daje lokalna baza
`reverse_geocoder`. `src/offline_mode.py` wyłącza też połączenia samych bibliotek: zapytania
Hugging Face o nowsze wersje modeli (`HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE`, jawne
`local_files_only` dla BLIP i Whispera), sprawdzanie internetu przez `ultralytics` (`YOLO_OFFLINE`)
i telemetrię. Sprawdzone przy całkowicie odciętej sieci (`unshare -rn`): analiza zdjęć, transkrypcja
i ekstrakcja działają bez internetu.

Modele (BLIP, Whisper, YOLO, Bielik, bge-m3) trzeba mieć pobrane wcześniej. Na nowym komputerze
pierwsze pobranie modeli Hugging Face wymaga jednorazowo `HF_HUB_OFFLINE=0`, np.
`HF_HUB_OFFLINE=0 python src/pipeline.py ...`; modele Ollamy pobiera `ollama pull`.

## GUI (sprawy, przegląd rozmów, rozmowa z Bielikiem)

```bash
python src/gui_app.py        # otwiera http://127.0.0.1:8765
```

Aplikacja działa w przeglądarce, ale tylko lokalnie (serwer słucha na 127.0.0.1) i korzysta wyłącznie
z biblioteki standardowej Pythona i lokalnej Ollamy.

- **Sprawy** – lista po lewej. Każda sprawa ma opis, który Bielik dostaje jako kontekst.
- **Dodawanie telefonów** (zakładka „Telefony”): przeciągnij folder ekstrakcji albo archiwum
  (`.zip`, `.tar`, `.tar.gz`) – można kilka naraz; przesłane dane trafiają do `data/extractions/`.
  Ekstrakcje leżące już w `data/` dodasz jednym kliknięciem bez kopiowania, a dowolną ścieżkę
  (także `C:\...` z Windows lub gotową bazę `data.db`) – z pola „Dodaj ze ścieżki”. Telefony są
  przetwarzane w tle przez `pipeline.py`, po jednym (wspólne GPU); postęp i log są widoczne w GUI.
- **Związek ze sprawą** – dla każdego telefonu: „powiązany ze sprawą”, „możliwe podejrzenie
  (niepotwierdzone)” albo „niezweryfikowany”, plus notatka. Bielik traktuje podejrzenia jako hipotezę.
- **Zakładka telefonu** – konwersacje (z tłumaczeniem, załącznikami i transkrypcją nagrań), połączenia,
  osoby i lokalizacje znalezione przez agentów, nagrania, log przetwarzania.
- **Powiązania** – wyliczone automatycznie (bez modelu): wspólne numery/identyfikatory między
  telefonami i wspólne miejsca (ta sama nazwa albo do 1 km).
- **Rozmowa z Bielikiem** – na pytania o właściciela telefonu lub numeru, wiadomości i połączenia (osoba w dowolnej
  odmianie, dzień, pora dnia) odpowiada kod z bazy, w czasie lokalnym telefonu. Streszczenia powstają z całej rozmowy czytanej partiami.
  Groźby: Bielik ocenia każdą wiadomość, kod wypisuje wskazane dosłownie z autorem (oceny w `data/app/assessments.db`).
  Miejsca: kod oddziela odczyty położenia od wyszukiwań, tras i podpowiedzi. Wszystkie odpowiedzi czytają wspólne tabele `dane_*` (`src/unified.py`, `src/gui/records.py`). Pozostałe obsługuje RAG (`src/gui/rag.py`): wyszukanie w indeksie
  sprawy po znaczeniu i słowach, jedno zapytanie do Bielika, a kod usuwa zdania
  bez cytatu w oryginale. Opis systemu i przepływu danych: `docs/phone_forensics.html`.

**Embeddingi i klastrowanie** (wymaga `ollama pull bge-m3`; liczone na CPU, żeby nie wypychać Bielika z GPU,
wektory w `data/app/embeddings.db`):
- **Wyszukiwanie w rozmowie z Bielikiem** – trafienia po słowach i po znaczeniu (embeddingi), ułożone według podobieństwa.
- **Tematy rozmów** (zakładka telefonu) – KMeans na embeddingach wiadomości, nazwy i opisy tematów od Bielika.
  Liczone raz w tle, wynik w `data/app/topics.db`.
- **Skupiska miejsc** (zakładka telefonu) – DBSCAN (haversine, 150 m): stałe miejsca z liczbą pozycji, dni
  i porą dnia wg czasu lokalnego telefonu. W „Powiązaniach”: wspólne skupiska dwóch telefonów (do 300 m)
  z dniami, w których oba tam były.
- **Sieć kontaktów** (zakładka „Powiązania”) – telefony, kontakty z wymianą wiadomości lub połączeń i bezpośrednia
  komunikacja telefonów (te same wiadomości wysłane w jednym i odebrane w drugim). Numery usługowe są pomijane.

Magazyn spraw: `data/app/cases.db`. Usunięcie sprawy lub telefonu w GUI nie usuwa danych z dysku.
