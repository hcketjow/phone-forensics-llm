import re

from gui import analysis, clusters, people, talks

LINKS = re.compile(r"telefon\w* .*(kontakt|komunik|powiaz|zwiaz|lacz|znaj)|powiazan|wspoln\w* (kontakt|numer|znajom)")
PERSON = re.compile(r"^(kim|kto to) (jest|byl)|^kto to |jaki (jest |ma )?numer(?! rejestr| konta| buta| domu| pokoju| lini| autobus)|podaj numer(?! rejestr| konta)|co wiadomo o|dane kontaktowe")
COUNTS = ((r"zdjec|obraz", "image_analysis", "zdjęcia i obrazy"), (r"nagran", "transcriptions", "nagrania"), (r"kontakt", "contacts", "wpisy w kontaktach"),
          (r"stron", "browser_history", "wpisy historii przeglądarki"), (r"aplikac", "installed_apps", "zainstalowane aplikacje"))


def links(tools):
    network = clusters.contact_network(tools.phones)
    names = {phone["id"]: phone["name"] for phone in tools.phones}
    lines = []
    for link in network["direct"]:
        a, b = names[link["phone_a"]], names[link["phone_b"]]
        lines.append(f"{a} ({tools.owner_name(a)}) i {b} ({tools.owner_name(b)}) komunikowały się bezpośrednio: {link['count']} wiadomości o tej samej treści "
                     f"wysłanych w jednym i odebranych w drugim, {link['calls']} połączeń w rejestrze {a}.")
        lines += [f"- {tools.timeframe.text(example['time_utc'])}, z telefonu {example['from']}: „{example['text']}”" for example in link["examples"][:3]]
    shared = [node for node in network["nodes"] if node.get("shared")]
    lines.append("Wspólne kontakty z wymianą wiadomości lub połączeń: " + ("; ".join(f"{node['label']} ({node['key']})" for node in shared) or "brak"))
    if not network["direct"]:
        lines.insert(0, "Nie znalazłem bezpośredniej komunikacji między telefonami.")
    return "\n".join(lines)


def person(entry, tools):
    records, calls = talks.load(tools, "messages"), talks.load(tools, "calls")
    keys = entry["keys"]
    owned = next((phone["name"] for phone in tools.phones if keys & set(tools.owner_of(phone["name"])["numbers"])), None)
    labels = sorted({f"„{label}” w {phone['name']}" for phone in tools.phones for key, info in analysis.identifiers(phone["db_path"]).items()
                     if key in keys for label in info["labels"] if not clusters.GENERIC_CONTACT_LABEL.match(analysis.strip_pl(label.strip()))})
    lines = [f"{entry['name']}, numer: {', '.join(sorted(keys))}"]
    if owned:
        lines.append(f"- użytkownik telefonu {owned} według kont i numeru")
    if labels:
        lines.append("- zapisany(-a) jako: " + ", ".join(labels))
    partners = {}
    for record in records + calls:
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


def answer(question, tools):
    plain = analysis.strip_pl(question).strip()
    end = "\n\n" + talks.BY_CODE.format(zone=tools.timeframe.zone)
    if len(tools.phones) > 1 and LINKS.search(plain):
        return links(tools) + end
    if PERSON.search(plain):
        found = people.mentioned(question, tools.phones, tools.owner_list())
        if found:
            extra = "\n\nRelację poznasz pytaniem „O czym … rozmawiał(a) z …?”." if PERSON.match(plain) else ""
            return "\n\n".join(person(entry, tools) for entry in found) + extra + end
    if re.search(r"\bile\b|liczb", plain):
        table = next(((name, label) for pattern, name, label in COUNTS if re.search(pattern, plain)), None)
        if table:
            codes, lines = tools.codes_in(question), []
            for phone in tools.phones:
                if codes and not codes & tools.codes_in(phone["name"]):
                    continue
                with analysis.open_ro(phone["db_path"]) as db:
                    if analysis.has_table(db, table[0]):
                        where = " WHERE img_w IS NOT NULL" if table[0] == "image_analysis" else ""
                        lines.append(f"- {phone['name']}: {db.execute(f'SELECT COUNT(*) FROM {table[0]}{where}').fetchone()[0]}")
            return f"{table[1]} (wszystkie, bez podziału na okres):\n" + "\n".join(lines) + end
    return None
