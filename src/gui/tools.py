import json
import os
import re
from datetime import date

import requests

from gui import analysis, clusters, facts, owners, people, periods, pictures, places, quotes, rag, records, spelling, talks, threats, traces
from gui.timeframe import Timeframe, detect_hours, phone_zone
from ollama_env import estimate_tokens, was_truncated

IMAGE_NAME = re.compile(r"[\w.-]+\.(?:jpe?g|png|webp|gif|heic)\b", re.IGNORECASE)
MAX_SHOWN_IMAGES = 12
IMAGE_MARK = "@@obraz "


class CaseTools:
    def __init__(self, case, endpoint=None):
        self.case, self.endpoint = case, endpoint
        self.phones = [phone for phone in case["phones"] if phone.get("db_path") and os.path.exists(phone["db_path"])]
        self.missing = [phone["name"] for phone in self.phones if not records.ready(phone["db_path"])]
        self.phones = [phone for phone in self.phones if phone["name"] not in self.missing]
        self.first, self.last = records.span(self.phones)
        self._network = self._owners = None
        self.timeframe = Timeframe(phone_zone(self.phones[0]["db_path"]) if self.phones else None)

    def network(self):
        if self._network is None:
            self._network = clusters.contact_network(self.phones)
        return self._network

    def own_numbers(self):
        return {node["own_number"]: node["label"] for node in self.network()["nodes"] if node["kind"] == "phone" and node.get("own_number")}

    def owner_list(self):
        if self._owners is None:
            self._owners = owners.owners(self.phones)
        return self._owners

    def owner_of(self, phone_name):
        return next(facts for facts in self.owner_list() if facts["phone"] == phone_name)

    def owner_name(self, phone_name):
        return self.owner_of(phone_name)["name"] or "właściciel telefonu"

    def own_keys(self, phone_name):
        return set(self.owner_of(phone_name)["numbers"])

    def codes_in(self, text):
        return owners.model_codes(text) & set().union(*(owners.model_codes(phone["name"]) for phone in self.phones))

    def matches_codes(self, phone_name, codes):
        return not codes or bool(codes & self.codes_in(phone_name))

    def known_people(self):
        return people.known_people(self.phones, self.owner_list())

    def mentioned(self, question):
        return people.mentioned(question, self.phones, self.owner_list())


def case_header(case, tools):
    lines = [f"Sprawa: {case['name']}. {analysis.clip(case.get('description') or '', 300)}",
             f"Dane w telefonach obejmują okres {tools.first} – {tools.last} (czas telefonu: {tools.timeframe.zone}). Dzisiejsza data: {date.today().isoformat()}.",
             "Telefony w sprawie:"]
    for phone in tools.phones:
        facts = tools.owner_of(phone["name"])
        lines.append(f"- {phone['name']}: właściciel według danych: {owners.short(facts)}; {phone['relation_label']}" + (f"; notatka śledczego: {phone['note']}" if phone.get("note") else ""))
    return "\n".join(lines)


def ask(endpoint, model, prompt, options, schema=None):
    response = requests.post(f"{endpoint}/api/chat", json={
        "model": model, "messages": [{"role": "user", "content": prompt}], "stream": False, "options": options,
        **({"format": schema} if schema else {})}, timeout=600)
    if response.status_code == 500 and "num_gpu" in options:
        return ask(endpoint, model, prompt, {key: value for key, value in options.items() if key != "num_gpu"}, schema)
    response.raise_for_status()
    body = response.json()
    if was_truncated(body.get("prompt_eval_count"), options["num_ctx"], estimate_tokens(prompt)):
        raise ValueError("zapytanie nie zmieściło się w oknie modelu")
    text = body["message"]["content"]
    return json.loads(text) if schema else text.strip()


def answer(case, question, history, rules, endpoint, model, options, emit, period=None, auto_period=True):
    question, changes = spelling.corrected(question)
    text = reply(case, question, history, rules, endpoint, model, options, emit, period, auto_period)
    return text + (f"\n\nLiterówki odczytano: {', '.join(changes)}." if changes else "") + shown_images(case, text)


def shown_images(case, text):
    phones = records.ready_phones(case["phones"])
    wanted = []
    for line in text.split("\n"):
        for name in IMAGE_NAME.findall(line):
            named = [phone for phone in phones if phone["name"] in line]
            wanted.append((name, named or phones))
    if not wanted:
        return ""
    paths, marks, seen = {}, [], set()
    for name, candidates in wanted:
        for phone in candidates:
            if phone["id"] not in paths:
                paths[phone["id"]] = {image["nazwa"]: records.file_path(image) for image in records.images(phone["db_path"])}
            path = paths[phone["id"]].get(name)
            if path and (phone["id"], path) not in seen:
                seen.add((phone["id"], path))
                marks.append(IMAGE_MARK + json.dumps({"phone": phone["id"], "path": path, "name": name, "device": phone["name"]}, ensure_ascii=False))
                break
        if len(marks) >= MAX_SHOWN_IMAGES:
            break
    return "\n\n" + "\n".join(marks) if marks else ""


def reply(case, question, history, rules, endpoint, model, options, emit, period=None, auto_period=True):
    tools = CaseTools(case, endpoint)
    if not tools.phones:
        hint = f" Telefony bez wspólnych tabel: {', '.join(tools.missing)} – uruchom: python src/unified.py data.db" if tools.missing else ""
        return "W sprawie nie ma jeszcze przetworzonego telefonu." + hint
    if period:
        period = (period[0] or tools.first, period[1] or tools.last)
    detected = periods.detect(question, int((tools.last or "2026")[:4]), margin_days=0) if auto_period else None
    tools.timeframe.period = period or detected
    tools.timeframe.hours = detect_hours(question)

    def ask_model(prompt, schema=None):
        return ask(endpoint, model, prompt, options, schema)

    emit(status="Szukam w danych…")
    found = (owners.is_owner_question(question, history) and owners.answer(question, tools.phones) or quotes.answer(question, tools) or traces.answer(question, tools)
             or threats.answer(question, tools, ask_model, emit) or pictures.answer(question, tools) or facts.answer(question, tools)
             or places.answer(question, tools) or talks.answer(question, tools, ask_model, emit))
    dialog = "\n".join(f"{'Śledczy' if message['role'] == 'user' else 'Asystent'}: {analysis.clip(message['content'].split(chr(10) + IMAGE_MARK)[0], 300)}"
                       for message in history[-2:])
    header = case_header(case, tools)
    if found and found.startswith("Streszczenie ("):
        return found
    if found:
        return rag.answer_found(question, found, tools, header, rules, dialog, ask_model, emit)
    return rag.answer(question, tools, header, rules, dialog, ask_model, emit)
