import argparse
import csv
import io
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from functools import lru_cache

import cv2

from config import PROJECT_DIR
from databases import ensure_column, find_database, table_exists

OCR_LANGUAGES = "pol+eng"
MIN_CONFIDENCE = 70
MIN_SIDE_PX = 64
UPSCALE_BELOW_PX = 1000
DOWNSCALE_ABOVE_PX = 2400
OCR_TIMEOUT_S = 60
INSTALL_HINT = "sudo apt install tesseract-ocr tesseract-ocr-pol"
WORD = re.compile(r"[^\W_]{2,}|\d{2,}")


@lru_cache(maxsize=1)
def available():
    if not shutil.which("tesseract"):
        return False
    try:
        languages = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return all(language in languages.split() for language in OCR_LANGUAGES.split("+"))


def engine_name():
    try:
        version = subprocess.run(["tesseract", "--version"], capture_output=True, text=True, timeout=30).stdout.split()[1]
    except (OSError, subprocess.SubprocessError, IndexError):
        version = "?"
    return f"tesseract {version} ({OCR_LANGUAGES})"


def prepared_image(image_path, folder):
    image = cv2.imread(image_path, cv2.IMREAD_COLOR)
    if image is None:
        return None
    height, width = image.shape[:2]
    if min(height, width) < MIN_SIDE_PX:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if max(height, width) < UPSCALE_BELOW_PX:
        gray = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    elif max(height, width) > DOWNSCALE_ABOVE_PX:
        scale = DOWNSCALE_ABOVE_PX / max(height, width)
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    path = os.path.join(folder, "ocr.png")
    cv2.imwrite(path, gray)
    return path


def read_text(image_path):
    with tempfile.TemporaryDirectory(prefix="ocr_") as folder:
        prepared = prepared_image(image_path, folder)
        if prepared is None:
            return None
        result = subprocess.run(["tesseract", prepared, "stdout", "-l", OCR_LANGUAGES, "--psm", "11", "tsv"],
                                capture_output=True, text=True, timeout=OCR_TIMEOUT_S)
    lines = {}
    for row in csv.DictReader(io.StringIO(result.stdout), delimiter="\t", quoting=csv.QUOTE_NONE):
        text = (row.get("text") or "").strip()
        try:
            confidence = float(row.get("conf") or -1)
        except ValueError:
            continue
        if confidence >= MIN_CONFIDENCE and WORD.search(text):
            key = (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))
            lines.setdefault(key, []).append(text)
    kept = [" ".join(words) for _, words in sorted(lines.items())]
    return "\n".join(kept) if sum(len(line.split()) for line in kept) >= 2 else ""


def resolve(database_path, path):
    if not path:
        return None
    for candidate in (path, os.path.join(PROJECT_DIR, path), os.path.join(os.path.dirname(database_path), path)):
        if os.path.isfile(candidate):
            return candidate
    return None


class TextRecognizer:
    def __init__(self, database_path, redo=False):
        self.database_path = database_path
        self.redo = redo
        self.engine = None

    def recognize(self, connection, rowid, path):
        image_path = resolve(self.database_path, path)
        try:
            text = read_text(image_path) if image_path else None
        except (OSError, subprocess.SubprocessError) as error:
            print(f"    OCR błąd {path}: {error}")
            connection.execute("UPDATE image_analysis SET ocr_model = ? WHERE rowid = ?", (f"{self.engine}: błąd {error}"[:300], rowid))
            connection.commit()
            return False
        connection.execute("UPDATE image_analysis SET ocr_text = ?, ocr_model = ? WHERE rowid = ?", (text or "", self.engine, rowid))
        connection.commit()
        return bool(text)

    def run(self):
        if not available():
            print(f"  OCR pominięty: brak programu tesseract z językiem polskim (zainstaluj: {INSTALL_HINT})")
            return 0
        connection = sqlite3.connect(self.database_path, timeout=30)
        try:
            if not table_exists(connection, "image_analysis"):
                print("  OCR pominięty: brak tabeli image_analysis (najpierw analiza zdjęć)")
                return 0
            for column in ("ocr_text", "ocr_model"):
                ensure_column(connection, "image_analysis", column, "")
            condition = "" if self.redo else "WHERE ocr_text IS NULL"
            rows = connection.execute(f"SELECT rowid, path FROM image_analysis {condition}").fetchall()
            self.engine, with_text = engine_name(), 0
            for number, (rowid, path) in enumerate(rows, 1):
                print(f"  [postęp] OCR {number}/{len(rows)}")
                with_text += self.recognize(connection, rowid, path)
                if number % 50 == 0:
                    print(f"  OCR: {number}/{len(rows)} obrazów, z tekstem {with_text}")
            connection.commit()
            print(f"  OCR: przetworzono {len(rows)} obrazów, tekst znaleziono na {with_text}")
            return with_text
        finally:
            connection.close()


def main():
    parser = argparse.ArgumentParser(description="Rozpoznaje tekst na zdjęciach (OCR, Tesseract, offline)")
    parser.add_argument("db", nargs="?", help="data.db (domyślnie: najnowszy wynik)")
    parser.add_argument("--redo", action="store_true", help="przelicz także obrazy już przetworzone")
    args = parser.parse_args()
    database_path = find_database(parser, args.db)
    TextRecognizer(database_path, args.redo).run()


if __name__ == "__main__":
    main()
