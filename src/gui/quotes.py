import re

from agent_fields import normalized
from gui import analysis, people, records, talks, traces

IN_QUOTES = re.compile(r"[\"„”“»«]\s*([^\"„”“»«]{2,}?)\s*[\"„”“»«]|(?:^|\s)'([^']{2,})'")
WROTE = re.compile(r"(?i)\b(?:kto|kiedy|komu|do kogo|gdzie)\b.*?\b(?:na|od|do)?(?:pisał\w*|pisal\w*|wysłał\w*|wyslal\w*|powiedział\w*|powiedzial\w*|użył\w*|uzyl\w*|pada|padł\w*|padl\w*)\b(?:\s+(?:wiadomość|wiadomosc|sms\w*|słow\w*|slow\w*|tekst|treść|tresc|to|coś takiego))*\s*[:,]?\s*(.+?)\s*\??$")
ABOUT_TEXT = re.compile(r"(?:kto|kiedy|komu|kogo|gdzie|znajdz|pokaz|pisa|wysla|slow|wiadomosc|tekst|tresc|cytat|fraz)")
MAX_LINES = 40


def wanted(question):
    quoted = [first or second for first, second in IN_QUOTES.findall(question)]
    if quoted:
        return [text for text in quoted if normalized(text)], True
    match = WROTE.search(question)
    text = match.group(1).strip() if match else ""
    return ([text], False) if len(text) >= 12 and len(text.split()) >= 3 else ([], False)


def matches(text, values):
    sought = normalized(text)
    return any(sought in normalized(value) or analysis.strip_pl(sought) in analysis.strip_pl(normalized(value)) for value in values if value)


def unknown_numbers(entries, tools):
    known = people.known_people(tools.phones, tools.owner_list())
    return list(dict.fromkeys(record["sender"][1] for record in entries if record["sender"][0] not in known and re.fullmatch(r"\d{9}", record["sender"][0])))


def answer(question, tools):
    texts, explicit = wanted(question)
    if not texts or not ABOUT_TEXT.search(analysis.strip_pl(question)):
        return None
    messages = [record for record in talks.load(tools, "messages") if record["body"] and all(matches(text, (record["body"], record["translated_text"])) for text in texts)]
    others = [item for item in records.texts(tools.phones) if all(matches(text, (item["text"], item["translated_text"])) for text in texts)]
    traces_found = [(phone, row, line) for phone in tools.phones for domain, line in (("schowek", traces.clipboard_line), ("poczta", traces.mail_line))
                    for row in records.read(phone["db_path"], domain) if all(matches(text, (row["tresc"], row.get("temat"))) for text in texts)]
    end = "\n\n" + talks.BY_CODE.format(zone=tools.timeframe.zone)
    label = ", ".join(f"„{text}”" for text in texts)
    if not messages and not others and not traces_found:
        return f"W żadnej wiadomości, nagraniu, schowku, poczcie ani odczytanym tekście z obrazu nie ma fragmentu {label}." + end if explicit else None
    lines = [f"Fragment {label}: {len(messages)} wiadomości, {len(others)} nagrań i tekstów z obrazów"]
    lines += [talks.line(record, tools) for record in messages[:MAX_LINES]]
    if len(messages) > MAX_LINES:
        lines.append(f"Pokazano {MAX_LINES} z {len(messages)}.")
    lines += [f"- {tools.timeframe.text(item['time_utc'])}: {item['kind']} {item['who']} w {item['phone']}, autor nieustalony" for item in others[:MAX_LINES]]
    if not messages and any(row.get("pakiet") for _, row, _ in traces_found):
        lines.append("Tego tekstu nie ma w żadnej wysłanej ani odebranej wiadomości; jest tylko w schowku.")
    lines += [f"- {line(row, phone, tools)}" for phone, row, line in traces_found[:MAX_LINES]]
    if any(row.get("pakiet") for _, row, _ in traces_found):
        lines.append(traces.CLIPBOARD_NOTE)
    numbers = unknown_numbers(messages, tools)
    if numbers:
        lines.append(f"\nNumer {', '.join(numbers)} nie ma nazwy w kontaktach.")
    return "\n".join(lines) + end
