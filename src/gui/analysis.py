import re
import sqlite3
from pathlib import Path

from contact_names import number_key


def open_ro(db_path):
    database = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    database.row_factory = sqlite3.Row
    database.text_factory = lambda raw: raw.decode("utf-8", "replace")
    return database


def has_table(database, name):
    return database.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
                            (name,)).fetchone() is not None


STOPWORDS = set("""czy jest jaki jaka jakie które który która tego temu oraz albo jest są było była były będzie
mieć miał miała mają może mogą tylko także żeby jeśli gdzie kiedy dlaczego który telefon telefony telefonu
telefonów sprawa sprawy sprawie powiązania powiązanie powiązane między między wszystkie wszystko jakieś
proszę powiedz opisz pokaż what where when which phone phones with have does about there this that from""".split())


PL_LETTERS = str.maketrans("ąćęłńóśźż", "acelnoszz")


def strip_pl(text):
    return str(text or "").casefold().translate(PL_LETTERS)


STOPWORDS_ASCII = {strip_pl(word) for word in STOPWORDS}


def keywords(question):
    words = re.findall(r"[^\W\d_]{4,}", strip_pl(question))
    stems = []
    for word in words:
        if word in STOPWORDS or word in STOPWORDS_ASCII:
            continue
        stem = word[:max(4, min(7, len(word) - 2))]
        if stem not in stems:
            stems.append(stem)
    numbers = [number for number in (number_key(candidate) for candidate in re.findall(r"[\d+][\d\s\-]{6,}", question)) if number]
    return stems[:12], numbers


def clip(text, limit):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"
