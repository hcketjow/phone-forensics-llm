import offline_mode
import argparse
import glob
import math
import os
import re
import sqlite3
import subprocess

import numpy
import torch
from faster_whisper import WhisperModel

from adapters import (
    CONFIDENCE_MIN, EXTRACTION_DIR, NO_SPEECH_MAX, RESULTS_DIR, TRANSCRIPTIONS, WHISPER_MODEL,
)


def newest_db(results_dir, extraction_dir=None):
    database_paths = sorted(glob.glob(os.path.join(results_dir, "*", "data.db")), key=os.path.getmtime)
    if extraction_dir:
        extraction_name = os.path.basename(os.path.dirname(os.path.abspath(extraction_dir)))
        result_prefix = re.sub(r"[^\w\-.]", "_", extraction_name) + "_"
        matching_paths = [
            path for path in database_paths
            if os.path.basename(os.path.dirname(path)).startswith(result_prefix)
        ]
        if matching_paths:
            return matching_paths[-1]
    return database_paths[-1] if database_paths else None


def load_model():
    cuda = torch.cuda.is_available()
    device, compute = ("cuda", "float16") if cuda else ("cpu", "int8")
    print(f"Whisper: model={WHISPER_MODEL} device={device} compute={compute}")
    return WhisperModel(WHISPER_MODEL, device=device, compute_type=compute, local_files_only=offline_mode.LOCAL_FILES_ONLY)


def decode_audio_array(audio_path, sample_rate=16000):
    command = ["ffmpeg", "-nostdin", "-threads", "0", "-i", audio_path,
               "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "1", "-ar", str(sample_rate), "-"]
    process = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if process.returncode != 0:
        raise RuntimeError("ffmpeg nie zdekodowal audio: " + process.stderr.decode(errors="ignore")[-300:])
    return numpy.frombuffer(process.stdout, dtype=numpy.float32).copy()


def transcribe_file(model, audio_path):
    try:
        segments, info = model.transcribe(audio_path, beam_size=5)
    except Exception as native_decoder_error:
        try:
            segments, info = model.transcribe(decode_audio_array(audio_path), beam_size=5)
        except FileNotFoundError:
            return {"error": f"dekoder audio niedostepny ({native_decoder_error}); napraw przez: pip install \"av<14\"  "
                             f"albo zainstaluj ffmpeg"}
        except Exception as fallback_decoder_error:
            return {"error": f"{native_decoder_error} / ffmpeg: {fallback_decoder_error}"}
    transcribed_texts, weighted_confidence, total_duration, low_confidence_segments, kept_segments = [], 0.0, 0.0, 0, 0
    for segment in segments:
        if getattr(segment, "no_speech_prob", 0) > NO_SPEECH_MAX:
            continue
        confidence = math.exp(segment.avg_logprob) if segment.avg_logprob is not None else 0.0
        duration = max(segment.end - segment.start, 0.01)
        transcribed_texts.append(segment.text.strip())
        weighted_confidence += confidence * duration
        total_duration += duration
        kept_segments += 1
        if confidence < CONFIDENCE_MIN:
            low_confidence_segments += 1
    return {
        "language": info.language,
        "language_prob": round(info.language_probability, 3),
        "text": " ".join(text for text in transcribed_texts if text),
        "avg_confidence": round(weighted_confidence / total_duration, 3) if total_duration else None,
        "low_conf_segments": low_confidence_segments,
        "segments": kept_segments,
        "duration_s": round(info.duration) if getattr(info, "duration", None) else None,
    }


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


def run(database_path):
    database_connection = sqlite3.connect(database_path)
    database_connection.execute(TRANSCRIPTIONS)
    for column in ("translated_text", "translation_model"):
        columns = {row[1] for row in database_connection.execute("PRAGMA table_info(transcriptions)")}
        if column not in columns:
            database_connection.execute(f"ALTER TABLE transcriptions ADD COLUMN {column} TEXT")
    database_connection.execute("DELETE FROM transcriptions")
    voice_records = database_connection.execute(
        "SELECT artifact, path, exported_path, app, name, file_time_utc FROM voices").fetchall()
    if not voice_records:
        voices_directory = os.path.join(os.path.dirname(os.path.abspath(database_path)), "Voices")
        if os.path.isdir(voices_directory):
            exported_files = sum(len(file_names) for _, _, file_names in os.walk(voices_directory))
            print(f"Brak nagran w tabeli voices (wybrana baza: {database_path}; "
                  f"katalog Voices zawiera {exported_files} plikow).")
        else:
            print(f"Brak nagran w tabeli voices (wybrana baza: {database_path}; "
                  "brak katalogu Voices).")
        database_connection.close()
        return
    whisper_model = load_model()
    successful_transcriptions = failed_transcriptions = 0
    for index, (artifact_id, original_path, exported_path, application, file_name,
                file_time_utc) in enumerate(voice_records, 1):
        print(f"  [postęp] nagrania {index}/{len(voice_records)}")
        resolved_audio_path = resolve_audio(
            database_path, exported_path, original_path, application, file_name
        )
        if not resolved_audio_path or not os.path.exists(resolved_audio_path):
            database_connection.execute("INSERT INTO transcriptions (artifact, path, app, name, model, file_time_utc, error) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (artifact_id, resolved_audio_path, application, file_name, WHISPER_MODEL, file_time_utc,
                        "plik niedostepny"))
            failed_transcriptions += 1
            continue
        transcription_result = transcribe_file(whisper_model, resolved_audio_path)
        if "error" in transcription_result:
            database_connection.execute("INSERT INTO transcriptions (artifact, path, app, name, model, file_time_utc, error) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (artifact_id, resolved_audio_path, application, file_name, WHISPER_MODEL, file_time_utc,
                        transcription_result["error"]))
            failed_transcriptions += 1
            print(f"  BLAD {file_name}: {transcription_result['error']}")
            continue
        database_connection.execute("INSERT INTO transcriptions (artifact, path, app, name, language, language_prob, text, "
                   "avg_confidence, low_conf_segments, segments, duration_s, model, file_time_utc, error) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (artifact_id, resolved_audio_path, application, file_name, transcription_result["language"],
                    transcription_result["language_prob"], transcription_result["text"],
                    transcription_result["avg_confidence"], transcription_result["low_conf_segments"],
                    transcription_result["segments"], transcription_result["duration_s"],
                    WHISPER_MODEL, file_time_utc, None))
        successful_transcriptions += 1
        low_confidence_flag = "  [NISKA PEWNOSC]" if transcription_result["low_conf_segments"] else ""
        print(f"  {file_name[:35]:35} {transcription_result['language']} "
              f"pewnosc={transcription_result['avg_confidence']}{low_confidence_flag}")
    database_connection.commit()
    database_connection.close()
    print(f"\nTranskrypcje: {successful_transcriptions} ok, {failed_transcriptions} bledow -> "
          f"tabela transcriptions w {database_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", nargs="?", default=None, help="data.db runu (domyslnie: najnowszy w data/results)")
    command_line_arguments = parser.parse_args()
    database_path = command_line_arguments.db or newest_db(RESULTS_DIR, EXTRACTION_DIR)
    if not database_path or not os.path.exists(database_path):
        parser.error("nie znaleziono data.db - uruchom najpierw collect_extracted_data.py albo podaj sciezke")
    run(database_path)


if __name__ == "__main__":
    main()
