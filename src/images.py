import offline_mode
import argparse
import glob
import os
import sqlite3
from collections import Counter

import torch
from PIL import Image
from transformers import BlipForConditionalGeneration, BlipProcessor
from ultralytics import YOLO

from adapters import (
    CAPTION_MAX_TOKENS,
    CAPTION_MODEL,
    DETECTIONS,
    IMAGE_ANALYSIS,
    LABELS_PL,
    OBRAZY_OPIS,
    RESULTS_DIR,
    YOLO_PROG,
    YOLO_WAGI,
)


def newest_db(results_dir):
    database_paths = sorted(glob.glob(os.path.join(results_dir, "*", "data.db")), key=os.path.getmtime)
    return database_paths[-1] if database_paths else None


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


def load_yolo():
    print(f"YOLO: wagi={YOLO_WAGI} prog={YOLO_PROG}")
    return YOLO(YOLO_WAGI)


def load_caption(device):
    print(f"Opis sceny: model={CAPTION_MODEL} device={device}")
    caption_processor = BlipProcessor.from_pretrained(CAPTION_MODEL, local_files_only=offline_mode.LOCAL_FILES_ONLY)
    caption_model = BlipForConditionalGeneration.from_pretrained(
        CAPTION_MODEL, local_files_only=offline_mode.LOCAL_FILES_ONLY).to(device)
    return caption_processor, caption_model


def detect(yolo_model, image_path):
    detection_result = yolo_model(image_path, conf=YOLO_PROG, verbose=False)[0]
    image_height, image_width = detection_result.orig_shape
    detections = []
    for detection_box in detection_result.boxes:
        label = detection_result.names[int(detection_box.cls[0])]
        bounding_box_x, bounding_box_y, bounding_box_width, bounding_box_height = (
            float(coordinate) for coordinate in detection_box.xywhn[0]
        )
        confidence = round(float(detection_box.conf[0]), 3)
        detections.append((
            label,
            confidence,
            round(bounding_box_x, 4),
            round(bounding_box_y, 4),
            round(bounding_box_width, 4),
            round(bounding_box_height, 4),
        ))
    return image_width, image_height, detections


def caption(caption_processor, caption_model, device, image_path):
    image = Image.open(image_path).convert("RGB")
    input_tensors = caption_processor(image, return_tensors="pt").to(device)
    generated_tokens = caption_model.generate(**input_tensors, max_new_tokens=CAPTION_MAX_TOKENS)
    return caption_processor.decode(generated_tokens[0], skip_special_tokens=True).strip()


def free_gpu():
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def run(database_path):
    database_connection = sqlite3.connect(database_path)
    database_connection.execute(IMAGE_ANALYSIS)
    database_connection.execute(DETECTIONS)
    for column in ("translated_text", "translation_model"):
        columns = {row[1] for row in database_connection.execute("PRAGMA table_info(image_analysis)")}
        if column not in columns:
            database_connection.execute(f"ALTER TABLE image_analysis ADD COLUMN {column} TEXT")
    database_connection.execute("DROP VIEW IF EXISTS obrazy_opis")
    database_connection.execute(OBRAZY_OPIS)
    database_connection.execute("DELETE FROM image_analysis")
    database_connection.execute("DELETE FROM detections")
    photo_records = database_connection.execute(
        "SELECT artifact, path, exported_path, app, name, taken_utc, file_time_utc FROM photos").fetchall()
    if not photo_records:
        print("Brak zdjec w tabeli photos.")
        database_connection.close()
        return
    yolo_model = load_yolo()
    compute_device = pick_device()
    caption_processor, caption_model = load_caption(compute_device)
    successful_images = failed_images = 0
    for index, (artifact_id, original_path, exported_path, application, file_name, taken_utc,
                file_time_utc) in enumerate(photo_records, 1):
        print(f"  [postęp] obrazy {index}/{len(photo_records)}")
        resolved_image_path = resolve_image(
            database_path, exported_path, original_path, application, file_name
        )
        if not resolved_image_path or not os.path.exists(resolved_image_path):
            database_connection.execute("INSERT INTO image_analysis (artifact, path, app, name, taken_utc, file_time_utc, "
                       "model, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (artifact_id, resolved_image_path, application, file_name, taken_utc, file_time_utc,
                        YOLO_WAGI, "plik niedostepny"))
            failed_images += 1
            continue
        try:
            image_width, image_height, detections = detect(yolo_model, resolved_image_path)
        except Exception as error:
            database_connection.execute("INSERT INTO image_analysis (artifact, path, app, name, taken_utc, file_time_utc, "
                       "model, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (artifact_id, resolved_image_path, application, file_name, taken_utc, file_time_utc,
                        YOLO_WAGI, f"YOLO: {error}"))
            failed_images += 1
            print(f"  BLAD {file_name}: YOLO {error}")
            continue
        try:
            description = caption(caption_processor, caption_model, compute_device, resolved_image_path)
        except Exception as error:
            description = None
            print(f"  (bez opisu) {file_name}: {error}")
        for label, confidence, bounding_box_x, bounding_box_y, bounding_box_width, bounding_box_height in detections:
            database_connection.execute("INSERT INTO detections (artifact, path, app, name, taken_utc, label, label_pl, "
                       "confidence, bx, by, bw, bh, model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (artifact_id, resolved_image_path, application, file_name, taken_utc, label, LABELS_PL.get(label),
                        confidence, bounding_box_x, bounding_box_y, bounding_box_width, bounding_box_height, YOLO_WAGI))
        label_counts = Counter(LABELS_PL.get(label, label) for label, *_ in detections)
        labels = ", ".join(f"{label_count}x {label_name}" for label_name, label_count in label_counts.most_common())
        database_connection.execute("INSERT INTO image_analysis (artifact, path, app, name, taken_utc, file_time_utc, "
                   "img_w, img_h, description, description_lang, objects, labels, model, error) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (artifact_id, resolved_image_path, application, file_name, taken_utc, file_time_utc,
                    image_width, image_height, description, "en" if description else None,
                    len(detections), labels, YOLO_WAGI, None))
        successful_images += 1
        print(f"  {file_name[:35]:35} obiekty={len(detections):2} [{labels or '-'}]")
    database_connection.commit()
    database_connection.close()
    free_gpu()
    print(f"\nObrazy: {successful_images} ok, {failed_images} bledow -> tabele image_analysis + detections, widok obrazy_opis")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", nargs="?", default=None, help="data.db runu (domyslnie: najnowszy w data/results)")
    command_line_arguments = parser.parse_args()
    database_path = command_line_arguments.db or newest_db(RESULTS_DIR)
    if not database_path or not os.path.exists(database_path):
        parser.error("nie znaleziono data.db - uruchom najpierw collect_extracted_data.py albo podaj sciezke")
    run(database_path)


if __name__ == "__main__":
    main()
