import re

from gui import analysis, people, records, talks

CLIPBOARD = re.compile(r"\bschowk\w*|\bschowek|\bskopiowa\w*|\bkopiowa\w*")
CHANGES = re.compile(r"\b(?:usun|skasowa|kasowa|edytowa|zedytowa|wycofa|poprawi)\w*.*\bwiadomosc|\bwiadomosc\w*.*\b(?:usun|skasowa|kasowa|edytowa|zedytowa|wycofa)|\bedycj\w*.*wiadomosc")
REACTIONS = re.compile(r"\breakcj\w*|\bzareagowa\w*|\breagowa\w*|\bserduszk\w*|\bpolubi\w*.*wiadomosc")
MAIL = re.compile(r"\bgmail\w*|\be-?mail\w*|\bmail\w*|\bpoczt[aeyo]\w*(?! glos)")
ADDRESS = re.compile(r"\b(?:jaki|adres)\w*\b.*\b(?:e-?mail|gmail)")
MAX_LINES = 60
CLIPBOARD_NOTE = "Schowek dowodzi, że tekst był w telefonie skopiowany z podanej aplikacji. Nie wynika z niego, kto go napisał ani czy został wysłany."
CHANGES_NOTE = "Usunąć lub edytować wiadomość mógł jej autor; treści sprzed usunięcia lub edycji nie ma w danych."


def moment(value, tools):
    return tools.timeframe.text(value)


def author(row, phone, tools):
    return tools.owner_name(phone["name"]) if row["kierunek"] == "sent" else row["nazwa_kontaktu"] or row["kontakt"] or "nieznany"


def clipboard_line(row, phone, tools):
    body = analysis.clip(row["tresc"], 400) if row["tresc"] else f"[{row['rodzaj'] or 'bez tekstu'}]"
    return f"{moment(row['time_utc'], tools)}: schowek telefonu {phone['name']} ({tools.owner_name(phone['name'])}), skopiowane z {row['pakiet'] or 'nieznanej aplikacji'}: „{body}”"


def change_line(row, phone, tools):
    what = f", obecna treść: „{analysis.clip(row['tresc'], 300)}”" if row["tresc"] else ""
    return (f"{moment(row['time_utc'], tools)[:16]}: {row['zdarzenie']} wiadomości WhatsApp, autor: {author(row, phone, tools)}, wiadomość z "
            f"{moment(row['wyslano_utc'], tools)[:16]}{what}")


def reaction_line(row, phone, tools):
    target = f"„{analysis.clip(row['tresc'], 200)}”" if row["tresc"] else "[załącznik]"
    return f"{moment(row['time_utc'], tools)[:16]}: {author(row, phone, tools)} – reakcja {row['reakcja'] or 'cofnięta'} na wiadomość {target}"


def merged(entries):
    found = {}
    for time_utc, text, phone in entries:
        found.setdefault((str(time_utc)[:16], text), [time_utc, text, []])[2].append(phone)
    return [f"{text} (zapis w telefonie: {', '.join(dict.fromkeys(phones))})" for _, text, phones in sorted(found.values(), key=lambda entry: entry[0] or "")]


def mail_line(row, phone, tools, length=160):
    body = analysis.clip(re.sub(r"\[\d+\]", " ", row["tresc"] or ""), length)
    return f"{moment(row['time_utc'], tools)}: Gmail, konto {row['konto']}, od {row['nadawca'] or 'nieznany'} do {row['odbiorca'] or 'nieznany'}, temat „{row['temat'] or 'brak'}”: {body}"


KINDS = {"schowek": ("Schowek", clipboard_line, CLIPBOARD_NOTE), "zmiany": ("Usunięte i edytowane wiadomości", change_line, CHANGES_NOTE),
         "reakcje": ("Reakcje na wiadomości", reaction_line, ""), "poczta": ("Poczta Gmail zapisana w telefonie", mail_line, "")}


def chosen_domains(plain):
    patterns = {"schowek": CLIPBOARD, "zmiany": CHANGES, "reakcje": REACTIONS, "poczta": MAIL}
    return [domain for domain, pattern in patterns.items() if pattern.search(plain) and not (domain == "poczta" and ADDRESS.search(plain))]


def answer(question, tools):
    plain = analysis.strip_pl(question)
    domains = chosen_domains(plain)
    if not domains:
        return None
    codes, persons = tools.codes_in(question), people.mentioned(question, tools.phones, tools.owner_list())
    parts = []
    for domain in domains:
        title, line, note = KINDS[domain]
        entries = []
        for phone in tools.phones:
            owned = set(tools.owner_of(phone["name"])["numbers"])
            if codes and not codes & tools.codes_in(phone["name"]):
                continue
            rows = [row for row in records.read(phone["db_path"], domain) if tools.timeframe.contains(row["time_utc"])]
            if persons and domain in ("schowek", "poczta") and not any(person["keys"] & owned for person in persons):
                continue
            if persons and domain in ("zmiany", "reakcje"):
                keys = set().union(*(person["keys"] for person in persons[:1]))
                rows = [row for row in rows if (owned if row["kierunek"] == "sent" else {analysis.number_key(row["kontakt"])}) & keys]
            entries += [(row["time_utc"], line(row, phone, tools), phone["name"]) for row in rows]
        lines = merged(entries) if domain in ("zmiany", "reakcje") else [text for _, text, _ in sorted(entries, key=lambda entry: entry[0] or "")]
        parts.append(f"{title}{tools.timeframe.describe()}: {len(lines)}\n" + "\n".join(f"- {text}" for text in lines[:MAX_LINES])
                     + (f"\nPokazano {MAX_LINES} z {len(lines)}." if len(lines) > MAX_LINES else "") + (f"\n{note}" if note else ""))
    return "\n\n".join(parts) + "\n\n" + talks.BY_CODE.format(zone=tools.timeframe.zone)


def documents(tools):
    seen = set()
    for phone in tools.phones:
        keys = tuple(tools.owner_of(phone["name"])["numbers"])
        for domain, label in (("schowek", "schowek"), ("zmiany", "usunięta lub edytowana wiadomość"), ("reakcje", "reakcja"), ("poczta", "poczta")):
            for row in records.read(phone["db_path"], domain):
                if domain == "schowek" and not row["tresc"]:
                    continue
                text = mail_line(row, phone, tools, 400) if domain == "poczta" else KINDS[domain][1](row, phone, tools)
                if text in seen:
                    continue
                seen.add(text)
                yield label, text, row["time_utc"], keys
