import argparse
import glob
import os
import re
import sqlite3
import requests

from ollama_env import request_ctx

from adapters import (
    BIELIK_MODEL, EXTRACTION_DIR, OLLAMA_NUM_CTX, OLLAMA_NUM_GPU, RESULTS_DIR,
)


class TlumaczLLM:
    def __init__(self, model_name: str = BIELIK_MODEL, endpoint: str = "http://127.0.0.1:11434",
                 timeout: int = 600, retries: int = 3, num_gpu=OLLAMA_NUM_GPU):
        self.model_name = model_name
        self.num_gpu = num_gpu  # warstwy na GPU; None = Ollama decyduje sama
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        print(f"Tlumacz LLM: model={model_name}")

    @staticmethod
    def max_tokens(text: str) -> int:
        # ok. 1 token na 3 znaki tekstu, x3 zapasu, minimum 256
        return max(256, len(text))

    def tlumacz(self, text: str) -> str:
        prompt = (
            "Przetlumacz ponizszy tekst na jezyk polski. "
            "Zachowaj znaczenie, nazwy wlasne i ton. "
            "Nie dodawaj komentarzy ani objaśnień. "
            "W odpowiedzi podaj tylko gotowe tlumaczenie.\n\n"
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
                        # num_predict: bez limitu model potrafił zapętlić się i generować do timeoutu
                        # (10 min). Limit z zapasem: tłumaczenie ma podobną liczbę tokenów co oryginał.
                        "options": {"temperature": 0.1 if attempt == 1 else 0.3, "num_ctx": request_ctx(OLLAMA_NUM_CTX),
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


def newest_db(results_dir, extraction_dir):
    database_paths = sorted(glob.glob(os.path.join(results_dir, "*", "data.db")), key=os.path.getmtime)
    extraction_name = os.path.basename(os.path.dirname(os.path.abspath(extraction_dir)))
    result_prefix = re.sub(r"[^\w\-.]", "_", extraction_name) + "_"
    matching_paths = [
        path for path in database_paths
        if os.path.basename(os.path.dirname(path)).startswith(result_prefix)
    ]
    return (matching_paths or database_paths)[-1] if (matching_paths or database_paths) else None


def ensure_column(database_connection, table, column):
    columns = {row[1] for row in database_connection.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        database_connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")


def translate_table(database_connection, translator, table, text_column):
    if not database_connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?", (table,)
    ).fetchone():
        return 0
    columns = {row[1] for row in database_connection.execute(f"PRAGMA table_info({table})")}
    if text_column not in columns:
        return 0
    ensure_column(database_connection, table, "translated_text")
    ensure_column(database_connection, table, "translation_model")
    rows = database_connection.execute(
        f"SELECT rowid, {text_column} FROM {table} "
        "WHERE (translated_text IS NULL OR translation_model IS NULL "
        "OR translation_model != ?) AND " + text_column + " IS NOT NULL "
        "AND TRIM(" + text_column + ") != ''",
        (translator.model_name,),
    ).fetchall()
    for row_id, text in rows:
        try:
            translated = translator.tlumacz(text)
            database_connection.execute(
                f"UPDATE {table} SET translated_text = ?, translation_model = ? WHERE rowid = ?",
                (translated, translator.model_name, row_id),
            )
            print(f"  {table} rowid={row_id}: {translated}")
        except Exception as error:
            print(f"  BLAD {table} rowid={row_id}: {error}")
        database_connection.commit()
    print(f"{table}: przetlumaczono {len(rows)} rekordow")
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description="Tlumaczenie tresci przez lokalny model LLM Bielik.")
    parser.add_argument("db", nargs="?", help="data.db runu (domyslnie: skonfigurowana ekstrakcja)")
    parser.add_argument("--model", default=BIELIK_MODEL, help="nazwa modelu w Ollama")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434", help="adres API Ollama")
    args = parser.parse_args()
    database_path = args.db or newest_db(RESULTS_DIR, EXTRACTION_DIR)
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
