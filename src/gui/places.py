import json
import re

from geo import haversine_km
from gui import analysis, people, records

QUESTION = re.compile(r"gdzie (?:\w+ ){0,5}?(?:byl|przebyw|znajdow|spotkal)|\blokalizac\w*|\bpozycj[aeio]\w*|\bprzebywa\w*|czy (?:\w+ ){1,4}?byl[aoiy]?\w* (?:w|na|we|przy)\b"
                      r"|(?:w|na) (?:tym samym|jednym) miejsc|\bgdzie (?:\w+ ){0,3}telefon")
OWN_POSITION = {"twoja lokalizacja", "your location", "moja lokalizacja"}
DEVICE, UNTIMED, BUFFER, SEARCHED, ROUTE, SUGGESTED = range(6)
TITLES = {DEVICE: "POZYCJE URZĄDZENIA (odczyt położenia telefonu o podanej godzinie)",
          BUFFER: "PRAWDOPODOBNE POZYCJE URZĄDZENIA (z bufora Map; godzina to czas zapisu pliku, nie odczytu)",
          UNTIMED: "POZYCJE URZĄDZENIA BEZ CZASU (telefon tam był, nie wiadomo kiedy)",
          SEARCHED: "MIEJSCA WYSZUKANE W MAPACH (to nie dowód obecności)", ROUTE: "CELE TRAS (zaplanowane, to nie dowód obecności)"}
SHORT = {DEVICE: "Pozycja urządzenia", BUFFER: "Prawdopodobna pozycja urządzenia (bufor Map)", UNTIMED: "Pozycja urządzenia bez czasu",
         SEARCHED: "Wyszukane w Mapach (nie dowód obecności)", ROUTE: "Cel trasy (nie dowód obecności)"}
NEAR_NAME_KM, TOGETHER_KM, TOGETHER_MIN, MAX_LINES = 0.1, 0.3, 60, 40


def category(row):
    source, place = row["source"] or "", analysis.strip_pl(row["place"] or "").strip()
    if row["reliability"] == "fizyczna":
        return DEVICE if row["time_utc"] else UNTIMED
    if "cache " in source and "place cache" not in source and place in OWN_POSITION:
        return BUFFER
    if "search history" in source:
        return SEARCHED
    return ROUTE if "route" in source else SUGGESTED


def quote(row):
    return next((entry.get("quote") for entry in json.loads(row["szczegoly"] or "{}").get("agent_lokalizacje", ())), None)


def load(tools, phone):
    rows = [{"time_utc": row["time_utc"], "latitude": row["latitude"], "longitude": row["longitude"], "place": row["nazwa"] if row["nazwa"] != row["miejscowosc"] else None, "locality": row["miejscowosc"],
             "source": row["zrodlo"], "reliability": row["wiarygodnosc"]}
            for row in records.read(phone["db_path"], "miejsca", "latitude IS NOT NULL AND metoda NOT IN ('agent', 'agent (tekst)')")
            if row["wiarygodnosc"] != "szum dekodera"]
    mentions = [{"time_utc": row["time_utc"], "place": row["nazwa"], "address": row["adres"], "source": row["zrodlo"], "quote": quote(row)}
                for row in records.read(phone["db_path"], "miejsca", "metoda IN ('agent', 'agent (tekst)') AND (nazwa IS NOT NULL OR adres IS NOT NULL)")]
    for row in rows:
        row.update(phone=phone["name"], category=category(row))
    named = [row for row in rows if row["category"] in (SEARCHED, ROUTE) and row["place"] and analysis.strip_pl(row["place"]) not in OWN_POSITION]
    for row in rows:
        if row["category"] in (DEVICE, UNTIMED, BUFFER):
            near = min(((haversine_km(row["latitude"], row["longitude"], other["latitude"], other["longitude"]), other["place"]) for other in named),
                       default=(None, None), key=lambda entry: entry[0])
            row["near"] = f"{near[1]} – {near[0] * 1000:.0f} m stąd" if near[0] is not None and near[0] <= NEAR_NAME_KM else None
    return rows, mentions


def line(row, tools):
    where = f"{row['latitude']:.5f}, {row['longitude']:.5f}" + (f" ({row['locality']})" if row["locality"] else "")
    name = row["place"] if row["place"] and analysis.strip_pl(row["place"]).strip() not in OWN_POSITION else ""
    near = f"; najbliższe miejsce z historii Map: {row['near']}" if row.get("near") else ""
    return f"- {tools.timeframe.text(row['time_utc'])}: {f'{name}, ' if name else ''}{where}{near}"


def distinct(rows):
    found, seen = [], set()
    for row in sorted(rows, key=lambda entry: entry["time_utc"] or ""):
        key = (row["time_utc"], round(row["latitude"], 4), round(row["longitude"], 4), row["place"])
        if key not in seen:
            seen.add(key)
            found.append(row)
    return found


def together(rows_by_phone, tools):
    lines, phones = [], list(rows_by_phone)
    for index, first in enumerate(phones):
        for second in phones[index + 1:]:
            pairs = []
            for row_a in rows_by_phone[first]:
                for row_b in rows_by_phone[second]:
                    minutes = abs((tools.timeframe.local(row_a["time_utc"]) - tools.timeframe.local(row_b["time_utc"])).total_seconds()) / 60
                    distance = haversine_km(row_a["latitude"], row_a["longitude"], row_b["latitude"], row_b["longitude"])
                    if distance <= TOGETHER_KM and minutes <= TOGETHER_MIN:
                        pairs.append((minutes, distance, row_a, row_b))
            for minutes, distance, row_a, row_b in sorted(pairs, key=lambda pair: pair[:2])[:3]:
                weak = " (co najmniej jedna pozycja z bufora Map)" if BUFFER in (row_a["category"], row_b["category"]) else ""
                lines.append(f"- {first} {tools.timeframe.text(row_a['time_utc'])} i {second} {tools.timeframe.text(row_b['time_utc'])}: "
                             f"{distance * 1000:.0f} m od siebie, {minutes:.0f} min różnicy{weak}")
    return lines


def answer(question, tools):
    plain = analysis.strip_pl(question)
    if not QUESTION.search(plain):
        return None
    codes, persons = tools.codes_in(question), people.mentioned(question, tools.phones, tools.owner_list())
    owned = [phone for phone in tools.phones if any(person["keys"] & set(tools.owner_of(phone["name"])["numbers"]) for person in persons)]
    outsiders = [person["name"] for person in persons if not any(person["keys"] & set(tools.owner_of(phone["name"])["numbers"]) for phone in tools.phones)]
    if outsiders and not owned and not codes:
        return (f"Nie mam telefonu tej osoby ({', '.join(outsiders)}), więc jej położenia nie da się odczytać. "
                "Znane są tylko pozycje telefonów w sprawie. O miejscach mówią najwyżej wiadomości – zapytaj np. „Co pisał(a) " + outsiders[0] + "?”.")
    phones = [phone for phone in tools.phones if codes & tools.codes_in(phone["name"]) or phone in owned] or tools.phones
    frame = tools.timeframe
    limited = bool(frame.period or frame.hours)
    parts, positions = [f"Miejsca telefonów{frame.describe()}."], {}
    head = len(parts)
    for phone in phones:
        rows, mentions = load(tools, phone)
        chosen = distinct([row for row in rows if (frame.contains(row["time_utc"]) if row["time_utc"] else not limited)])
        positions[phone["name"]] = [row for row in chosen if row["category"] in (DEVICE, BUFFER) and row["time_utc"]]
        parts.append(f"=== {phone['name']} – {tools.owner_name(phone['name'])}")
        for kind, title in TITLES.items():
            lines = [line(row, tools) for row in chosen if row["category"] == kind]
            if lines or kind == DEVICE:
                more = f"\n- … i {len(lines) - MAX_LINES} kolejnych" if len(lines) > MAX_LINES else ""
                parts.append(f"{title}: {len(lines)}\n" + ("\n".join(lines[:MAX_LINES]) + more if lines else "- brak odczytu w tym zakresie"))
        untimed = sum(1 for row in distinct(rows) if row["category"] == UNTIMED)
        if limited and untimed:
            parts.append(f"Ponadto {untimed} pozycji urządzenia bez czasu – nie wiadomo, czy z tego okresu.")
        suggested = sum(1 for row in chosen if row["category"] == SUGGESTED)
        if suggested:
            parts.append(f"Pominięto {suggested} miejsc podpowiedzianych lub wyświetlonych przez Mapy.")
        texts = [entry for entry in mentions if frame.contains(entry["time_utc"]) and (entry["time_utc"] or not limited)]
        if texts:
            parts.append("WZMIANKI W TEKSTACH I APLIKACJACH (wybrał model, to nie dowód obecności)\n" + "\n".join(
                f"- {frame.text(entry['time_utc'])}: {entry['place'] or entry['address']}"
                + (f" – „{analysis.clip(entry['quote'], 140)}”" if entry["quote"] else f" [{entry['source']}]") for entry in texts[:15]))
    if len(phones) > 1:
        lines = together(positions, tools)
        parts.insert(head, f"TELEFONY BLISKO SIEBIE (do {TOGETHER_KM * 1000:.0f} m i {TOGETHER_MIN} min)\n" + ("\n".join(lines) or "- nie znaleziono"))
    parts.append("Pozycja pokazuje telefon, nie osobę. Nazwa miejsca w pobliżu nie dowodzi wejścia do środka. Brak odczytu nie znaczy, że telefonu "
                 f"gdzieś nie było.\nOdpowiedź złożona przez kod z danych, bez udziału modelu (poza wzmiankami). Godziny w czasie telefonu ({frame.zone}).")
    return "\n\n".join(parts)
