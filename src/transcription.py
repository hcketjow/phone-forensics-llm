import offline_mode
import argparse
import math
import os
import sqlite3
import subprocess

import numpy
import torch
from faster_whisper import WhisperModel

from databases import ensure_column, newest_db

WHISPER_MODEL = "small"
CONFIDENCE_MIN = 0.60
NO_SPEECH_MAX = 0.60
TRANSCRIPTIONS = """CREATE TABLE IF NOT EXISTS transcriptions (
    artifact, path, app, name, language, language_prob REAL, text,
    avg_confidence REAL, low_conf_segments INTEGER, segments INTEGER,
    duration_s INTEGER, model, file_time_utc, error, translated_text, translation_model)"""


def decode_audio_array(audio_path, sample_rate=16000):
    command = ["ffmpeg", "-nostdin", "-threads", "0", "-i", audio_path,
               "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "1", "-ar", str(sample_rate), "-"]
    process = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if process.returncode != 0:
        raise RuntimeError("ffmpeg nie zdekodowal audio: " + process.stderr.decode(errors="ignore")[-300:])
    return numpy.frombuffer(process.stdout, dtype=numpy.float32).copy()


def resolve_audio(database_path, exported_path, original_path, application, file_name):
    for candidate_path in (exported_path, original_path):
        if candidate_path and os.path.exists(candidate_path):
            return candidate_path
    voices_directory = os.path.join(os.path.dirname(os.path.abspath(database_path)), "Voices")
    candidate_paths = (
        os.path.join(voices_directory, application or "", file_name or ""),
        os.path.join(voices_directory, file_name or ""),
    )
    for candidate_path in candidate_paths:
        if file_name and os.path.exists(candidate_path):
            return candidate_path
    if file_name and os.path.isdir(voices_directory):
        for current_directory, _, file_names in os.walk(voices_directory):
            if file_name in file_names:
                return os.path.join(current_directory, file_name)
    return exported_path or original_path


class Transcriber:
    def __init__(self, database_path):
        self.database_path = database_path
        self.model = None

    def load_model(self):
        device, compute = ("cuda", "float16") if torch.cuda.is_available() else ("cpu", "int8")
        print(f"Whisper: model={WHISPER_MODEL} device={device} compute={compute}")
        self.model = WhisperModel(WHISPER_MODEL, device=device, compute_type=compute, local_files_only=offline_mode.LOCAL_FILES_ONLY)

    def transcribe_file(self, audio_path):
        try:
            segments, info = self.model.transcribe(audio_path, beam_size=5)
        except Exception as native_error:
            try:
                segments, info = self.model.transcribe(decode_audio_array(audio_path), beam_size=5)
            except FileNotFoundError:
                return {"error": f"dekoder audio niedostepny ({native_error}); napraw przez: pip install \"av<14\"  "
                                 f"albo zainstaluj ffmpeg"}
            except Exception as ffmpeg_error:
                return {"error": f"{native_error} / ffmpeg: {ffmpeg_error}"}
        texts, weighted_confidence, total_duration, low_confidence, kept = [], 0.0, 0.0, 0, 0
        for segment in segments:
            if getattr(segment, "no_speech_prob", 0) > NO_SPEECH_MAX:
                continue
            confidence = math.exp(segment.avg_logprob) if segment.avg_logprob is not None else 0.0
            duration = max(segment.end - segment.start, 0.01)
            texts.append(segment.text.strip())
            weighted_confidence += confidence * duration
            total_duration += duration
            kept += 1
            if confidence < CONFIDENCE_MIN:
                low_confidence += 1
        return {
            "language": info.language,
            "language_prob": round(info.language_probability, 3),
            "text": " ".join(text for text in texts if text),
            "avg_confidence": round(weighted_confidence / total_duration, 3) if total_duration else None,
            "low_conf_segments": low_confidence,
            "segments": kept,
            "duration_s": round(info.duration) if getattr(info, "duration", None) else None,
        }

    def prepare_table(self, connection):
        connection.execute(TRANSCRIPTIONS)
        for column in ("translated_text", "translation_model"):
            ensure_column(connection, "transcriptions", column)
        connection.execute("DELETE FROM transcriptions")

    def report_missing(self):
        voices_directory = os.path.join(os.path.dirname(os.path.abspath(self.database_path)), "Voices")
        if os.path.isdir(voices_directory):
            exported_files = sum(len(file_names) for _, _, file_names in os.walk(voices_directory))
            print(f"Brak nagran w tabeli voices (wybrana baza: {self.database_path}; "
                  f"katalog Voices zawiera {exported_files} plikow).")
        else:
            print(f"Brak nagran w tabeli voices (wybrana baza: {self.database_path}; brak katalogu Voices).")

    def run(self):
        connection = sqlite3.connect(self.database_path)
        self.prepare_table(connection)
        voices = connection.execute("SELECT artifact, path, exported_path, app, name, file_time_utc FROM voices").fetchall()
        if not voices:
            self.report_missing()
            connection.close()
            return
        self.load_model()
        succeeded = failed = 0
        for number, (artifact, original_path, exported_path, app, name, file_time_utc) in enumerate(voices, 1):
            print(f"  [postęp] nagrania {number}/{len(voices)}")
            audio_path = resolve_audio(self.database_path, exported_path, original_path, app, name)
            if not audio_path or not os.path.exists(audio_path):
                result = {"error": "plik niedostepny"}
            else:
                result = self.transcribe_file(audio_path)
            if "error" in result:
                connection.execute("INSERT INTO transcriptions (artifact, path, app, name, model, file_time_utc, error) "
                                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                   (artifact, audio_path, app, name, WHISPER_MODEL, file_time_utc, result["error"]))
                failed += 1
                if audio_path and os.path.exists(audio_path):
                    print(f"  BLAD {name}: {result['error']}")
                continue
            connection.execute("INSERT INTO transcriptions (artifact, path, app, name, language, language_prob, text, "
                               "avg_confidence, low_conf_segments, segments, duration_s, model, file_time_utc, error) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (artifact, audio_path, app, name, result["language"], result["language_prob"], result["text"],
                                result["avg_confidence"], result["low_conf_segments"], result["segments"],
                                result["duration_s"], WHISPER_MODEL, file_time_utc, None))
            succeeded += 1
            low_confidence_flag = "  [NISKA PEWNOSC]" if result["low_conf_segments"] else ""
            print(f"  {name[:35]:35} {result['language']} pewnosc={result['avg_confidence']}{low_confidence_flag}")
        connection.commit()
        connection.close()
        print(f"\nTranskrypcje: {succeeded} ok, {failed} bledow -> tabela transcriptions w {self.database_path}")


def main():
    parser = argparse.ArgumentParser(description="Zamienia nagrania głosowe na tekst (Whisper, offline)")
    parser.add_argument("db", nargs="?", default=None, help="data.db runu (domyslnie: najnowszy w data/results)")
    args = parser.parse_args()
    database_path = args.db or newest_db()
    if not database_path or not os.path.exists(database_path):
        parser.error("nie znaleziono data.db - uruchom najpierw collect_extracted_data.py albo podaj sciezke")
    Transcriber(database_path).run()


if __name__ == "__main__":
    main()
