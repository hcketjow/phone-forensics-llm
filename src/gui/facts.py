import re

from gui import analysis, clusters, people, records, talks

LINKS = re.compile(r"telefon\w* .*(kontakt|komunik|powiaz|zwiaz|lacz|znaj)|powiazan|wspoln\w* (kontakt|numer|znajom)")
PERSON = re.compile(r"z kim .*(?:kontaktow|mial\w* kontakt|utrzymyw|znal\w* sie)|^(kim|kto to) (jest|byl)|^kto to |jaki (jest |ma )?numer(?! rejestr| konta| buta| domu| pokoju| lini| autobus)|podaj numer(?! rejestr| konta)|co wiadomo o|dane kontaktowe")
CONTACTS = re.compile(r"\b(?:ile|liczb\w*|kto|jakie|jacy|jakich|kogo|lista|liste|wymien|wypisz|pokaz|wszys\w*|kim|z kim)\b.*\b(?:kontak\w*|uczestni\w*|rozmowc\w*|ksiazc\w* adres\w*|ksiazk\w* adres\w*)"
                      r"|\b(?:ile|jakie|jacy|wymien|wypisz|lista|liste|wszys\w*)\b.*\b(?:osob\w*|osoby|ludzi|numer(?:y|ow))\b")
NOT_CONTACTS = re.compile(r"zdjec|obraz|grozi|grozb|pisal|pisala|wiadomosc|dzwoni|polaczen|wspoln|\bze soba|kontaktowal")
SERVICE_SENDER = re.compile(r"(?i)^(?:play|alert rcb|samsung|\d{1,6}|0@s\.whatsapp\.net|nieznany|autor nieustalony.*)$")
SEARCHES = re.compile(r"^(?:czego|co|jakie|ktore|pokaz|wymien|ile)\b.*(?:szuka\w*|wyszuk\w*)")
COUNTS = ((r"zdjec|obraz", lambda path: len(records.images(path)), "zdjęcia i obrazy"),
          (r"nagran", lambda path: records.count(path, "media", "metoda LIKE '%whisper%'"), "nagrania"),
          (r"stron", lambda path: records.count(path, "przegladanie", "rodzaj = 'odwiedziny'"), "wpisy historii przeglądarki"),
          (r"aplikac", lambda path: records.count(path, "aktywnosc", "rodzaj = 'zainstalowana aplikacja'"), "zainstalowane aplikacje"))


def links(tools):
    network = clusters.contact_network(tools.phones)
    names = {phone["id"]: phone["name"] for phone in tools.phones}
    lines = []
    for link in network["direct"]:
        first_phone, second_phone = names[link["phone_a"]], names[link["phone_b"]]
        lines.append(f"{first_phone} ({tools.owner_name(first_phone)}) i {second_phone} ({tools.owner_name(second_phone)}) komunikowały się bezpośrednio: "
                     f"{link['count']} wiadomości o tej samej treści wysłanych w jednym i odebranych w drugim, "
                     f"{link['calls']} połączeń w rejestrze {first_phone}.")
        lines += [f"- {example['time']}, z telefonu {example['from']}: „{example['text']}”" for example in link["examples"][:3]]
    shared = [node for node in network["nodes"] if node.get("shared")]
    lines.append("Wspólne kontakty z wymianą wiadomości lub połączeń: " + ("; ".join(f"{node['label']} ({node['key']})" for node in shared) or "brak"))
    if not network["direct"]:
        lines.insert(0, "Nie znalazłem bezpośredniej komunikacji między telefonami.")
    return "\n".join(lines)


def person(entry, tools):
    written, calls = talks.load(tools, "messages"), talks.load(tools, "calls")
    keys = entry["keys"]
    owned = next((phone["name"] for phone in tools.phones if keys & set(tools.owner_of(phone["name"])["numbers"])), None)
    labels = sorted({f"„{label}” w {phone['name']}" for phone in tools.phones for key, info in records.identifiers(phone["db_path"]).items()
                     if key in keys for label in info["labels"] if not clusters.GENERIC_CONTACT_LABEL.match(analysis.strip_pl(label.strip()))})
    lines = [f"{entry['name']}, numer: {', '.join(sorted(keys))}"]
    if owned:
        lines.append(f"- użytkownik telefonu {owned} według kont i numeru")
    if labels:
        lines.append("- zapisany(-a) jako: " + ", ".join(labels))
    partners = {}
    for record in written + calls:
        for mine, other in ((record["sender"], record["receiver"]), (record["receiver"], record["sender"])):
            if mine[0] in keys:
                counts = partners.setdefault(other[1], [0, 0, 0, record["time_utc"], record["time_utc"]])
                if record in calls:
                    counts[2] += 1
                else:
                    counts[0 if mine is record["sender"] else 1] += 1
                counts[3], counts[4] = min(counts[3] or "9", record["time_utc"] or "9"), max(counts[4] or "", record["time_utc"] or "")
    service = [name for name in partners if SERVICE_SENDER.match(name)]
    for name, (sent, received, number, first, last) in sorted(((name, counts) for name, counts in partners.items() if name not in service), key=lambda item: -sum(item[1][:3]))[:12]:
        lines.append(f"- {entry['name']} i {name}: wiadomości wysłane przez {entry['name']}: {sent}, wiadomości odebrane: {received}, połączenia w rejestrach: {number}; "
                     f"okres {tools.timeframe.text(first)} – {tools.timeframe.text(last)}")
    if service:
        lines.append(f"- Nadawcy usługowi i bez nazwy (nie osoby): {', '.join(service)}")
    return "\n".join(lines)


def contact_rows(phone, tools):
    saved, unnamed, service = {}, {}, set()
    for key, info in records.identifiers(phone["db_path"]).items():
        names = sorted(label for label in info["labels"] if "@" not in label and not clusters.GENERIC_CONTACT_LABEL.match(analysis.strip_pl(label.strip())))
        if clusters.service_identifier(info) or info["contact"] and not names:
            service.update(info["labels"])
        elif key in tools.owner_of(phone["name"])["numbers"]:
            continue
        elif names:
            saved[key] = (names, info["messages"], info["calls"], info["contact"])
        else:
            unnamed[key] = (sorted(info["raw"]), info["messages"], info["calls"])
    for name, value in records.contacts(phone["db_path"]):
        if name and not analysis.number_key(value) and not any(name in names for names, *_ in saved.values()) and "@" not in name:
            service.add(name)
    senders = {row["contact"] for row in records.messages(phone["db_path"]) if row["contact"] and not analysis.number_key(row["contact"])}
    return saved, unnamed, service, senders


def contacts(question, tools):
    codes, parts, people_found, numbers_found = tools.codes_in(question), [], {}, set()
    for phone in tools.phones:
        if codes and not codes & tools.codes_in(phone["name"]):
            continue
        saved, unnamed, service, senders = contact_rows(phone, tools)
        people_found.update({key: names[0] for key, (names, *_) in saved.items()})
        numbers_found.update(unnamed)
        lines = [f"{phone['name']} (użytkownik: {tools.owner_name(phone['name'])})", f"W kontaktach telefonu {phone['name']} (użytkownik: {tools.owner_name(phone['name'])}) zapisane osoby: {len(saved)} ({', '.join(sorted(names[0] for names, *_ in saved.values())) or 'brak'})"]
        lines += [f"- {', '.join(names)}, {key}: {messages} wiadomości, {calls} połączeń" for key, (names, messages, calls, _) in sorted(saved.items(), key=lambda item: -item[1][1])]
        lines.append(f"Numery bez nazwy w telefonie {phone['name']}, z którymi była wymiana: {len(unnamed)}")
        lines += [f"- {', '.join(raw)}: {messages} wiadomości, {calls} połączeń" for raw, messages, calls in unnamed.values()]
        lines.append(f"Wpisy usługowe i techniczne (nie osoby): {', '.join(sorted(service)) or 'brak'}")
        if senders:
            lines.append(f"Nadawcy usługowi SMS i WhatsApp: {', '.join(sorted(senders))}")
        parts.append("\n".join(lines))
    owners_found = [f"{tools.owner_name(phone['name'])} ({phone['name']})" for phone in tools.phones if not codes or codes & tools.codes_in(phone["name"])]
    summary = (f"W kontaktach telefonów łącznie ({', '.join(phone['name'] for phone in tools.phones if not codes or codes & tools.codes_in(phone['name']))}) różnych osób: "
               f"{len(people_found)} ({', '.join(sorted(people_found.values())) or 'brak'})\nRóżnych numerów bez nazwy łącznie: {len(numbers_found)}\nUżytkownicy telefonów: {', '.join(owners_found)}")
    return summary + "\n\n" + "\n\n".join(parts) + "\n\nOsoby wymienione tylko z imienia w treści wiadomości nie są kontaktami i tu ich nie ma."


def searches(question, tools):
    codes, persons, parts = tools.codes_in(question), people.mentioned(question, tools.phones, tools.owner_list()), []
    for phone in tools.phones:
        if codes and not codes & tools.codes_in(phone["name"]):
            continue
        if persons and not any(entry["keys"] & set(tools.owner_of(phone["name"])["numbers"]) for entry in persons):
            continue
        rows = [(row["aplikacja"] or "przeglądarka", row["time_utc"], row["fraza"]) for row in records.read(phone["db_path"], "przegladanie", "rodzaj = 'wyszukiwanie' AND fraza IS NOT NULL")]
        rows += [("Mapy", row["time_utc"], row["nazwa"]) for row in records.read(phone["db_path"], "miejsca", "zrodlo LIKE '%search history%' AND nazwa IS NOT NULL")]
        found = {}
        for source, time_utc, phrase in sorted(rows, key=lambda row: row[1] or ""):
            if tools.timeframe.contains(time_utc):
                found.setdefault((source, phrase), []).append(time_utc)
        lines = [f"{phone['name']} ({tools.owner_name(phone['name'])}) – wyszukiwane frazy: {len(found)}"]
        lines += [f"- {tools.timeframe.text(times[0])} ({source}): „{phrase}”" + (f" – {len(times)} razy" if len(times) > 1 else "") for (source, phrase), times in found.items()]
        parts.append("\n".join(lines))
    return "\n\n".join(parts) or None


def answer(question, tools):
    plain = analysis.strip_pl(question).strip()
    end = "\n\n" + talks.BY_CODE.format(zone=tools.timeframe.zone)
    if CONTACTS.search(plain) and not NOT_CONTACTS.search(plain) and not people.mentioned(question, tools.phones, tools.owner_list()):
        return contacts(question, tools) + end
    if len(tools.phones) > 1 and LINKS.search(plain):
        return links(tools) + end
    if SEARCHES.search(plain):
        found = searches(question, tools)
        if found:
            return found + end
    if PERSON.search(plain):
        found = people.mentioned(question, tools.phones, tools.owner_list())
        if found:
            extra = "\n\nRelację poznasz pytaniem „O czym … rozmawiał(a) z …?”." if PERSON.match(plain) else ""
            return "\n\n".join(person(entry, tools) for entry in found) + extra + end
    if re.search(r"\bile\b|liczb", plain):
        counter = next(((number, label) for pattern, number, label in COUNTS if re.search(pattern, plain)), None)
        if counter:
            codes = tools.codes_in(question)
            lines = [f"- {phone['name']}: {counter[0](phone['db_path'])}" for phone in tools.phones if not codes or codes & tools.codes_in(phone["name"])]
            return f"{counter[1]} (wszystkie, bez podziału na okres):\n" + "\n".join(lines) + end
    return None
