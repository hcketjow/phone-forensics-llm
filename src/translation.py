import argparse
import math
import os
import re
import sqlite3
from collections import Counter

import requests

from databases import ensure_column, newest_db, table_columns
from adapters import BIELIK_MODEL, OLLAMA_NUM_CTX, OLLAMA_NUM_GPU
from ollama_env import request_ctx


POLISH = set("""i w z na do nie to jest się sie że ze jak co o po za od dla ale czy już juz tak mnie mi ci cię cie tu tam też tez być byc mam masz
moze może wiem będzie bedzie jestem jesteś jestes dzień dzien dobry cześć czesc proszę prosze dziękuję dziekuje jutro dziś dzis kiedy gdzie twoje
twój moja mój przez oraz lub aby konto koncie numer usługa usluga masz ma są sa był byl była byla tylko bardzo serio okej hej""".split())
FOREIGN = set("""the a an and is are was were you your i'm im i it to of in on at for with my me we he she they this that what how do does did have has not
no yes yeah ok so but if when where why who can will would could should like just really good morning night hi hello thanks please from about""".split())
META = re.compile(r"(?i)oto (przet[lł]umaczon|t[lł]umaczenie)|przet[lł]umacz|t[lł]umaczeni[ae]\b|rozumiem, [zż]e chcesz|dostarczeni|zgodnie z instrukcj|usuwam|zauwa[zż]am")
PLACEHOLDER = re.compile(r"<[^<>]{1,40}>|\[[A-ZĄĆĘŁŃÓŚŹŻ_ ]{3,}\]|\{[^{}]{1,40}\}")
URL = re.compile(r"(?:https?://|www\.)\S+")
MIN_MEANING = 0.5


def skip_reason(text):
    plain = URL.sub(" ", text or "")
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", plain.lower())
    if not any(len(word) >= 2 for word in words):
        return "link" if URL.search(text or "") else "bez słów"
    polish = sum(word in POLISH for word in words) + sum(bool(re.search(r"[ąćęłńóśźż]", word)) for word in words)
    return "polski" if polish > sum(word in FOREIGN for word in words) else None


def suspicious(original, translated):
    if len(translated) > 1.8 * len(original) + 25:
        return "za długi"
    if META.search(translated) and not META.search(original):
        return "komentarz zamiast przekładu"
    if set(PLACEHOLDER.findall(translated)) - set(PLACEHOLDER.findall(original)):
        return "wstawiony znacznik"
    return None


def meaning(original, translated, endpoint):
    try:
        response = requests.post(f"{endpoint}/api/embed", json={"model": "bge-m3", "input": [original[:1000], translated[:1000]],
                                                              "options": {"num_gpu": 0}}, timeout=120)
        response.raise_for_status()
        first, second = response.json()["embeddings"]
    except (requests.RequestException, ValueError, KeyError):
        return None
    norm = math.sqrt(sum(value * value for value in first)) * math.sqrt(sum(value * value for value in second))
    return sum(left * right for left, right in zip(first, second)) / norm if norm else None


def checked(original, translated, endpoint):
    reason = suspicious(original, translated)
    if reason is None and len(original) >= 12:
        similarity = meaning(original, translated, endpoint)
        if similarity is not None and similarity < MIN_MEANING:
            reason = "inne znaczenie"
    return reason


class TlumaczLLM:
    def __init__(self, model_name: str = BIELIK_MODEL, endpoint: str = "http://127.0.0.1:11434",
                 timeout: int = 600, retries: int = 3, num_gpu=OLLAMA_NUM_GPU):
        self.model_name = model_name
        self.num_gpu = num_gpu
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        print(f"Tlumacz LLM: model={model_name}")

    @staticmethod
    def max_tokens(text: str) -> int:
        return max(256, len(text))

    def tlumacz(self, text: str, strict: bool = False) -> str:
        prompt = (
            "Przetlumacz ponizszy tekst na jezyk polski. "
            "Zachowaj znaczenie, nazwy wlasne i ton. "
            "Nie dodawaj komentarzy ani objaśnień. "
            "W odpowiedzi podaj tylko gotowe tlumaczenie."
            + (" Przetlumacz kazde slowo zwyklym polskim slowem; nie wstawiaj znacznikow ani nawiasow.\n\n" if strict else "\n\n") +
            f"{text}"
        )
        last_error = None
        for attempt in range(1, self.retries + 1):
            try:
                response = requests.post(
                    f"{self.endpoint}/api/chat",
                    json={
                        "model": self.model_name,
                        "messages": [{"role": "user", "content": prompt}],
                        "stream": False,
                        "options": {"temperature": 0.1 if attempt == 1 and not strict else 0.3, "num_ctx": request_ctx(OLLAMA_NUM_CTX),
                                    "num_predict": self.max_tokens(text), "repeat_penalty": 1.1,
                                    **({"num_gpu": self.num_gpu} if self.num_gpu is not None else {})},
                    },
                    timeout=self.timeout,
                )
                if response.status_code == 500 and self.num_gpu is not None:
                    print(f"  Ollama nie załadowała modelu z num_gpu={self.num_gpu} – "
                          "przechodzę na automatyczny podział GPU/CPU")
                    self.num_gpu = None
                response.raise_for_status()
                body = response.json()
                if body.get("done_reason") == "length":
                    raise ValueError("tłumaczenie ucięte limitem długości – prawdopodobnie zapętlenie modelu")
                translated = body.get("message", {}).get("content", "").strip()
                break
            except (requests.RequestException, ValueError) as error:
                last_error = error
                if attempt < self.retries:
                    print(f"  ponawiam tlumaczenie ({attempt}/{self.retries})")
        else:
            raise RuntimeError(f"tłumaczenie nie powiodło się po {self.retries} próbach: {last_error}")
        if not translated:
            raise RuntimeError("model Bielik nie zwrocil tlumaczenia")
        return translated


def translate_table(database_connection, translator, table, text_column):
    if text_column not in table_columns(database_connection, table):
        return 0
    for column in ("translated_text", "translation_model", "translation_status"):
        ensure_column(database_connection, table, column)
    rows = database_connection.execute(
        f"SELECT rowid, {text_column}, translated_text, translation_model FROM {table} WHERE translation_status IS NULL "
        f"AND {text_column} IS NOT NULL AND TRIM({text_column}) != ''").fetchall()
    counts = Counter()
    for index, (row_id, text, existing, model) in enumerate(rows, 1):
        print(f"  [postęp] tłumaczenie {table} {index}/{len(rows)}")
        reason = skip_reason(text)
        status, translated = (f"pominięte: {reason}", None) if reason else (None, existing if model else None)
        try:
            if status is None and translated and (why := checked(text, translated, translator.endpoint)):
                counts[f"odrzucony dawny przekład: {why}"] += 1
                translated = None
            if status is None and not translated:
                for strict in (False, True, True):
                    candidate = translator.tlumacz(text, strict)
                    why = checked(text, candidate, translator.endpoint)
                    if why is None:
                        translated = candidate
                        break
                status = "ok" if translated else f"odrzucone: {why}"
            status = status or "ok"
        except RuntimeError as error:
            print(f"  BLAD {table} rowid={row_id}: {error}")
            counts["błąd"] += 1
            continue
        counts[status] += 1
        database_connection.execute(f"UPDATE {table} SET translated_text = ?, translation_model = ?, translation_status = ? WHERE rowid = ?",
                                    (translated, translator.model_name if translated else None, status, row_id))
        database_connection.commit()
    print(f"{table}: {dict(counts)}")
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description="Tlumaczenie tresci przez lokalny model LLM Bielik.")
    parser.add_argument("db", nargs="?", help="data.db runu (domyslnie: skonfigurowana ekstrakcja)")
    parser.add_argument("--model", default=BIELIK_MODEL, help="nazwa modelu w Ollama")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434", help="adres API Ollama")
    args = parser.parse_args()
    database_path = args.db or newest_db()
    if not database_path or not os.path.exists(database_path):
        parser.error("nie znaleziono data.db - uruchom najpierw collect_extracted_data.py")

    llm_translator = TlumaczLLM(args.model, args.endpoint)
    database_connection = sqlite3.connect(database_path)
    translate_table(database_connection, llm_translator, "messages", "body")
    translate_table(database_connection, llm_translator, "transcriptions", "text")
    translate_table(database_connection, llm_translator, "image_analysis", "description")
    database_connection.commit()
    database_connection.close()
    print(f"\nTlumaczenia zapisano w {database_path}")


if __name__ == "__main__":
    main()
