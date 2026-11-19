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
from config import WHISPER_MODEL

RESULTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "results")
CONFIDENCE_MIN = 0.60   # segment ponizej tej pewnosci (exp(avg_logprob)) liczony jako niepewny
NO_SPEECH_MAX = 0.60    # segment z wyzszym prawdopodobienstwem ciszy pomijany jako nie-mowa

TRANSCRIPTIONS = """CREATE TABLE IF NOT EXISTS transcriptions (
    artifact, path, app, name, language, language_prob REAL, text,
    avg_confidence REAL, low_conf_segments INTEGER, segments INTEGER,
    duration_s INTEGER, model, file_time_utc, error)"""


def newest_db(results_dir):
    runs = sorted(glob.glob(os.path.join(results_dir, "*", "data.db")), key=os.path.getmtime)
    return runs[-1] if runs else None


def load_model():
    """faster-whisper: GPU gdy dostepne (float16), inaczej CPU (int8). Import leniwy, aby modul
    dalo sie zaimportowac bez biblioteki."""
    from faster_whisper import WhisperModel
    try:
        import torch
        cuda = torch.cuda.is_available()
    except ImportError:
        cuda = False
    device, compute = ("cuda", "float16") if cuda else ("cpu", "int8")
    print(f"Whisper: model={WHISPER_MODEL} device={device} compute={compute}")
    return WhisperModel(WHISPER_MODEL, device=device, compute_type=compute)


def decode_audio_array(path, sr=16000):
    """Dekoduje audio do 16 kHz mono float32 przez ffmpeg. Omija wewnetrzny dekoder PyAV
    faster-whisper (niezgodnosc wersji `av`: open() ... 'metadata_errors')."""
    import numpy as np
    cmd = ["ffmpeg", "-nostdin", "-threads", "0", "-i", path,
           "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "1", "-ar", str(sr), "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg nie zdekodowal audio: " + proc.stderr.decode(errors="ignore")[-300:])
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def transcribe_file(model, path):
    """Zwraca dict z tekstem, jezykiem i pewnoscia, albo {'error': ...}."""
    try:
        segments, info = model.transcribe(path, beam_size=5)   # natywny dekoder (PyAV) - najszybszy
    except Exception as e1:                                     # niezgodnosc `av` -> dekoduj ffmpegiem
        try:
            segments, info = model.transcribe(decode_audio_array(path), beam_size=5)
        except FileNotFoundError:
            return {"error": f"dekoder audio niedostepny ({e1}); napraw przez: pip install \"av<14\"  "
                             f"albo zainstaluj ffmpeg"}
        except Exception as e2:                                 # noqa: BLE001 - raport, nie przerywaj partii
            return {"error": f"{e1} / ffmpeg: {e2}"}
    texts, weighted, total, low, kept = [], 0.0, 0.0, 0, 0
    for s in segments:
        if getattr(s, "no_speech_prob", 0) > NO_SPEECH_MAX:
            continue
        conf = math.exp(s.avg_logprob) if s.avg_logprob is not None else 0.0
        dur = max(s.end - s.start, 0.01)
        texts.append(s.text.strip())
        weighted += conf * dur
        total += dur
        kept += 1
        if conf < CONFIDENCE_MIN:
            low += 1
    return {
        "language": info.language,
        "language_prob": round(info.language_probability, 3),
        "text": " ".join(t for t in texts if t),
        "avg_confidence": round(weighted / total, 3) if total else None,
        "low_conf_segments": low,
        "segments": kept,
        "duration_s": round(info.duration) if getattr(info, "duration", None) else None,
    }


def resolve_audio(db_path, exported, path, app, name):
    """Sciezka do pliku audio. Najpierw ta z bazy (exported_path, potem path), a gdy run
    przeniesiono - katalog Voices/ liczony z polozenia data.db (Voices/<app>/<name>)."""
    for cand in (exported, path):
        if cand and os.path.exists(cand):
            return cand
    voices_dir = os.path.join(os.path.dirname(os.path.abspath(db_path)), "Voices")
    for cand in (os.path.join(voices_dir, app or "", name or ""), os.path.join(voices_dir, name or "")):
        if name and os.path.exists(cand):
            return cand
    if name and os.path.isdir(voices_dir):                       # ostatecznie: szukaj po nazwie w drzewie
        for directory, _, files in os.walk(voices_dir):
            if name in files:
                return os.path.join(directory, name)
    return exported or path


def run(db_path):
    db = sqlite3.connect(db_path)
    db.execute(TRANSCRIPTIONS)
    db.execute("DELETE FROM transcriptions")
    voices = db.execute(
        "SELECT artifact, path, exported_path, app, name, file_time_utc FROM voices").fetchall()
    if not voices:
        print("Brak nagran w tabeli voices.")
        db.close()
        return
    model = load_model()
    done = failed = 0
    for artifact, path, exported, app, name, file_time in voices:
        audio = resolve_audio(db_path, exported, path, app, name)
        if not audio or not os.path.exists(audio):
            db.execute("INSERT INTO transcriptions (artifact, path, app, name, model, file_time_utc, error) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (artifact, audio, app, name, WHISPER_MODEL, file_time, "plik niedostepny"))
            failed += 1
            continue
        r = transcribe_file(model, audio)
        if "error" in r:
            db.execute("INSERT INTO transcriptions (artifact, path, app, name, model, file_time_utc, error) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (artifact, audio, app, name, WHISPER_MODEL, file_time, r["error"]))
            failed += 1
            print(f"  BLAD {name}: {r['error']}")
            continue
        db.execute("INSERT INTO transcriptions (artifact, path, app, name, language, language_prob, text, "
                   "avg_confidence, low_conf_segments, segments, duration_s, model, file_time_utc, error) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (artifact, audio, app, name, r["language"], r["language_prob"], r["text"],
                    r["avg_confidence"], r["low_conf_segments"], r["segments"], r["duration_s"],
                    WHISPER_MODEL, file_time, None))
        done += 1
        flag = "  [NISKA PEWNOSC]" if r["low_conf_segments"] else ""
        print(f"  {name[:35]:35} {r['language']} pewnosc={r['avg_confidence']}{flag}")
    db.commit()
    db.close()
    print(f"\nTranskrypcje: {done} ok, {failed} bledow -> tabela transcriptions w {db_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", nargs="?", default=None, help="data.db runu (domyslnie: najnowszy w data/results)")
    args = parser.parse_args()
    db_path = args.db or newest_db(RESULTS_DIR)
    if not db_path or not os.path.exists(db_path):
        parser.error("nie znaleziono data.db - uruchom najpierw collect_extracted_data.py albo podaj sciezke")
    run(db_path)


if __name__ == "__main__":
    main()
