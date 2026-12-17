import re

import requests

from contact_names import number_key
from enums import Direction
from gui import analysis, people, records
from ollama_env import token_batches

MESSAGES_QUESTION = re.compile(r"\b(na|od|do|po)?pisa\w*|\bwiadomosc\w*|\bsms\w*")
CALLS_QUESTION = re.compile(r"\b(za|od|prze|wy)?dzwoni\w*|polaczen|rozmow\w* telefon")
SUMMARY_QUESTION = re.compile(r"o czym\b|stresc|podsumuj|jaka (byla )?(relacja|znajomosc)|czego dotycz")
TOPIC = re.compile(r"^\s*o (jak|kim|ktor|co\b)|^\s*(jak(?!ie wiadomosc)|czy|dlaczego|na ktor|skad|po co)|(pisa\w*|wiadomosc\w*|sms\w*) (?:\w+ ){0,3}o (?!godz|\d)|grozi|grozb|gdzie|dlaczego|jaki jest numer|czy (kto|w|s)")
COUNT = re.compile(r"\bile\b|liczb")
CALL_STATES = {Direction.MISSED: "nieodebrane", Direction.REJECTED: "odrzucone", Direction.INCOMING: "przychodzące", Direction.OUTGOING: "wychodzące",
               Direction.BLOCKED: "zablokowane"}
NOT_NAMES = {"whatsapp", "sms", "mms", "utc", "samsung", "telefon", "messenger", "bielik"}
OUTGOING = (Direction.SENT, Direction.OUTGOING)
INCOMING = (Direction.RECEIVED, Direction.INCOMING, Direction.MISSED, Direction.REJECTED, Direction.BLOCKED)
MAX_LIST, SUMMARY_TOKENS, MAX_PARTS, SAME_MESSAGE_S = 100, 2300, 15, 10
BY_CODE = "Odpowiedź złożona przez kod z danych, bez udziału modelu. Godziny w czasie telefonu ({zone})."


def by_code(tools):
    return BY_CODE.format(zone=tools.timeframe.zone)


def load(tools, table):
    found = []
    own, lids = tools.own_numbers(), {}
    for phone in tools.phones:
        lids.update(records.lids(phone["db_path"]))
    for phone in tools.phones:
        facts = tools.owner_of(phone["name"])
        owner = (next(iter(facts["numbers"]), f"telefon:{phone['name']}"), tools.owner_name(phone["name"]))
        for row in (records.messages if table == "messages" else records.calls)(phone["db_path"]):
            key = number_key(row["contact"], lids)
            other = (key or f"nadawca:{row['contact']}", row["contact_name"] or (tools.owner_name(own[key]) if key in own else None)
                     or row["contact"] or "nieznany")
            sides = {"sender": owner, "receiver": other} if row["direction"] in OUTGOING else {"sender": other, "receiver": owner}
            if row["direction"] not in OUTGOING + INCOMING:
                sides["sender"] = (f"nieustalony:{other[0]}", f"autor nieustalony (rozmowa: {other[1]})")
            found.append({**row, **sides, "phones": [phone["name"]]})
    found.sort(key=lambda record: record["time_utc"] or "")
    unique = []
    for record in found:
        moment = tools.timeframe.local(record["time_utc"])
        twin = next((other for other in reversed(unique[-30:]) if table == "messages" and moment and record["body"]
                     and other["body"] == record["body"] and record["phones"][0] not in other["phones"]
                     and other["sender"][0] == record["sender"][0] and other["receiver"][0] == record["receiver"][0]
                     and abs((moment - tools.timeframe.local(other["time_utc"])).total_seconds()) <= SAME_MESSAGE_S), None)
        if twin:
            twin["phones"].append(record["phones"][0])
        else:
            unique.append(record)
    return unique


def select(entries, persons, tools, roles=True):
    chosen = []
    for record in entries:
        sides = {record["sender"][0], record["receiver"][0]}
        fits = tools.timeframe.contains(record["time_utc"])
        for person in persons:
            if not roles or person["role"] in ("z", "ze", "a", "i", "miedzy"):
                fits = fits and bool(person["keys"] & sides)
            else:
                fits = fits and record["receiver" if person["role"] in ("do", "na") else "sender"][0] in person["keys"]
        if fits:
            chosen.append(record)
    return chosen


def line(record, tools, calls=False):
    what = (f"{CALL_STATES.get(record['direction'], record['direction'])}, {record['duration_s'] or 0} s" if calls
            else f"„{analysis.clip(record['body'], 500)}”" if record["body"] else f"[załącznik: {record['attachment'] or 'bez treści'}]")
    return f"- {tools.timeframe.text(record['time_utc'])}: {record['sender'][1]} → {record['receiver'][1]}: {what}"


def listing(question, tools, calls):
    persons = tools.mentioned(question)
    plain = analysis.strip_pl(question)
    if re.search(r"miedzy|ze soba|nawzajem|z kim|wymieni", plain):
        for person in persons:
            person["role"] = "z"
    codes = tools.codes_in(question)
    chosen = select(load(tools, "calls" if calls else "messages"), persons, tools, roles=not calls)
    if codes:
        chosen = [record for record in chosen if any(codes & tools.codes_in(name) for name in record["phones"])]
    scope = ", ".join(person["name"] for person in persons)
    title = f"{'Połączenia w rejestrze telefonów' if calls else 'Wiadomości'}{': ' + scope if scope else ''}{tools.timeframe.describe()} – razem {len(chosen)}"
    if not chosen:
        return f"{title}. W danych nie znalazłem pasujących wpisów.\n\n{by_code(tools)}"
    senders = {}
    for record in chosen:
        pair = f"{record['sender'][1]} → {record['receiver'][1]}"
        senders[pair] = senders.get(pair, 0) + 1
    parts = [title, "Kto do kogo: " + "; ".join(f"{pair}: {count}" for pair, count in sorted(senders.items(), key=lambda item: -item[1])[:25])]
    if not COUNT.search(plain):
        parts.append("\n".join(line(record, tools, calls) for record in chosen[:MAX_LIST]))
        if len(chosen) > MAX_LIST:
            parts.append(f"Pokazano {MAX_LIST} najwcześniejszych z {len(chosen)}. Podaj dzień, porę dnia albo osobę, aby zobaczyć resztę.")
    note = "Rozmowy głosowe w komunikatorach mogą być poza rejestrem. To samo połączenie może być w dwóch telefonach. " if calls else ""
    return "\n\n".join(parts) + "\n\n" + note + by_code(tools)


def summary(question, tools, ask_model, emit):
    persons = tools.mentioned(question)
    if not persons and not tools.timeframe.period:
        return None
    chosen = [record for record in select(load(tools, "messages"), persons, tools, roles=False) if record["body"]]
    scope = f"{' i '.join(person['name'] for person in persons) or 'wszystkie rozmowy'}{tools.timeframe.describe()}"
    if not chosen:
        return f"W danych nie znalazłem wiadomości: {scope}."
    numbered = list(enumerate(chosen, 1))
    parts = token_batches(numbered, lambda item: f"[{item[0]}] " + line(item[1], tools), 80, SUMMARY_TOKENS)
    if len(parts) > MAX_PARTS:
        return f"Do streszczenia jest {len(chosen)} wiadomości ({scope}). To za dużo naraz – podaj krótszy okres lub osobę."
    schema = {"type": "object", "required": ["punkty"], "properties": {"punkty": {"type": "array", "minItems": 1, "maxItems": 6, "items": {
        "type": "object", "required": ["tekst", "zrodla"], "properties": {"tekst": {"type": "string", "maxLength": 260},
                                                                          "zrodla": {"type": "array", "minItems": 1, "maxItems": 6, "items": {"type": "integer"}}}}}}}
    output, cited, read, failed = [], set(), 0, []
    for number, part in enumerate(parts, 1):
        emit(status=f"Bielik czyta całą rozmowę: część {number}/{len(parts)}…")
        numbers = {index for index, _ in part}
        span = f"{tools.timeframe.text(part[0][1]['time_utc'])[:16]} – {tools.timeframe.text(part[-1][1]['time_utc'])[:16]}"
        prompt = ("Streść po polsku poniższy fragment wiadomości w 1–6 punktach: tematy, ustalenia, spotkania, konflikty, groźby i obelgi "
                  "(zawsze je wymień). Autorem jest osoba przed strzałką. Pisz tylko to, co jest w wiadomościach; przy każdym punkcie "
                  "podaj numery wiadomości, z których wynika.\n\n" + "\n".join(f"[{index}] {line(record, tools)}" for index, record in part))
        try:
            points = ask_model(prompt, schema).get("punkty", [])
        except (requests.RequestException, ValueError, KeyError):
            failed.append(span)
            continue
        read += len(part)
        kept = [(point["tekst"].strip(), sorted(set(point["zrodla"]) & numbers)) for point in points if set(point.get("zrodla") or ()) & numbers]
        cited.update(index for _, indexes in kept for index in indexes)
        output.append(f"{span}\n" + "\n".join(f"- {text} {' '.join(f'[#{index}]' for index in indexes)}" for text, indexes in kept))
    header = f"Streszczenie ({scope}). Bielik przeczytał {read} z {len(chosen)} wiadomości z treścią (bez samych załączników)."
    warning = f"\nUwaga: nie udało się przeczytać części: {'; '.join(failed)}." if failed else ""
    sources = "\n".join(f"#{index} {line(record, tools)[2:]}" for index, record in numbered if index in cited)
    return (f"{header}{warning}\n\n" + "\n\n".join(output) + f"\n\nŹródła:\n{sources}\n\nStreszczenie napisał model – sprawdź je ze źródłami. "
            f"Godziny w czasie telefonu ({tools.timeframe.zone}).")


def unknown_names(question, tools):
    known = tools.known_people()
    parts = [part for names in known.values() for name in names for part in people.NAME_WORD.findall(name)]
    words = re.findall(r"(?<!^)(?<![.?!] )\b[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]{2,}", question.strip())
    words += [word for word in people.NAME_WORD.findall(question) if people.RELATION.match(analysis.strip_pl(word)) or any(kin.match(analysis.strip_pl(word)) for kin in people.KIN)]
    return [word for word in dict.fromkeys(words) if analysis.strip_pl(word) not in NOT_NAMES and not any(people.same_name(word, part) for part in parts)]


def answer(question, tools, ask_model, emit):
    plain = analysis.strip_pl(question)
    if not any(pattern.search(plain) for pattern in (SUMMARY_QUESTION, CALLS_QUESTION, MESSAGES_QUESTION)):
        return None
    missing = unknown_names(question, tools)
    if missing:
        return (f"W kontaktach i rozmowach telefonów w sprawie nie ma osoby o nazwie: {', '.join(missing)}. Sprawdź pisownię albo podaj numer. "
                "Aby znaleźć to imię w treści wiadomości, zapytaj np. „Co wiadomo o: " + missing[0] + "”.")
    if SUMMARY_QUESTION.search(plain):
        return summary(question, tools, ask_model, emit)
    if CALLS_QUESTION.search(plain):
        return listing(question, tools, True)
    if MESSAGES_QUESTION.search(plain) and not TOPIC.search(plain):
        return listing(question, tools, False)
    return None
