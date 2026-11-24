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

Szybsze uruchomienie (RTX 4060 8 GB: ok. 2× szybciej) – wszystkie warstwy na GPU i dwa równoległe
zapytania; Ollama musi mieć `OLLAMA_NUM_PARALLEL=2`:

```bash
python src/agents.py "/ścieżka/do/data.db" --num-gpu 99 --workers 2
```

Wspólne reguły odrzucania szumu, które dostaje każdy agent, są w `prompts/agent_rules.md`.
Każda decyzja, także odrzucenie tabeli jako szumu, trafia do `agent_decisions` (z powodem
i mapowaniem kolumn), więc wynik można zweryfikować. Nowego agenta dodaje się jako kolejny
`Domain` w `src/agents.py`. Dane z binarnych plików (np. bufory Google Maps, EXIF) dalej
dekodują funkcje z `file_artifacts.py`, a ich wynik jest w tabeli `locations`.
