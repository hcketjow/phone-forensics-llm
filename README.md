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

## Agenci LLM (lokalizacje, osoby)

Zamiast ręcznie wskazywać tabele i kolumny, agenci sami przeszukują `data.db` i zapisują
znalezione dane do tabel `agent_lokalizacje` i `agent_osoby`:

```bash
python src/agents.py "/ścieżka/do/data.db"                     # wszyscy agenci
python src/agents.py "/ścieżka/do/data.db" --agents lokalizacje
python src/agents.py "/ścieżka/do/data.db" --max-tables 10     # szybki test
python src/agents.py "/ścieżka/do/data.db" --skip-tables       # ponownie tylko teksty
```

Przebieg jednego etapu (`--skip-tables` albo `--skip-texts`) zastępuje tylko wyniki tego etapu;
wyniki drugiego zostają w tabeli.

W pipeline to krok `[5/5]` (`--skip-agents`, `--agents lokalizacje,osoby`).

Przebieg:

1. **selekcja** – model przegląda katalog tabel (`table_catalog`) raz dla wszystkich agentów;
   tabele tej samej aplikacji o identycznych kolumnach ocenia jednym werdyktem. Tabele z kolumnami
   pasującymi do mocnych słów kluczowych dziedziny (np. `latitude`, `jid`) są sprawdzane zawsze,
2. **tabele** – tabele, w których wszystkie wartości w kolumnach dziedziny są puste lub zerowe,
   trafiają do logu bez pytania modelu. Pozostałe model ogląda na przykładowych rekordach (jedno
   zapytanie dla wszystkich dziedzin, których tabela dotyczy), decyduje „zapisz” albo „szum”
   i wskazuje kolumny. Mapowanie stosuje Python do wszystkich rekordów, więc model nie przepisuje
   danych i nie może ich zmyślić. Walidowane są pojedyncze wartości (współrzędne w zakresie, bez
   (0, 0), tokenów, placeholderów, treści wiadomości jako imion) i całe kolumny (kolumna, której
   wartości w większości nie pasują do pola, jest odrzucana),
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

### Naprawa istniejących baz (bez ponownej ekstrakcji)

```bash
python src/fix_chrome_times.py "/ścieżka/do/data.db"   # daty Chrome z roku ~2395
python src/fix_gps_hal.py "/ścieżka/do/data.db"        # fałszywe "fixy" chipu GPS
```

Oba skrypty zmieniają bazę w miejscu (zrób kopię) i można je uruchamiać wielokrotnie.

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
i mapowaniem kolumn), więc wynik można zweryfikować. Nowego agenta dodaje się jako kolejny
`Domain` w `src/agents.py`. Dane z binarnych plików (np. bufory Google Maps, EXIF) dalej
dekodują funkcje z `file_artifacts.py`, a ich wynik jest w tabeli `locations`.

## GUI (sprawy, przegląd rozmów, rozmowa z Bielikiem)

```bash
python src/gui/server.py        # otwiera http://127.0.0.1:8765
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
- **Rozmowa z Bielikiem** – pytania o sprawę. Model dostaje opis sprawy, telefony z oznaczeniem
  związku, wyliczone powiązania, najczęstsze kontakty, miejsca i fragmenty danych pasujące do pytania
  (przycisk „Pokaż fakty dla modelu” pokazuje dokładnie, co dostał). Historia rozmowy jest zapisywana.

Magazyn spraw: `data/app/cases.db`. Usunięcie sprawy lub telefonu w GUI nie usuwa danych z dysku.
