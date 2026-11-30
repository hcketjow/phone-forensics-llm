import json
import os
import re
import xml.etree.ElementTree as ElementTree

from adapters import PROJECT_DIR
from gui import analysis

PREFS = {"registration_jid": "numer rejestracji WhatsApp", "ph": "numer w ustawieniach WhatsApp",
         "push_name": "nazwa własnego profilu WhatsApp", "waxl_user_id": "identyfikator konta WhatsApp"}
PERSONAL_ACCOUNT = re.compile(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}")
OWNER_QUESTION = re.compile(
    r"do kogo nalez|czyj|kto (jest|byl\w*) (wlascic|uzytkown|posiadacz)|kto (uzywa|uzywal\w*|korzysta|korzystal\w*|ma|mial\w*) (z )?(telefon|a ?\d|numer)"
    r"|kim jest (wlascic|uzytkown)|(wlascicielem|wlascicielka|uzytkownikiem|uzytkowniczka) (jest|telefonu|a ?\d).*\?|jest (wlascicielem|wlascicielka|uzytkownikiem)"
    r"|(podaj|wskaz|ustal|kto to) .{0,12}wlascic|wlasciciel\w* telefonu to")
NOT_OWNER_QUESTION = re.compile(r"\b(gdzie|kiedy|ile|grozi\w*|pisa\w*|dzwoni\w*|spotka\w*|byl[ao]? (w|na|u))\b")


def whatsapp_prefs(db):
    if not analysis.has_table(db, "table_catalog"):
        return {}
    row = db.execute("SELECT db_file FROM table_catalog WHERE app = 'com.whatsapp' AND db_file LIKE '%/databases/%' LIMIT 1").fetchone()
    if not row:
        return {}
    path = row[0] if os.path.isabs(row[0]) else os.path.join(PROJECT_DIR, row[0])
    folder = os.path.join(os.path.dirname(os.path.dirname(path)), "shared_prefs")
    found = {}
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
        if not name.endswith(".xml"):
            continue
        try:
            root = ElementTree.parse(os.path.join(folder, name)).getroot()
        except (ElementTree.ParseError, OSError):
            continue
        for element in root.iter("string"):
            key = element.get("name")
            if key in PREFS and (element.text or "").strip():
                found.setdefault(key, (element.text.strip(), f"com.whatsapp/shared_prefs/{name}"))
    return found


def owner_facts(phone):
    facts = {"phone": phone["name"], "accounts": [], "numbers": {}, "profile_name": None, "lid": None}

    def number(value, source):
        key = analysis.number_key(value)
        if key:
            facts["numbers"].setdefault(key, []).append(source)

    with analysis.open_ro(phone["db_path"]) as db:
        if analysis.has_table(db, "accounts"):
            for name, kind in db.execute("SELECT DISTINCT name, type FROM accounts"):
                if PERSONAL_ACCOUNT.fullmatch(str(name or "").strip()):
                    facts["accounts"].append((name.strip(), kind))
        if analysis.has_table(db, "settings"):
            for value, artifact in db.execute("SELECT value, artifact FROM settings WHERE key = 'MyContactId'"):
                try:
                    number(json.loads(value).get("value"), f"numer własny w ustawieniach RCS ({artifact})")
                except (TypeError, ValueError, AttributeError):
                    continue
        prefs = whatsapp_prefs(db)
    for key in ("registration_jid", "ph"):
        if key in prefs:
            number(prefs[key][0], f"{PREFS[key]} ({prefs[key][1]})")
    if "push_name" in prefs:
        facts["profile_name"] = prefs["push_name"]
    if "waxl_user_id" in prefs and (match := re.search(r"(\d+):\d+@lid", prefs["waxl_user_id"][0])):
        facts["lid"] = match.group(1)
    return facts


def names_for(key, phones, skip_id=None):
    found = []
    for phone in phones:
        if phone["id"] == skip_id:
            continue
        info = analysis.identifiers(phone["db_path"]).get(key)
        for label in sorted(info["labels"]) if info else ():
            if analysis.strip_pl(label) not in ("komorka", "mobile", "telefon", "dom", "praca"):
                found.append((label, phone["name"]))
    return found


def owners(phones):
    result = []
    for phone in phones:
        facts = owner_facts(phone)
        facts["saved_as"] = [(key, label, where) for key in facts["numbers"] for label, where in names_for(key, phones, phone["id"])]
        facts["name"], facts["agreement"] = conclude(facts)
        result.append(facts)
    return result


def tokens(text):
    return {word for word in re.findall(r"[a-z]{3,}", analysis.strip_pl(text))}


def conclude(facts):
    candidates = [label for _, label, _ in facts["saved_as"]] + ([facts["profile_name"][0]] if facts["profile_name"] else [])
    emails = [account.split("@")[0] for account, _ in facts["accounts"]]
    best, sources = None, 0
    for candidate in candidates:
        words = tokens(candidate)
        agreeing = (any(words & tokens(label) for _, label, _ in facts["saved_as"])
                    + bool(facts["profile_name"] and words & tokens(facts["profile_name"][0]))
                    + any(words & tokens(email) for email in emails))
        if best is None or (agreeing, len(words)) > (sources, len(tokens(best))):
            best, sources = candidate, agreeing
    return best or (facts["accounts"][0][0] if facts["accounts"] else None), sources


def short(facts):
    if not facts["name"]:
        return "właściciel nieustalony"
    numbers = ", ".join(facts["numbers"]) or "numer nieznany"
    return f"{facts['name']} (numer {numbers}; konta: {', '.join(sorted({name for name, _ in facts['accounts']})) or 'brak'})"


def model_codes(phone_name):
    return {analysis.strip_pl(code) for code in re.findall(r"[A-Za-z]{1,3}\d{1,3}", phone_name)}


def is_owner_question(question, history=()):
    plain = analysis.strip_pl(question)
    if OWNER_QUESTION.search(plain) and not NOT_OWNER_QUESTION.search(plain):
        return True
    previous = [message["content"] for message in history if message["role"] == "user"]
    return (len(plain) <= 25 and bool(re.match(r"\s*(a|oraz|i)\b.*\b[a-z]{1,3} ?\d{1,3}\b", plain)) and bool(previous)
            and bool(OWNER_QUESTION.search(analysis.strip_pl(previous[-1]))))


def describe(facts):
    lines = []
    if not facts["name"]:
        return f"W danych telefonu {facts['phone']} nie znalazłem konta, numeru ani nazwy, które wskazywałyby właściciela."
    strength = {3: "trzy niezależne źródła są zgodne", 2: "dwa niezależne źródła są zgodne"}.get(facts["agreement"], "tylko jedno źródło")
    numbers = ", ".join(facts["numbers"])
    lines.append(f"Telefon {facts['phone']} należy według danych do: {facts['name']}" + (f", numer {numbers}" if numbers else "") + f" ({strength}).")
    lines.append("Dowody:")
    for name, kinds in sorted({name: [kind for other, kind in facts["accounts"] if other == name] for name, _ in facts["accounts"]}.items()):
        lines.append(f"- zalogowane konto: {name} ({', '.join(kinds)}) – tabela accounts")
    for key, sources in facts["numbers"].items():
        lines += [f"- {key}: {source}" for source in sources]
    if facts["profile_name"]:
        lines.append(f"- nazwa własnego profilu WhatsApp: „{facts['profile_name'][0]}” ({facts['profile_name'][1]})")
    lines += [f"- numer {key} jest zapisany w telefonie {where} jako „{label}”" for key, label, where in sorted(set(facts["saved_as"]))]
    return "\n".join(lines)


def number_owner(key, phones, known):
    for facts in known:
        if key in facts["numbers"]:
            return f"Numer {key} to numer własny telefonu {facts['phone']}.\n" + describe(facts)
    named = names_for(key, phones)
    if named:
        return f"Numer {key} nie jest numerem żadnego telefonu w sprawie. W danych jest zapisany jako:\n" + "\n".join(
            f"- „{label}” (telefon {where})" for label, where in sorted(set(named)))
    return f"W danych nie znalazłem nazwy przypisanej do numeru {key}."


def answer(question, phones):
    known = owners(phones)
    plain = analysis.strip_pl(question)
    numbers = [key for key in (analysis.number_key(part) for part in re.findall(r"\+?\d[\d\s\-]{7,}\d", question)) if key]
    if numbers:
        parts = [number_owner(key, phones, known) for key in dict.fromkeys(numbers)]
    else:
        asked = {code.replace(" ", "") for code in re.findall(r"\b[a-z]{1,3} ?\d{1,3}\b", plain)} - {"z24"}
        chosen = [facts for facts in known if asked & model_codes(facts["phone"])]
        missing = asked - set().union(*(model_codes(facts["phone"]) for facts in known)) if known else asked
        parts = [f"Telefonu {code.upper()} nie ma w tej sprawie." for code in sorted(missing)]
        parts += [describe(facts) for facts in (chosen if asked else known)]
    return "\n\n".join(parts) + ("\n\nDane wiążą konta i numery z telefonem. Nie dowodzą, kto fizycznie trzymał go w danej chwili."
                                 "\nOdpowiedź złożona przez kod z danych, bez udziału modelu.")
