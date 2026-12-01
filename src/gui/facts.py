import re

from gui import analysis, clusters, people, records, talks

LINKS = re.compile(r"telefon\w* .*(kontakt|komunik|powiaz|zwiaz|lacz|znaj)|powiazan|wspoln\w* (kontakt|numer|znajom)")
PERSON = re.compile(r"^(kim|kto to) (jest|byl)|^kto to |jaki (jest |ma )?numer(?! rejestr| konta| buta| domu| pokoju| lini| autobus)|podaj numer(?! rejestr| konta)|co wiadomo o|dane kontaktowe")
SEARCHES = re.compile(r"^(?:czego|co|jakie|ktore|pokaz|wymien|ile)\b.*(?:szuka\w*|wyszuk\w*)")
COUNTS = ((r"zdjec|obraz", lambda path: len(records.images(path)), "zdjęcia i obrazy"),
          (r"nagran", lambda path: records.count(path, "media", "metoda LIKE '%whisper%'"), "nagrania"),
          (r"kontakt", lambda path: len(records.contacts(path)), "wpisy w kontaktach"),
          (r"stron", lambda path: records.count(path, "przegladanie", "rodzaj = 'odwiedziny'"), "wpisy historii przeglądarki"),
          (r"aplikac", lambda path: records.count(path, "aktywnosc", "rodzaj = 'zainstalowana aplikacja'"), "zainstalowane aplikacje"))


def links(tools):
    network = clusters.contact_network(tools.phones)
    names = {phone["id"]: phone["name"] for phone in tools.phones}
    lines = []
    for link in network["direct"]:
        a, b = names[link["phone_a"]], names[link["phone_b"]]
        lines.append(f"{a} ({tools.owner_name(a)}) i {b} ({tools.owner_name(b)}) komunikowały się bezpośrednio: {link['count']} wiadomości o tej samej treści "
                     f"wysłanych w jednym i odebranych w drugim, {link['calls']} połączeń w rejestrze {a}.")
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
    for name, (sent, received, number, first, last) in sorted(partners.items(), key=lambda item: -sum(item[1][:3]))[:12]:
        lines.append(f"- {name}: wysłane {sent}, odebrane {received}, połączenia {number}; {tools.timeframe.text(first)} – {tools.timeframe.text(last)}")
    return "\n".join(lines)


def searches(question, tools):
    codes, persons, parts = tools.codes_in(question), people.mentioned(question, tools.phones, tools.owner_list()), []
    for phone in tools.phones:
        if codes and not codes & tools.codes_in(phone["name"]):
            continue
        if persons and not any(entry["keys"] & set(tools.owner_of(phone["name"])["numbers"]) for entry in persons):
            continue
        rows = [("przeglądarka", row["time_utc"], row["fraza"]) for row in records.read(phone["db_path"], "przegladanie", "rodzaj = 'wyszukiwanie' AND fraza IS NOT NULL")]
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
