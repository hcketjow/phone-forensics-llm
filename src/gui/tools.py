import json
import os
import re
from datetime import date

import requests

from gui import analysis, clusters, embeddings, periods
from ollama_env import estimate_tokens

MAX_ROUNDS = 4
MAX_ITEMS = 15
TEXT_CHARS = 180
PROMPT_BUDGET_TOKENS = 5800
SEMANTIC_TOP = 8
SEMANTIC_MIN_SCORE = 0.45
THREAT_QUESTION = re.compile(r"(?i)gro[zź]|zastrasz|szanta|n[eę]k|przemoc|zabi|pobi|straszy")
THREAT_TERMS = "zabije zabiję pożałujesz zniszczę dopadnę pobiję zabić groźba grożę"
THREAT_EXAMPLES = ["przysięgam że cię zabiję", "pożałujesz tego", "jeszcze cię dopadnę", "zniszczę ci życie",
                   "uważaj na siebie bo będzie źle", "jak nie oddasz to zobaczysz"]
COUNT_QUESTION = re.compile(r"(?i)\bile\b|liczb|ilo[sś][cć]")
PLACE_QUESTION = re.compile(r"(?i)\bgdzie\b|miejsc|lokaliz|przebywa")
NAME_IN_QUESTION = re.compile(r"\b([A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]{2,}(?:\s+[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]{2,})?)")
QUESTION_WORDS = {"Czy", "Kim", "Kto", "Gdzie", "Ile", "Co", "Jak", "Kiedy", "Dlaczego", "Jakie", "Jaki", "Jaka", "Który",
                  "Która", "Które", "Pokaż", "Podaj", "Wymień", "Opisz", "Sprawdź", "Znajdź"}
LINK_QUESTION = re.compile(r"(?i)kontakt|powi[aą]za|zwi[aą]z|komunik|zna(ją|li)")
CALL_QUESTION = re.compile(r"(?i)po[lł][aą]cze|dzwoni|rozmow\w* telefon")
DIRECTIONS = {"sent": "wysłana przez właściciela telefonu", "received": "odebrana przez właściciela telefonu",
              "outgoing": "wychodzące", "incoming": "przychodzące", "missed": "nieodebrane"}
DOMAIN_TABLES = {"wiadomosci": "wiadomości", "polaczenia": "połączenia", "nagrania": "nagrania", "zdjecia": "zdjęcia",
                 "miejsca": "miejsca", "osoby": "osoby", "strony": "odwiedzone strony"}


def tool(name, description, properties, required=()):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": list(required)}}}


DATE = {"type": "string", "description": "data w formacie RRRR-MM-DD"}
PHONE = {"type": "string", "description": "nazwa telefonu w sprawie (np. A22); puste = wszystkie telefony"}
DEFINITIONS = [
    tool("szukaj", "Wyszukuje słowa w treści wiadomości, transkrypcji nagrań, tekstach ze zdjęć i znaleziskach agentów. "
         "Zwraca pasujące rekordy z identyfikatorami źródeł.",
         {"fraza": {"type": "string", "description": "słowa do wyszukania, bez dat"}, "telefon": PHONE, "od": DATE, "do": DATE},
         ["fraza"]),
    tool("osoba", "Zwraca wszystko, co wiadomo o osobie: nazwy, numery, e-maile, liczbę wiadomości i połączeń w każdym telefonie.",
         {"kto": {"type": "string", "description": "imię, nazwisko, pseudonim, numer telefonu lub e-mail"}}, ["kto"]),
    tool("rozmowa", "Zwraca wiadomości i połączenia z daną osobą w kolejności czasu.",
         {"kto": {"type": "string", "description": "imię, nazwa kontaktu, numer lub e-mail"}, "telefon": PHONE, "od": DATE, "do": DATE},
         ["kto"]),
    tool("miejsca", "Zwraca miejsca, w których był telefon (połączone pozycje GPS i nazwy miejsc), z datami pobytu.",
         {"nazwa": {"type": "string", "description": "nazwa miejsca lub ulicy; puste = najczęstsze miejsca"}, "telefon": PHONE,
          "od": DATE, "do": DATE}),
    tool("os_czasu", "Zwraca wszystkie zdarzenia z telefonów w podanym okresie: wiadomości, połączenia, pozycje, strony, nagrania.",
         {"od": DATE, "do": DATE, "telefon": PHONE}, ["od"]),
    tool("powiazania", "Zwraca dowody powiązań między telefonami w sprawie: bezpośrednią komunikację, wspólne kontakty i wspólne miejsca.",
         {}),
    tool("policz", "Liczy rekordy danego rodzaju, opcjonalnie z frazą i okresem.",
         {"co": {"type": "string", "enum": list(DOMAIN_TABLES)}, "fraza": {"type": "string"}, "telefon": PHONE, "od": DATE, "do": DATE},
         ["co"]),
]


def clip(text, limit=TEXT_CHARS):
    return analysis.clip(text, limit)


class CaseTools:
    def __init__(self, case, endpoint=None):
        self.case, self.endpoint = case, endpoint
        self.phones = [phone for phone in case["phones"] if phone.get("db_path") and os.path.exists(phone["db_path"])]
        span = analysis.case_range(self.phones)
        self.first, self.last = span["first"], span["last"]
        self.sources = {}
        self.calls = []
        self._network = None

    def network(self):
        if self._network is None:
            self._network = clusters.contact_network(self.phones)
        return self._network

    def own_numbers(self):
        return {node["own_number"]: node["label"] for node in self.network()["nodes"] if node["kind"] == "phone" and node.get("own_number")}

    def selected(self, name):
        if not name:
            return self.phones
        wanted = analysis.strip_pl(name).replace(" ", "")
        chosen = [phone for phone in self.phones if wanted in analysis.strip_pl(phone["name"]).replace(" ", "")]
        return chosen or self.phones

    def fix_date(self, value):
        if not value:
            return None
        match = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", str(value))
        if not match:
            detected = periods.detect(str(value), int((self.last or "2026")[:4]), margin_days=0)
            return detected[0] if detected else None
        year, month, day = (int(part) for part in match.groups())
        years = {int(self.first[:4]), int(self.last[:4])} if self.first and self.last else set()
        if years and year not in years:
            year = max(years)
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None

    def period(self, start, end):
        start, end = self.fix_date(start), self.fix_date(end)
        if not start and not end:
            return None
        return (start or self.first, end or start or self.last)

    def cite(self, phone, kind, time_utc, who, text):
        number = len(self.sources) + 1
        self.sources[number] = {"telefon": phone, "rodzaj": kind, "czas": time_utc, "kto": who, "tekst": clip(text, 160)}
        return f"#{number}"

    def item(self, phone, kind, time_utc, who, text, **extra):
        return {"_source": (phone, kind, time_utc, who, text), "telefon": phone, "rodzaj": kind,
                "czas_utc": time_utc or "bez czasu", "kto": who or "", "tekst": clip(text), **extra}

    def shown(self, items):
        result = []
        for entry in items:
            entry = dict(entry)
            source = entry.pop("_source", None)
            result.append({"zrodlo": self.cite(*source), **entry} if source else entry)
        return result

    def run(self, name, arguments):
        arguments = arguments if isinstance(arguments, dict) else {}
        handler = getattr(self, f"tool_{name}", None)
        if handler is None:
            return {"blad": f"nie ma narzędzia {name}"}
        try:
            result = handler(**{key: value for key, value in arguments.items() if isinstance(key, str)})
        except TypeError as error:
            result = {"blad": f"złe argumenty: {error}"}
        self.calls.append({"name": name, "arguments": arguments})
        return result

    def tool_szukaj(self, fraza="", telefon=None, od=None, do=None, przyklady=None):
        phones, period = self.selected(telefon), self.period(od, do)
        keyword_hits = analysis.snippets(phones, fraza, limit=200, period=period)
        keyword_keys = {(entry["phone"], entry.get("artifact")) for entry in keyword_hits}
        items = analysis.text_items(phones, period)
        scored = []
        if items and self.endpoint and embeddings.available(self.endpoint):
            order, scores = embeddings.rank(fraza, list(przyklady or []), items, self.endpoint)
            for index in order:
                key = (items[index]["phone"], items[index].get("artifact"))
                score = float(scores[index]) + (0.1 if key in keyword_keys else 0)
                if score >= SEMANTIC_MIN_SCORE or key in keyword_keys:
                    scored.append((score, items[index], key in keyword_keys))
            scored.sort(key=lambda entry: -entry[0])
            method = "słowa i znaczenie (embeddingi)"
        else:
            text_keys = {(item["phone"], item.get("artifact")) for item in items}
            scored = [(0, entry, True) for entry in keyword_hits if (entry["phone"], entry.get("artifact")) in text_keys]
            method = "słowa"
        found, seen = [], set()
        for score, entry, by_keyword in scored[:MAX_ITEMS]:
            seen.add((entry["phone"], entry.get("artifact")))
            text = entry.get("text") or ""
            if entry.get("translated_text") and entry["translated_text"] != text:
                text += f" [tłumaczenie: {entry['translated_text']}]"
            found.append(self.item(entry["phone"], entry["kind"], entry.get("time_utc"), entry.get("who"), text,
                                   kierunek=DIRECTIONS.get(entry.get("direction") or "", ""),
                                   dopasowanie="słowa" if by_keyword else "znaczenie"))
        for entry in keyword_hits:
            if len(found) >= MAX_ITEMS + 4:
                break
            if entry["kind"] in ("połączenie", "obraz") and (entry["phone"], entry.get("artifact")) not in seen:
                found.append(self.item(entry["phone"], entry["kind"], entry.get("time_utc"), entry.get("who"), entry.get("text") or ""))
        for entry in analysis.index_hits(phones, fraza, period, limit=3):
            found.append(self.item(entry["phone"], f"znalezisko agenta ({entry['domain']})", entry.get("time_utc"), "", entry["text"]))
        if not found:
            return {"fraza": fraza, "okres": period, "liczba": 0, "wyniki": [], "uwaga": "brak pasujących rekordów"}
        return {"fraza": fraza, "okres": period, "metoda": method, "liczba": len(found), "wyniki": self.shown(found)}

    def identities(self, who):
        who_plain, number = analysis.strip_pl(who).strip(), analysis.number_key(who)
        result = []
        for phone in self.phones:
            with analysis.open_ro(phone["db_path"]) as db:
                if not analysis.has_table(db, "agent_tozsamosci"):
                    continue
                for row in db.execute("SELECT * FROM agent_tozsamosci"):
                    row = dict(row)
                    haystack = analysis.strip_pl(" ".join(str(row.get(key) or "") for key in ("label", "names", "emails", "handles")))
                    digits = re.sub(r"\D", "", f"{row.get('phones') or ''} {row.get('handles') or ''}")
                    if (number and number in digits) or (who_plain and len(who_plain) >= 3 and who_plain in haystack):
                        result.append((phone, row))
        return result

    def keys_for(self, who):
        keys, names = set(), set()
        for _, row in self.identities(who):
            keys.update(part.strip()[-9:] for part in str(row.get("phones") or "").split("|") if part.strip())
            names.update(part.strip() for part in str(row.get("names") or "").split("|") if part.strip())
        if analysis.number_key(who):
            keys.add(analysis.number_key(who))
        for number, phone_name in self.own_numbers().items():
            if analysis.strip_pl(who) in analysis.strip_pl(phone_name):
                keys.add(number)
        names.add(who.strip())
        return keys, {name for name in names if len(name) >= 3}

    def tool_osoba(self, kto=""):
        found = []
        for phone, row in self.identities(kto):
            found.append({"telefon": phone["name"], "nazwa": row.get("label"), "inne_nazwy": row.get("names"),
                          "numery": row.get("phones"), "emaile": row.get("emails"), "loginy": row.get("handles"),
                          "wiadomosci": row.get("messages") or 0, "polaczenia": row.get("calls") or 0,
                          "pierwszy_kontakt_utc": row.get("first_utc"), "ostatni_kontakt_utc": row.get("last_utc"),
                          "zrodlo": self.cite(phone["name"], "tożsamość (agent)", row.get("first_utc"), row.get("label"),
                                              f"numery {row.get('phones')}; e-maile {row.get('emails')}")})
        own = [{"numer": number, "to_jest_telefon": phone_name, "dowod": f"numer {number} występuje w danych tej osoby, "
                f"a ten sam numer ma telefon {phone_name} (wykryte po identycznych wiadomościach w obu telefonach)"}
               for number, phone_name in self.own_numbers().items()
               if any(number in re.sub(r"\D", "", f"{entry.get('numery') or ''} {entry.get('loginy') or ''}") for entry in found)]
        if not found:
            return {"kto": kto, "wyniki": [], "uwaga": "nie znaleziono takiej osoby w tabelach agentów"}
        findings = [f"Numer lub identyfikator osoby „{kto}” zawiera numer …{entry['numer']}, czyli numer telefonu "
                    f"{entry['to_jest_telefon']} w tej sprawie. Ta osoba to najpewniej właściciel (użytkownik) telefonu "
                    f"{entry['to_jest_telefon']}." for entry in own]
        return {"kto": kto, **({"ustalenie": findings, "dowod_ustalenia": own} if own else {}), "wyniki": found[:10]}

    def tool_rozmowa(self, kto="", telefon=None, od=None, do=None):
        keys, names = self.keys_for(kto)
        names_plain = {analysis.strip_pl(name) for name in names}
        period = self.period(od, do)
        found = []
        for phone in self.selected(telefon):
            with analysis.open_ro(phone["db_path"]) as db:
                rows = []
                if analysis.has_table(db, "messages"):
                    translated = analysis.col(db, "messages", "translated_text")
                    rows += [("wiadomość", row) for row in db.execute(
                        f"SELECT time_utc, direction, contact, contact_name, body AS text, {translated} FROM messages")]
                if analysis.has_table(db, "calls"):
                    rows += [("połączenie", row) for row in db.execute(
                        "SELECT time_utc, direction, number AS contact, contact_name, "
                        "'połączenie ' || COALESCE(duration_s, 0) || ' s' AS text, NULL AS translated_text FROM calls")]
            for kind, row in rows:
                matches = analysis.number_key(row["contact"]) in keys or analysis.strip_pl(row["contact_name"] or "") in names_plain
                if not matches or (period and not periods.in_period(row["time_utc"], period)):
                    continue
                text = row["text"] or ""
                if row["translated_text"] and row["translated_text"] != text:
                    text += f" [tłumaczenie: {row['translated_text']}]"
                found.append(self.item(phone["name"], kind, row["time_utc"], row["contact_name"] or row["contact"], text,
                                       kierunek=DIRECTIONS.get(row["direction"] or "", row["direction"] or "")))
        found.sort(key=lambda entry: entry["czas_utc"])
        if not found:
            return {"kto": kto, "okres": period, "liczba": 0, "wyniki": [], "uwaga": "brak wiadomości i połączeń z tą osobą"}
        shown = found if len(found) <= MAX_ITEMS else found[:8] + found[-(MAX_ITEMS - 8):]
        return {"kto": kto, "okres": period, "liczba": len(found), "pokazano": len(shown), "wyniki": self.shown(shown),
                **({"uwaga": f"pokazano pierwsze 8 i ostatnie {MAX_ITEMS - 8}; zawęź okres, aby zobaczyć resztę"} if len(found) > MAX_ITEMS else {})}

    def tool_miejsca(self, nazwa="", telefon=None, od=None, do=None):
        phone_words = {analysis.strip_pl(word) for phone in self.phones for word in re.findall(r"\w+", phone["name"])}
        original = re.findall(r"\w+", analysis.strip_pl(nazwa or ""))
        if not telefon and any(word in phone_words for word in original):
            telefon = next(word for word in original if word in phone_words)
        nazwa = " ".join(word for word in original
                         if word not in phone_words and not re.match(r"(wlascic|telefon|uzytkown|osob|a\d+$)", word))
        period, wanted = self.period(od, do), nazwa
        found = []
        for phone in self.selected(telefon):
            with analysis.open_ro(phone["db_path"]) as db:
                if not analysis.has_table(db, "agent_miejsca"):
                    continue
                places = [dict(row) for row in db.execute("SELECT * FROM agent_miejsca ORDER BY records DESC")]
                visits = [dict(row) for row in db.execute(
                    "SELECT time_utc, place, address, latitude, longitude, reliability, source, cluster_id FROM agent_lokalizacje")]
            for place in places:
                if wanted and wanted not in analysis.strip_pl(f"{place['label']} {place.get('names') or ''}"):
                    continue
                times = [visit for visit in visits if visit["cluster_id"] == place["id"] and visit["time_utc"]
                         and (not period or periods.in_period(visit["time_utc"], period))]
                if period and not times:
                    continue
                found.append({"zrodlo": self.cite(phone["name"], "miejsce (agent)", place["first_utc"], place["label"],
                                                  f"{place['records']} wpisów; źródła: {place.get('sources')}"),
                              "telefon": phone["name"], "miejsce": place["label"], "inne_nazwy": place.get("names"),
                              "wspolrzedne": [place["latitude"], place["longitude"]] if place["latitude"] is not None else None,
                              "wpisow": place["records"], "dni": place["days"], "wiarygodnosc": place["reliability"],
                              "pobyty_utc": sorted({visit["time_utc"][:16] for visit in times})[:12]})
        if not found:
            return {"nazwa": nazwa, "okres": period, "wyniki": [], "uwaga": "brak takich miejsc w danych"}
        return {"nazwa": nazwa, "okres": period, "wyniki": found[:15]}

    def tool_os_czasu(self, od=None, do=None, telefon=None):
        period = self.period(od, do)
        if not period:
            return {"blad": "podaj datę od (RRRR-MM-DD)"}
        found = []
        for phone in self.selected(telefon):
            with analysis.open_ro(phone["db_path"]) as db:
                queries = [("wiadomość", "messages", "SELECT time_utc, direction, COALESCE(contact_name, contact) AS who, body AS text FROM messages"),
                           ("połączenie", "calls", "SELECT time_utc, direction, COALESCE(contact_name, number) AS who, "
                            "'połączenie ' || COALESCE(duration_s, 0) || ' s' AS text FROM calls"),
                           ("pozycja", "agent_lokalizacje", "SELECT time_utc, NULL AS direction, '' AS who, "
                            "COALESCE(place, address, latitude || ', ' || longitude) AS text FROM agent_lokalizacje"),
                           ("strona", "agent_przegladanie", "SELECT time_utc, NULL AS direction, '' AS who, "
                            "COALESCE(search_term, title, url) AS text FROM agent_przegladanie"),
                           ("nagranie", "transcriptions", "SELECT file_time_utc AS time_utc, NULL AS direction, name AS who, text FROM transcriptions")]
                for kind, table, query in queries:
                    if not analysis.has_table(db, table):
                        continue
                    for row in db.execute(query):
                        if row["time_utc"] and periods.in_period(row["time_utc"], period):
                            found.append(self.item(phone["name"], kind, row["time_utc"], row["who"], row["text"] or "",
                                                   kierunek=DIRECTIONS.get(row["direction"] or "", "")))
        found.sort(key=lambda entry: entry["czas_utc"])
        if not found:
            return {"okres": period, "liczba": 0, "wyniki": [], "uwaga": "brak zdarzeń w tym okresie"}
        shown = found[:25]
        return {"okres": period, "liczba": len(found), "pokazano": len(shown), "wyniki": self.shown(shown),
                **({"uwaga": "pokazano 25 pierwszych; zawęź okres"} if len(found) > 25 else {})}

    def tool_powiazania(self):
        network = self.network()
        names = {phone["id"]: phone["name"] for phone in self.phones}
        direct = [{"telefony": f"{names[link['phone_a']]} ↔ {names[link['phone_b']]}", "identycznych_wiadomosci": link["count"],
                   "numery_telefonow": {names[link["phone_a"]]: f"…{link['number_of_a_in_b'] or '?'}",
                                        names[link["phone_b"]]: f"…{link['number_of_b_in_a'] or '?'}"},
                   "ustalenie": f"Telefony {names[link['phone_a']]} i {names[link['phone_b']]} komunikowały się bezpośrednio: "
                                f"{link['count']} wiadomości wysłanych w jednym i odebranych w drugim.",
                   "przyklady": self.shown([self.item(example["from"], "wiadomość (w obu telefonach)", example["time_utc"], example["from"], example["text"])
                                            for example in link["examples"][:3]])} for link in network["direct"]]
        shared = [{"kontakt": node["label"], "numer": node["key"], "telefonow": node["phones"], "wiadomosci_i_polaczenia": node["interactions"]}
                  for node in network["nodes"] if node.get("shared")]
        places = [{"miejsce_a": f"{entry['phone_a']}: {entry['cluster_a']['label']}", "miejsce_b": f"{entry['phone_b']}: {entry['cluster_b']['label']}",
                   "odleglosc_m": round(entry["distance_km"] * 1000), "wspolne_dni": entry["common_dates"]}
                  for entry in clusters.shared_clusters(self.phones)[:10]]
        source = self.cite("sprawa", "powiązania (wyliczone automatycznie)", None, "", f"{len(direct)} bezpośrednich, {len(shared)} wspólnych kontaktów")
        return {"zrodlo": source, "bezposrednia_komunikacja": direct, "wspolne_kontakty": shared, "wspolne_miejsca": places,
                "pominiete_numery_uslugowe": network["skipped_service"]}

    def tool_policz(self, co="wiadomosci", fraza="", telefon=None, od=None, do=None):
        period = self.period(od, do)
        stems = analysis.keywords(fraza)[0] if fraza else []
        sql = {"wiadomosci": ("messages", "time_utc", "body"), "polaczenia": ("calls", "time_utc", "number"),
               "nagrania": ("transcriptions", "file_time_utc", "text"), "zdjecia": ("image_analysis", "file_time_utc", "description"),
               "miejsca": ("agent_miejsca", "first_utc", "label"), "osoby": ("agent_tozsamosci", "first_utc", "label"),
               "strony": ("agent_przegladanie", "time_utc", "url")}.get(co)
        if not sql:
            return {"blad": f"nieznany rodzaj {co}"}
        table, time_column, text_column = sql
        per_phone = {}
        for phone in self.selected(telefon):
            with analysis.open_ro(phone["db_path"]) as db:
                if not analysis.has_table(db, table):
                    continue
                count = 0
                for time_utc, text in db.execute(f"SELECT {time_column}, {text_column} FROM {table}"):
                    if period and not periods.in_period(time_utc, period):
                        continue
                    if stems and not any(stem in analysis.strip_pl(text) for stem in stems):
                        continue
                    count += 1
                per_phone[phone["name"]] = count
        source = self.cite("sprawa", f"liczba: {DOMAIN_TABLES.get(co, co)}", None, "", json.dumps(per_phone, ensure_ascii=False))
        return {"zrodlo": source, "co": DOMAIN_TABLES.get(co, co), "fraza": fraza, "okres": period, "liczba_w_telefonach": per_phone,
                "razem": sum(per_phone.values())}


def case_header(case, tools):
    lines = [f"Sprawa: {case['name']}. {analysis.clip(case.get('description') or '', 300)}",
             f"Dane w telefonach obejmują okres {tools.first} – {tools.last} (czas UTC). Dzisiejsza data: {date.today().isoformat()}.",
             "Telefony w sprawie:"]
    for phone in tools.phones:
        lines.append(f"- {phone['name']}: {phone['relation_label']}" + (f"; notatka śledczego: {phone['note']}" if phone.get("note") else ""))
    return "\n".join(lines)


def check_citations(text, tools):
    cited = {int(number) for match in re.finditer(r"#(\d+)", text) for number in [match.group(1)]}
    unknown = sorted(number for number in cited if number not in tools.sources)
    known = sorted(number for number in cited if number in tools.sources)
    return known, unknown


def sources_footer(numbers, tools):
    if not numbers:
        return ""
    lines = []
    for number in numbers:
        source = tools.sources[number]
        who = f" · {source['kto']}" if source.get("kto") else ""
        lines.append(f"#{number} {source['telefon']} · {source['rodzaj']} · {source['czas'] or 'bez czasu'}{who}: „{source['tekst']}”")
    return "\n\nŹródła:\n" + "\n".join(lines)


ARGUMENTS = ("fraza", "kto", "nazwa", "telefon", "od", "do", "co")
PLAN_ROUNDS = 2


def plan_schema(minimum):
    call = {"type": "object", "required": ["narzedzie", *ARGUMENTS], "properties": {
        "narzedzie": {"type": "string", "enum": [definition["function"]["name"] for definition in DEFINITIONS]},
        **{argument: {"type": "string", "maxLength": 120} for argument in ARGUMENTS}}}
    return {"type": "object", "required": ["wywolania"], "properties": {
        "wywolania": {"type": "array", "minItems": minimum, "maxItems": 4, "items": call}}}


def tool_catalog():
    lines = []
    for definition in DEFINITIONS:
        function = definition["function"]
        arguments = ", ".join(function["parameters"]["properties"]) or "bez argumentów"
        lines.append(f"- {function['name']}({arguments}): {function['description']}")
    return "\n".join(lines)


def ask_json(endpoint, model, prompt, schema, options):
    response = requests.post(f"{endpoint}/api/chat", json={
        "model": model, "messages": [{"role": "user", "content": prompt}], "stream": False, "format": schema,
        "options": {**options, "temperature": 0}}, timeout=600)
    response.raise_for_status()
    return json.loads(response.json()["message"]["content"])


def ask_text(endpoint, model, prompt, options):
    response = requests.post(f"{endpoint}/api/chat", json={
        "model": model, "messages": [{"role": "user", "content": prompt}], "stream": False, "options": options}, timeout=600)
    response.raise_for_status()
    return response.json()["message"]["content"]


def describe_call(name, arguments):
    shown = ", ".join(f"{key}={value!r}" for key, value in (arguments or {}).items() if value)
    return f"{name}({shown})"


def is_empty(result):
    if not isinstance(result, dict) or "blad" in result:
        return True
    if "wyniki" in result:
        return not result["wyniki"]
    if "bezposrednia_komunikacja" in result:
        return not (result["bezposrednia_komunikacja"] or result["wspolne_kontakty"] or result["wspolne_miejsca"])
    return False


def compact(result):
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def answer(case, question, history, rules, endpoint, model, options, emit):
    tools = CaseTools(case, endpoint)
    dialog = "\n".join(f"{'Śledczy' if message['role'] == 'user' else 'Asystent'}: {analysis.clip(message['content'], 500)}"
                       for message in history)
    header = case_header(case, tools) + (f"\n\nDOTYCHCZASOWA ROZMOWA:\n{dialog}" if dialog else "")
    results, done = [], set()

    def execute(name, arguments, extra=None):
        allowed = next((set(definition["function"]["parameters"]["properties"]) for definition in DEFINITIONS
                        if definition["function"]["name"] == name), None)
        if allowed is None:
            return
        arguments = {key: str(value).strip() for key, value in arguments.items() if key in allowed and str(value or "").strip()}
        signature = (name, tuple(sorted(arguments.items())))
        if signature in done:
            return
        done.add(signature)
        emit(status=f"Sprawdzam w danych: {describe_call(name, arguments)}…")
        results.append({"narzedzie": describe_call(name, arguments), "wynik": tools.run(name, {**arguments, **(extra or {})})})

    stems = analysis.keywords(question)[0]
    asked_period = periods.detect(question, int((tools.last or "2026")[:4]), margin_days=0)
    dates = {"od": asked_period[0], "do": asked_period[1]} if asked_period else {}
    phone_hint = next((phone["name"] for phone in tools.phones
                       if re.search(r"(?i)\b" + re.escape(re.sub(r".*\((\w+)\).*", r"\1", phone["name"])) + r"\b", question)), None)
    if THREAT_QUESTION.search(question):
        execute("szukaj", {"fraza": THREAT_TERMS, **({"telefon": phone_hint} if phone_hint else {})}, {"przyklady": THREAT_EXAMPLES})
    if COUNT_QUESTION.search(question):
        execute("policz", {"co": "polaczenia" if CALL_QUESTION.search(question) else "wiadomosci", **dates})
    if PLACE_QUESTION.search(question):
        execute("miejsca", {**dates, **({"telefon": phone_hint} if phone_hint else {})})
    if asked_period and not COUNT_QUESTION.search(question):
        execute("os_czasu", {**dates, **({"telefon": phone_hint} if phone_hint else {})})
    for name in NAME_IN_QUESTION.findall(question):
        words = [word for word in name.split() if word not in QUESTION_WORDS]
        if words and not any(analysis.strip_pl(" ".join(words)) in analysis.strip_pl(phone["name"]) for phone in tools.phones):
            execute("osoba", {"kto": " ".join(words)})
    if LINK_QUESTION.search(question) and len(tools.phones) > 1:
        execute("powiazania", {})
    if stems and not results:
        execute("szukaj", {"fraza": " ".join(stems)})
    for round_number in range(PLAN_ROUNDS):
        emit(status=f"Bielik planuje, co sprawdzić w danych ({round_number + 1}/{PLAN_ROUNDS})…")
        seen = "\n".join(f"{entry['narzedzie']} → {analysis.clip(compact(entry['wynik']), 900)}" for entry in results)
        prompt = (f"{header}\n\nNARZĘDZIA DO DANYCH TELEFONÓW:\n{tool_catalog()}\n\n"
                  + (f"WYNIKI DOTYCHCZASOWYCH SPRAWDZEŃ (skrót):\n{seen}\n\n" if seen else "")
                  + f"PYTANIE ŚLEDCZEGO: {question}\n\n"
                  + ("Wypisz wywołania narzędzi (1–4), które dostarczą danych potrzebnych do odpowiedzi. Nie odpowiadaj "
                     "na pytanie. Argumenty, które nie dotyczą danego narzędzia, zostaw puste. Daty w formacie RRRR-MM-DD "
                     f"z okresu danych ({tools.first} – {tools.last}). W argumencie fraza podawaj same słowa kluczowe "
                     "(także ich odmiany i synonimy, np. groźby: zabiję, pożałujesz, zniszczę)."
                     if round_number == 0 else
                     "Czy do pełnej i pewnej odpowiedzi potrzebne są jeszcze inne sprawdzenia (np. rozmowa z osobą, "
                     "która się pojawiła, albo zdarzenia z konkretnego dnia)? Wypisz je; jeśli wyniki wystarczą, zwróć pustą listę."))
        try:
            plan = ask_json(endpoint, model, prompt, plan_schema(1 if round_number == 0 else 0), options)
        except (requests.RequestException, ValueError, KeyError) as error:
            emit(status=f"Plan nie powiódł się ({error}) – używam wyszukiwania słów z pytania")
            break
        calls = [call for call in plan.get("wywolania", []) if isinstance(call, dict)]
        if not calls:
            break
        for call in calls:
            execute(call.get("narzedzie"), call)
    if not results:
        execute("szukaj", {"fraza": question})
    emit(status="Bielik pisze odpowiedź na podstawie wyników…")
    empty = [entry["narzedzie"] for entry in results if is_empty(entry["wynik"])]
    useful = [entry for entry in results if not is_empty(entry["wynik"])]

    def render():
        blocks = [f"{entry['narzedzie']}:\n{compact(entry['wynik'])}" for entry in useful]
        if empty:
            blocks.append("Sprawdzone bez wyników (to nie jest dowód, że czegoś nie było): " + "; ".join(empty))
        return "\n\n".join(blocks)
    evidence = render()
    while estimate_tokens(evidence) > PROMPT_BUDGET_TOKENS - estimate_tokens(rules) - 600 and len(useful) > 1:
        useful.pop()
        evidence = render()
    prompt = (f"ZASADY:\n{rules}\n\n{header}\n\nWYNIKI NARZĘDZI (jedyne źródło wiedzy o danych):\n{evidence}\n\n"
              f"PYTANIE ŚLEDCZEGO: {question}\n\nOdpowiedz wyłącznie na podstawie wyników narzędzi, ze źródłami [#n].")
    text = ask_text(endpoint, model, prompt, options).strip()
    known, unknown = check_citations(text, tools)
    notes = []
    if unknown:
        notes.append(f"Uwaga: odpowiedź powołuje się na nieistniejące źródła ({', '.join(f'#{number}' for number in unknown)}) – "
                     "te fragmenty mogą być nieprawdziwe.")
    if not known and not re.search(r"(?i)nie znalaz|brak danych|nie ma (w danych|informacji)", text):
        notes.append("Uwaga: odpowiedź nie wskazuje żadnego źródła – traktuj ją jako niepotwierdzoną.")
    checked = "; ".join(describe_call(call["name"], call["arguments"]) for call in tools.calls)
    footer = sources_footer(known, tools) + (f"\n\nSprawdzone w danych: {checked}" if checked else "")
    return text + ("\n\n" + "\n".join(notes) if notes else "") + footer
