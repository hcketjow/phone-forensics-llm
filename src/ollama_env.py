"""Budżet tokenów dla zapytań do Ollamy.

Ollama po cichu obcina prompt dłuższy niż okno kontekstu: zostawia kilka pierwszych tokenów i końcówkę
("truncating input prompt" w logu), więc model traci instrukcje i większość faktów. Do tego przy
OLLAMA_NUM_PARALLEL=N okno jednego zapytania to num_ctx / N. Ten moduł szacuje długość promptu
i liczbę slotów serwera, żeby każde zapytanie dostało pełne okno.
"""
import functools
import os
import re
import subprocess

DIGIT = re.compile(r"\d")


def estimate_tokens(text):
    """Ostrożne oszacowanie liczby tokenów Bielika. Zmierzone na danych z telefonów: zwykły tekst
    ok. 0,4–0,5 tokenu na znak, cyfry prawie po jednym tokenie (numery, identyfikatory, współrzędne)."""
    text = str(text or "")
    digits = len(DIGIT.findall(text))
    return int(0.5 * (len(text) - digits) + 1.0 * digits) + 10


@functools.lru_cache(maxsize=1)
def server_parallel():
    """Liczba slotów serwera Ollamy (OLLAMA_NUM_PARALLEL): ze zmiennej środowiskowej albo z konfiguracji
    usługi systemd. Domyślnie 1."""
    value = os.environ.get("OLLAMA_NUM_PARALLEL")
    if not value:
        try:
            out = subprocess.run(["systemctl", "show", "ollama", "--property=Environment"],
                                 capture_output=True, text=True, timeout=5).stdout
            match = re.search(r"OLLAMA_NUM_PARALLEL=(\d+)", out)
            value = match.group(1) if match else None
        except (OSError, subprocess.SubprocessError):
            value = None
    try:
        parallel = max(1, int(value or 1))
    except ValueError:
        parallel = 1
    if parallel > 1:
        print(f"  Uwaga: Ollama ma OLLAMA_NUM_PARALLEL={parallel} – okno jednego zapytania to num_ctx/{parallel}, "
              f"więc zamawiany kontekst jest mnożony przez {parallel} (więcej pamięci GPU). Zalecane: 1.")
    return parallel


def request_ctx(num_ctx):
    """num_ctx do wysłania, żeby jedno zapytanie miało num_ctx tokenów okna mimo podziału na sloty."""
    return num_ctx * server_parallel()


def was_truncated(prompt_eval_count, num_ctx_sent, estimated):
    """Czy Ollama obcięła prompt: liczba tokenów promptu równa limitowi slotu (+2 tokeny zachowane),
    a oszacowanie wyraźnie większe."""
    if not prompt_eval_count:
        return False
    limits = {num_ctx_sent // k for k in (1, 2, 3, 4, 8)}
    return any(abs(prompt_eval_count - (limit + 2)) <= 2 for limit in limits) and estimated > prompt_eval_count * 1.1
