import hashlib
import os
import re

from adapters import PROJECT_DIR
from gui import analysis, people, records, talks, threats

WORD = re.compile(r"\bzdjec|fotograf|\bfotk")
TAKEN = re.compile(r"\b(?:z?robi\w*|wykona\w*)\b")
SENT = re.compile(r"\b(?:wysl\w*|wysyl\w*)\b")
RECEIVED = re.compile(r"\b(?:odebr\w*|odbier\w*|dosta[lw]\w*|otrzym\w*)\b")
CONTENT = re.compile(r"\bna (?:tym|tych|zdjec)|widac|przedstawi|\bo czym\b")
EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic")
MAX_LINES = 40
CAMERA_NOTE = "Liczone są zdjęcia zachowane w katalogu aparatu (DCIM/Camera). Zdjęcia usunięte, przeniesione albo robione w innej aplikacji mogą tu nie być widoczne."
SHARED_NOTE = "Nadawca, odbiorca i godzina pochodzą z wiadomości, do której należy załącznik."


def description(image):
    text = f"opis automatyczny: {image['tlumaczenie'] or image['opis'] or 'brak'}"
    return text + (f"; obiekty: {image['obiekty']}" if image["obiekty"] else "")


def fingerprints(tools):
    found = {}
    for phone in tools.phones:
        for image in records.images(phone["db_path"]):
            path = records.file_path(image)
            try:
                with open(path if os.path.isabs(path) else os.path.join(PROJECT_DIR, path), "rb") as file:
                    found[(phone["name"], image["nazwa"])] = hashlib.sha256(file.read()).hexdigest()
            except OSError:
                continue
    return found


def shared(tools):
    found, hashes = [], fingerprints(tools)
    for record in talks.load(tools, "messages"):
        name = os.path.basename(record["attachment"] or "")
        if not name.lower().endswith(EXTENSIONS):
            continue
        phone, moment = record["phones"][0], tools.timeframe.local(record["time_utc"])
        digest = hashes.get((phone, name))
        near = [other for other in found if moment and other["moment"] and not set(other["files"]) & {phone} and other["sender"][0] == record["sender"][0]
                and other["receiver"][0] == record["receiver"][0] and abs((moment - other["moment"]).total_seconds()) <= talks.SAME_MESSAGE_S]
        twin = next((other for other in near if digest and digest == other["digest"]), None)
        if twin is None and len(near) == 1 and not (digest and near[0]["digest"]) and near[0]["body"] == record["body"]:
            twin = near[0]
        if twin:
            twin["files"][phone] = name
        else:
            found.append({**record, "moment": moment, "digest": digest, "files": {phone: name}})
    for record in found:
        for (phone, name), digest in hashes.items():
            if digest == record["digest"]:
                record["files"].setdefault(phone, name)
    return found


def origins(tools):
    found = {}
    for record in shared(tools):
        for number, (phone, name) in enumerate(record["files"].items()):
            found[(phone, name)] = None if number else (record["time_utc"], f"wysłane przez {record['sender'][1]} do {record['receiver'][1]}"
                                                        + (", ten sam plik też w drugim telefonie" if len(record["files"]) > 1 else ""))
    return found


def about(question, rows, image_of):
    stems = analysis.keywords(question)[0]
    matching = [row for row in rows if image_of(row) and any(re.search(rf"\b{stem}", analysis.strip_pl(description(image_of(row)))) for stem in stems)]
    ordered = matching + [row for row in rows if row not in matching]
    return ordered, f" (na początku {len(matching)} z opisem automatycznym pasującym do pytania)" if matching else ""


def taken(question, tools, phones):
    parts = []
    for phone in phones:
        images = sorted((image for image in records.images(phone["db_path"]) if records.camera_image(image) and tools.timeframe.contains(image["time_utc"])),
                        key=lambda image: image["time_utc"] or "")
        images, narrowed = about(question, images, lambda image: image)
        lines = [f"{phone['name']} ({tools.owner_name(phone['name'])}) – zdjęcia zrobione aparatem telefonu: {len(images)}{narrowed}"]
        lines += [f"- {tools.timeframe.text(image['time_utc'])}: {image['nazwa']} – {description(image)}" for image in images[:MAX_LINES]]
        parts.append("\n".join(lines))
    return "\n\n".join(parts) + "\n\n" + CAMERA_NOTE


def exchanged(question, tools, persons, codes, receiving):
    chosen = [record for record in shared(tools) if tools.timeframe.contains(record["time_utc"])]
    for person in persons:
        nominative = threats.role(person, question) == "sender" and person["role"] not in ("od", "przez")
        side = "receiver" if receiving and nominative else "sender" if receiving else threats.role(person, question)
        chosen = [record for record in chosen if record[side][0] in person["keys"]]
    if codes:
        numbers = {key for phone in tools.phones if codes & tools.codes_in(phone["name"]) for key in tools.owner_of(phone["name"])["numbers"]}
        chosen = [record for record in chosen if record["receiver" if receiving else "sender"][0] in numbers]
    images = {(phone["name"], image["nazwa"]): image for phone in tools.phones for image in records.images(phone["db_path"])}

    def image_of(record):
        return next((images[key] for key in record["files"].items() if key in images), None)

    chosen, narrowed = about(question, chosen, image_of)
    lines = [f"Zdjęcia {'odebrane' if receiving else 'wysłane'} w wiadomościach: {len(chosen)}{narrowed}"]
    for record in chosen[:MAX_LINES]:
        image = image_of(record)
        files = ", ".join(f"{name} w {phone}" for phone, name in record["files"].items())
        lines.append(f"- {tools.timeframe.text(record['time_utc'])}: {record['sender'][1]} → {record['receiver'][1]}: {files}"
                     + (f" – {description(image)}" if image else "") + (f"; treść: „{analysis.clip(record['body'], 160)}”" if record["body"] else ""))
    return "\n".join(lines) + "\n\n" + SHARED_NOTE


def answer(question, tools):
    plain = analysis.strip_pl(question)
    sent, received = SENT.search(plain), RECEIVED.search(plain)
    if not WORD.search(plain) or CONTENT.search(plain) and not sent and not received:
        return None
    if not sent and not received and not TAKEN.search(plain):
        return None
    persons, codes = people.mentioned(question, tools.phones, tools.owner_list()), tools.codes_in(question)
    end = "\n\n" + talks.BY_CODE.format(zone=tools.timeframe.zone)
    if sent or received:
        persons = [person for person in persons if not (codes and person["role"] in ("z", "na"))]
        return exchanged(question, tools, persons, codes, bool(received and not sent)) + end
    phones = [phone for phone in tools.phones if (not codes or codes & tools.codes_in(phone["name"]))
              and (not persons or any(person["keys"] & set(tools.owner_of(phone["name"])["numbers"]) for person in persons))]
    if not phones:
        return "W sprawie nie ma telefonu tej osoby, więc nie wiadomo, jakie zdjęcia robiła." + end
    return taken(question, tools, phones) + end
