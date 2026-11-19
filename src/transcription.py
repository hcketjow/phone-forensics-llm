"""Transkrypcja nagran glosowych (tabela `voices` w data.db) modelem Whisper.

Uruchamiany jako osobny etap PO collect_extracted_data.py i PRZED Bielikiem (zwalnia GPU po
sobie, zgodnie z ograniczeniem 8 GB). Dla kazdego nagrania zapisuje tekst, wykryty jezyk oraz
srednia pewnosc (i liczbe niepewnych segmentow), aby w opinii mozna bylo oznaczyc fragmenty
niepewne. Wynik trafia do tabeli `transcriptions` w tym samym data.db, z odwolaniem do artefaktu.

Uzycie:
    python transcription.py                      # najnowszy run w data/results
    python transcription.py sciezka/do/data.db   # konkretny run
"""
import argparse
import glob
import math
import os
import sqlite3
import subprocess
from adapters import CONFIDENCE_MIN, NO_SPEECH_MAX, RESULTS_DIR, TRANSCRIPTIONS, WHISPER_MODEL
import numpy as np
import torch
from faster_whisper import WhisperModel


def newest_db(results_dir):
    database_paths = sorted(glob.glob(os.path.join(results_dir, "*", "data.db")), key=os.path.getmtime)
    return database_paths[-1] if database_paths else None


def load_model():
    """faster-whisper: GPU gdy dostepne (float16), inaczej CPU (int8)."""
    cuda = torch.cuda.is_available()
    device, compute = ("cuda", "float16") if cuda else ("cpu", "int8")
    print(f"Whisper: model={WHISPER_MODEL} device={device} compute={compute}")
    return WhisperModel(WHISPER_MODEL, device=device, compute_type=compute)


def decode_audio_array(audio_path, sample_rate=16000):
    """Dekoduje audio do 16 kHz mono float32 przez ffmpeg. Omija wewnetrzny dekoder PyAV
    faster-whisper (niezgodnosc wersji `av`: open() ... 'metadata_errors')."""
    command = ["ffmpeg", "-nostdin", "-threads", "0", "-i", audio_path,
               "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "1", "-ar", str(sample_rate), "-"]
    process = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if process.returncode != 0:
        raise RuntimeError("ffmpeg nie zdekodowal audio: " + process.stderr.decode(errors="ignore")[-300:])
    return np.frombuffer(process.stdout, dtype=np.float32).copy()


def transcribe_file(model, audio_path):
    """Zwraca dict z tekstem, jezykiem i pewnoscia, albo {'error': ...}."""
    try:
        segments, info = model.transcribe(audio_path, beam_size=5)   # natywny dekoder (PyAV) - najszybszy
    except Exception as native_decoder_error:                      # niezgodnosc `av` -> dekoduj ffmegiem
        try:
            segments, info = model.transcribe(decode_audio_array(audio_path), beam_size=5)
        except FileNotFoundError:
            return {"error": f"dekoder audio niedostepny ({native_decoder_error}); napraw przez: pip install \"av<14\"  "
                             f"albo zainstaluj ffmpeg"}
        except Exception as fallback_decoder_error:              # noqa: BLE001 - raport, nie przerywaj partii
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
    """Sciezka do pliku audio. Najpierw ta z bazy (exported_path, potem path), a gdy run
    przeniesiono - katalog Voices/ liczony z polozenia data.db (Voices/<app>/<name>)."""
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
    if file_name and os.path.isdir(voices_directory):             # ostatecznie: szukaj po nazwie w drzewie
        for current_directory, _, file_names in os.walk(voices_directory):
            if file_name in file_names:
                return os.path.join(current_directory, file_name)
    return exported_path or original_path


def run(database_path):
    database_connection = sqlite3.connect(database_path)
    database_connection.execute(TRANSCRIPTIONS)
    database_connection.execute("DELETE FROM transcriptions")
    voice_records = database_connection.execute(
        "SELECT artifact, path, exported_path, app, name, file_time_utc FROM voices").fetchall()
    if not voice_records:
        print("Brak nagran w tabeli voices.")
        database_connection.close()
        return
    whisper_model = load_model()
    successful_transcriptions = failed_transcriptions = 0
    for artifact_id, original_path, exported_path, application, file_name, file_time_utc in voice_records:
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
    database_path = command_line_arguments.db or newest_db(RESULTS_DIR)
    if not database_path or not os.path.exists(database_path):
        parser.error("nie znaleziono data.db - uruchom najpierw collect_extracted_data.py albo podaj sciezke")
    run(database_path)


if __name__ == "__main__":
    main()
