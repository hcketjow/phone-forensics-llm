import offline_mode
import argparse
import gc
import os
import sqlite3
from collections import Counter

import torch
from PIL import Image
from transformers import BlipForConditionalGeneration, BlipProcessor
from ultralytics import YOLO

from databases import ensure_column, newest_db

YOLO_WAGI = "yolo26n.pt"
YOLO_PROG = 0.4
CAPTION_MODEL = "Salesforce/blip-image-captioning-base"
CAPTION_MAX_TOKENS = 40
IMAGE_ANALYSIS = """CREATE TABLE IF NOT EXISTS image_analysis (artifact, path, app, name, taken_utc, file_time_utc,
    img_w INTEGER, img_h INTEGER, description, description_lang, objects INTEGER, labels, model, error,
    translated_text, translation_model)"""
DETECTIONS = """CREATE TABLE IF NOT EXISTS detections (
    artifact, path, app, name, taken_utc,
    label, label_pl, confidence REAL,
    bx REAL, by REAL, bw REAL, bh REAL, model)"""
OBRAZY_OPIS = """CREATE VIEW obrazy_opis AS
    SELECT artifact, COALESCE(taken_utc, file_time_utc) AS czas, app, name,
           COALESCE(translated_text, description) AS description,
           description_lang, objects, labels
    FROM image_analysis
    WHERE error IS NULL
    ORDER BY czas"""
LABELS_PL = {
    "person": "osoba", "bicycle": "rower", "car": "samochod", "motorcycle": "motocykl",
    "airplane": "samolot", "bus": "autobus", "train": "pociag", "truck": "ciezarowka",
    "boat": "lodz", "traffic light": "sygnalizacja swietlna", "fire hydrant": "hydrant",
    "stop sign": "znak stop", "parking meter": "parkometr", "bench": "lawka", "bird": "ptak",
    "cat": "kot", "dog": "pies", "horse": "kon", "sheep": "owca", "cow": "krowa",
    "elephant": "slon", "bear": "niedzwiedz", "zebra": "zebra", "giraffe": "zyrafa",
    "backpack": "plecak", "umbrella": "parasol", "handbag": "torebka", "tie": "krawat",
    "suitcase": "walizka", "frisbee": "frisbee", "skis": "narty", "snowboard": "snowboard",
    "sports ball": "pilka", "kite": "latawiec", "baseball bat": "kij baseballowy",
    "baseball glove": "rekawica baseballowa", "skateboard": "deskorolka", "surfboard": "deska surfingowa",
    "tennis racket": "rakieta tenisowa", "bottle": "butelka", "wine glass": "kieliszek",
    "cup": "kubek", "fork": "widelec", "knife": "noz", "spoon": "lyzka", "bowl": "miska",
    "banana": "banan", "apple": "jablko", "sandwich": "kanapka", "orange": "pomarancza",
    "broccoli": "brokul", "carrot": "marchewka", "hot dog": "hot dog", "pizza": "pizza",
    "donut": "paczek", "cake": "ciasto", "chair": "krzeslo", "couch": "kanapa",
    "potted plant": "roslina doniczkowa", "bed": "lozko", "dining table": "stol", "toilet": "toaleta",
    "tv": "telewizor", "laptop": "laptop", "mouse": "myszka", "remote": "pilot",
    "keyboard": "klawiatura", "cell phone": "telefon komorkowy", "microwave": "mikrofalowka",
    "oven": "piekarnik", "toaster": "toster", "sink": "zlew", "refrigerator": "lodowka",
    "book": "ksiazka", "clock": "zegar", "vase": "wazon", "scissors": "nozyczki",
    "teddy bear": "mis pluszowy", "hair drier": "suszarka", "toothbrush": "szczoteczka do zebow",
}


def resolve_image(database_path, exported_path, original_path, application, file_name):
    for candidate_path in (exported_path, original_path):
        if candidate_path and os.path.exists(candidate_path):
            return candidate_path
    photos_directory = os.path.join(os.path.dirname(os.path.abspath(database_path)), "Photos")
    candidate_paths = (
        os.path.join(photos_directory, application or "", file_name or ""),
        os.path.join(photos_directory, file_name or ""),
    )
    for candidate_path in candidate_paths:
        if file_name and os.path.exists(candidate_path):
            return candidate_path
    if file_name and os.path.isdir(photos_directory):
        for current_directory, _, file_names in os.walk(photos_directory):
            if file_name in file_names:
                return os.path.join(current_directory, file_name)
    return exported_path or original_path


def pick_device():
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def free_gpu():
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


class ImageAnalyzer:
    def __init__(self, database_path):
        self.database_path = database_path
        self.device = None
        self.yolo_model = None
        self.caption_processor = None
        self.caption_model = None

    def load_models(self):
        self.device = pick_device()
        print(f"YOLO: wagi={YOLO_WAGI} prog={YOLO_PROG}")
        self.yolo_model = YOLO(YOLO_WAGI)
        print(f"Opis sceny: model={CAPTION_MODEL} device={self.device}")
        self.caption_processor = BlipProcessor.from_pretrained(CAPTION_MODEL, local_files_only=offline_mode.LOCAL_FILES_ONLY)
        self.caption_model = BlipForConditionalGeneration.from_pretrained(
            CAPTION_MODEL, local_files_only=offline_mode.LOCAL_FILES_ONLY).to(self.device)

    def detect(self, image_path):
        result = self.yolo_model(image_path, conf=YOLO_PROG, verbose=False)[0]
        image_height, image_width = result.orig_shape
        detections = []
        for box in result.boxes:
            label = result.names[int(box.cls[0])]
            box_x, box_y, box_width, box_height = (float(coordinate) for coordinate in box.xywhn[0])
            confidence = round(float(box.conf[0]), 3)
            detections.append((label, confidence, round(box_x, 4), round(box_y, 4), round(box_width, 4), round(box_height, 4)))
        return image_width, image_height, detections

    def caption(self, image_path):
        image = Image.open(image_path).convert("RGB")
        inputs = self.caption_processor(image, return_tensors="pt").to(self.device)
        tokens = self.caption_model.generate(**inputs, max_new_tokens=CAPTION_MAX_TOKENS)
        return self.caption_processor.decode(tokens[0], skip_special_tokens=True).strip()

    def prepare_tables(self, connection):
        connection.execute(IMAGE_ANALYSIS)
        connection.execute(DETECTIONS)
        for column in ("translated_text", "translation_model"):
            ensure_column(connection, "image_analysis", column)
        connection.execute("DROP VIEW IF EXISTS obrazy_opis")
        connection.execute(OBRAZY_OPIS)
        connection.execute("DELETE FROM image_analysis")
        connection.execute("DELETE FROM detections")

    def save_error(self, connection, photo, image_path, error):
        artifact, _, _, app, name, taken_utc, file_time_utc = photo
        connection.execute("INSERT INTO image_analysis (artifact, path, app, name, taken_utc, file_time_utc, model, error) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (artifact, image_path, app, name, taken_utc, file_time_utc, YOLO_WAGI, error))

    def analyze(self, connection, photo, image_path):
        artifact, _, _, app, name, taken_utc, file_time_utc = photo
        image_width, image_height, detections = self.detect(image_path)
        try:
            description = self.caption(image_path)
        except Exception as error:
            description = None
            print(f"  (bez opisu) {name}: {error}")
        for label, confidence, box_x, box_y, box_width, box_height in detections:
            connection.execute("INSERT INTO detections (artifact, path, app, name, taken_utc, label, label_pl, "
                               "confidence, bx, by, bw, bh, model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (artifact, image_path, app, name, taken_utc, label, LABELS_PL.get(label),
                                confidence, box_x, box_y, box_width, box_height, YOLO_WAGI))
        label_counts = Counter(LABELS_PL.get(label, label) for label, *_ in detections)
        labels = ", ".join(f"{count}x {label}" for label, count in label_counts.most_common())
        connection.execute("INSERT INTO image_analysis (artifact, path, app, name, taken_utc, file_time_utc, "
                           "img_w, img_h, description, description_lang, objects, labels, model, error) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (artifact, image_path, app, name, taken_utc, file_time_utc, image_width, image_height,
                            description, "en" if description else None, len(detections), labels, YOLO_WAGI, None))
        print(f"  {name[:35]:35} obiekty={len(detections):2} [{labels or '-'}]")

    def run(self):
        connection = sqlite3.connect(self.database_path)
        self.prepare_tables(connection)
        photos = connection.execute(
            "SELECT artifact, path, exported_path, app, name, taken_utc, file_time_utc FROM photos").fetchall()
        if not photos:
            print("Brak zdjec w tabeli photos.")
            connection.close()
            return
        self.load_models()
        succeeded = failed = 0
        for number, photo in enumerate(photos, 1):
            print(f"  [postęp] obrazy {number}/{len(photos)}")
            _, original_path, exported_path, app, name, _, _ = photo
            image_path = resolve_image(self.database_path, exported_path, original_path, app, name)
            if not image_path or not os.path.exists(image_path):
                self.save_error(connection, photo, image_path, "plik niedostepny")
                failed += 1
                continue
            try:
                self.analyze(connection, photo, image_path)
            except Exception as error:
                self.save_error(connection, photo, image_path, f"YOLO: {error}")
                failed += 1
                print(f"  BLAD {name}: YOLO {error}")
                continue
            succeeded += 1
        connection.commit()
        connection.close()
        free_gpu()
        print(f"\nObrazy: {succeeded} ok, {failed} bledow -> tabele image_analysis + detections, widok obrazy_opis")


def main():
    parser = argparse.ArgumentParser(description="Opisuje zdjęcia (BLIP) i wykrywa na nich obiekty (YOLO)")
    parser.add_argument("db", nargs="?", default=None, help="data.db runu (domyslnie: najnowszy w data/results)")
    args = parser.parse_args()
    database_path = args.db or newest_db()
    if not database_path or not os.path.exists(database_path):
        parser.error("nie znaleziono data.db - uruchom najpierw collect_extracted_data.py albo podaj sciezke")
    ImageAnalyzer(database_path).run()


if __name__ == "__main__":
    main()
