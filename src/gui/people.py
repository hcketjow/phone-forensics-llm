import re

from contact_names import number_key
from gui import analysis, clusters, owners, records

ENDINGS = {"", "a", "e", "i", "y", "o", "u", "owi", "em", "iem", "ie", "ii", "ia", "ego", "emu", "im"}
KIN = tuple(re.compile(rf"(?:{pattern})$") for pattern in (
    r"mam[aeyo]|mamie|mamus\w*|matk\w*|matc\w*|mother|mum|mom", r"tat[aeyo]|tacie|tatus\w*|ojciec|ojc\w*|dad", r"siostr\w*", r"brat(?:a|u|em|owi|ci\w*)?|bracie",
    r"babci\w*|babuni\w*", r"dziadek|dziadk\w*|dziadzi\w*", r"maz|mez(?:a|owi|em)|mezu", r"zon(?:a|y|ie|e|o)", r"cioc\w*|ciotk\w*|ciotc\w*", r"wuj(?:ek|k\w*|a|owi|em)?",
    r"cork\w*|corc\w*|coreczk\w*", r"syn(?:a|owi|em|ek|k\w*)?"))
RELATION = re.compile(r"(?:szef|koleg|kolez|chlopak|dziewczyn|partner|sasiad|lekarz|przyjaci|kochan(?:ek|k)|narzecz|kuzyn|wspollokator|klient|prezes|kierowni)\w*$")
NAME_WORD = re.compile(r"[^\W\d_]+")


def same_name(word, name):
    word, name = analysis.strip_pl(word), analysis.strip_pl(name)
    if word == name:
        return True
    if any(pattern.match(word) and pattern.match(name) for pattern in KIN):
        return True
    stem = name[:-1] if name[-1:] in "aeoy" else name
    return len(stem) >= 4 and word.startswith(stem) and word[len(stem):] in ENDINGS


def known_people(phones, owner_list):
    people = {}
    for phone in phones:
        for key, info in records.identifiers(phone["db_path"]).items():
            if not clusters.service_identifier(info):
                people.setdefault(key, set()).update(label for label in info["labels"] if len(analysis.strip_pl(label)) >= 3
                                                     and not clusters.GENERIC_CONTACT_LABEL.match(analysis.strip_pl(label.strip())))
    for facts in owner_list:
        for key in facts["numbers"]:
            people.setdefault(key, set()).add(facts["name"])
    return {key: {name for name in names if name} for key, names in people.items() if any(names)}


def mentioned(question, phones, owner_list):
    people, found = known_people(phones, owner_list), []
    for match in NAME_WORD.finditer(question):
        if len(match.group(0)) < 3:
            continue
        keys = {key for key, names in people.items() for name in names for part in NAME_WORD.findall(name) if same_name(match.group(0), part)}
        if not keys:
            continue
        before = analysis.strip_pl(question[:match.start()]).split()
        if found and question[found[-1]["end"]:match.start()].strip() == "" and found[-1]["keys"] & keys:
            found[-1].update(keys=found[-1]["keys"] & keys, end=match.end())
        else:
            found.append({"keys": keys, "end": match.end(), "role": before[-1] if before else "", "start": match.start()})
    for match in re.finditer(r"(?i)(?:w[lł]a[sś]ciciel\w*|u[zż]ytkown\w*)\s+(?:telefonu\s+)?([a-z]{1,3} ?\d{1,3})|\b(na|z|do)\s+(?:telefonu?\s+)?([a-z]{1,3} ?\d{1,3})\b", question):
        code = analysis.strip_pl(match.group(1) or match.group(3)).replace(" ", "")
        before = analysis.strip_pl(question[:match.start()]).split()
        for facts in owner_list:
            if code in owners.model_codes(facts["phone"]):
                role = "do" if match.group(2) == "na" else "od" if match.group(2) == "z" else match.group(2) or (before[-1] if before else "")
                found.append({"keys": set(facts["numbers"]) or {f"telefon:{facts['phone']}"}, "end": match.end(), "role": role, "start": match.start()})
    for match in re.finditer(r"\+?\d[\d \-]{7,}\d", question):
        if key := number_key(match.group(0)):
            before = analysis.strip_pl(question[:match.start()]).split()
            role = "do" if before and before[-1] == "numerowi" else before[-2] if len(before) > 1 and before[-1].startswith("numer") else before[-1] if before else ""
            found.append({"keys": {key}, "end": match.end(), "role": role, "start": match.start(), "label": match.group(0).strip()})
    for entry in found:
        entry["name"] = next((facts["name"] for facts in owner_list if set(facts["numbers"]) & entry["keys"]), None) or " / ".join(
            sorted({sorted(people[key])[0] for key in entry["keys"] if key in people})) or entry.get("label") or "nieznana osoba"
    unique = []
    for entry in sorted(found, key=lambda item: item["start"]):
        if not any(entry["keys"] & other["keys"] for other in unique):
            unique.append(entry)
    return unique
