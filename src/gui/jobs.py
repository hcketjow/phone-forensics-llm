import os
import queue
import re
import subprocess
import sys
import tarfile
import threading
import time
import zipfile

from adapters import PROJECT_DIR
from gui import store
from offline_mode import OFFLINE_ENVIRONMENT

EXTRACTIONS_DIR = os.path.join(PROJECT_DIR, "data", "extractions")
LOG_DIR = os.path.join(store.APP_DIR, "logs")
PIPELINE = os.path.join(PROJECT_DIR, "src", "pipeline.py")
RESULT_LINE = re.compile(r"Wynik SQLite:\s*(.+data\.db)\s*$")
STAGE_LINE = re.compile(r"^\[(\d)/5\]\s*(.+)")
PROGRESS_LINE = re.compile(r"\[postęp\] (.+?) (\d+)/(\d+)")
SELECTION_LINE = re.compile(r"selekcja (\d+)/(\d+):")
ANALYSIS_LINE = re.compile(r"^\s+\[(\d+)/(\d+)\] ")
VERIFY_LINE = re.compile(r"^\s+weryfikacja (\w+): \d+ tabel")
TEXT_BATCH_LINE = re.compile(r"teksty, partia (\d+)")
STAGES = {1: (3, 15, "Ekstrakcja danych"), 2: (15, 32, "Zdjęcia i OCR"), 3: (32, 38, "Nagrania (Whisper)"),
          4: (38, 45, "Tłumaczenie (Bielik)"), 5: (45, 100, "Agenci (Bielik)")}
STARTABLE = ("dodany", "błąd", "przerwane")
ARCHIVES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")

_queue = queue.Queue()


def to_local_path(path):
    path = path.strip().strip('"').strip("'")
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", path)
    if match:
        return f"/mnt/{match.group(1).lower()}/" + match.group(2).replace("\\", "/")
    return os.path.expanduser(path)


def looks_like_android_root(path):
    data = os.path.join(path, "data")
    return os.path.isdir(data) and any(os.path.isdir(os.path.join(data, directory)) for directory in ("data", "user", "media"))


def find_extraction_root(path):
    if os.path.isdir(os.path.join(path, "Dump")):
        return os.path.join(path, "Dump")
    if looks_like_android_root(path):
        return path
    for current, dirs, _ in os.walk(path):
        depth = os.path.relpath(current, path).count(os.sep)
        if depth >= 3:
            dirs[:] = []
            continue
        for name in dirs:
            candidate = os.path.join(current, name)
            if name.lower() == "dump" or looks_like_android_root(candidate):
                return candidate
    return path


def detected_extractions():
    found = []
    for base in (os.path.join(PROJECT_DIR, "data"), EXTRACTIONS_DIR):
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            path = os.path.join(base, name)
            if name in ("results", "app", "extractions") or not os.path.isdir(path):
                continue
            root = find_extraction_root(path)
            if root != path or looks_like_android_root(path):
                found.append({"name": name, "path": path, "root": root})
    return found


def safe_extract(archive, target):
    os.makedirs(target, exist_ok=True)
    if archive.lower().endswith(".zip"):
        with zipfile.ZipFile(archive) as zip_file:
            base = os.path.realpath(target)
            for member in zip_file.infolist():
                destination = os.path.realpath(os.path.join(target, member.filename))
                if destination != base and not destination.startswith(base + os.sep):
                    raise ValueError(f"niebezpieczna ścieżka w archiwum: {member.filename}")
            zip_file.extractall(target)
    else:
        with tarfile.open(archive) as tar_file:
            tar_file.extractall(target, filter="data")


def is_archive(name):
    return name.lower().endswith(ARCHIVES)


def phone_name(path):
    name = os.path.basename(os.path.normpath(path))
    if name.lower().endswith(".db"):
        return os.path.basename(os.path.dirname(os.path.abspath(path))) or name
    for suffix in ARCHIVES:
        if name.lower().endswith(suffix):
            return name[: -len(suffix)]
    return name


class Progress:
    def __init__(self, phone_id):
        self.phone_id, self.percent, self.label, self.saved_at, self.stage = phone_id, 0.0, "start", 0.0, 0
        self.verified, self.text_batches = 0, 0

    def span(self, start, end, done, total):
        return start + (end - start) * min(1.0, done / max(1, total))

    def feed(self, line):
        if match := STAGE_LINE.search(line):
            self.stage = int(match.group(1))
            start, _, name = STAGES.get(self.stage, (self.percent, 0, match.group(2).strip()))
            return self.set(start, name)
        if self.stage == 5:
            if "profil treści" in line:
                return self.set(46, "Agenci: profil treści tabel")
            if match := SELECTION_LINE.search(line):
                done, total = int(match.group(1)), int(match.group(2))
                return self.set(self.span(46, 60, done, total), f"Agenci: selekcja tabel {done}/{total}")
            if match := ANALYSIS_LINE.match(line):
                done, total = int(match.group(1)), int(match.group(2))
                return self.set(self.span(60, 90, done, total), f"Agenci: analiza tabel {done}/{total}")
            if "Weryfikacja zapisanych tabel" in line:
                return self.set(90, "Agenci: weryfikacja szumu")
            if match := VERIFY_LINE.match(line):
                self.verified += 1
                return self.set(self.span(90, 95, self.verified, 8), f"Agenci: weryfikacja – {match.group(1)}")
            if match := TEXT_BATCH_LINE.search(line):
                self.text_batches += 1
                return self.set(min(97.5, 95 + self.text_batches * 0.1), f"Agenci: wzmianki w tekstach, partia {match.group(1)}")
            if "Łączenie znalezisk" in line:
                return self.set(98, "Łączenie znalezisk i indeks")
            if "Pokrycie względem" in line:
                return self.set(99, "Raport pokrycia")
            return None
        if match := PROGRESS_LINE.search(line):
            start, end, name = STAGES.get(self.stage, (self.percent, self.percent, ""))
            what, done, total = match.group(1), int(match.group(2)), int(match.group(3))
            if self.stage == 2 and what == "OCR":
                return self.set(self.span(28, end, done, total), f"OCR – tekst na obrazach {done}/{total}")
            if self.stage == 2:
                end = 28
            return self.set(self.span(start, end, done, total), f"{name}: {what} {done}/{total}")
        return None

    def set(self, percent, label, force=False):
        percent = max(self.percent, round(percent, 1))
        new_label, advanced = label != self.label, percent - self.percent >= 0.5
        self.percent, self.label = percent, label
        if force or new_label or (advanced and time.monotonic() - self.saved_at > 1.0):
            store.update_phone(self.phone_id, progress=self.percent, stage=self.label)
            self.saved_at = time.monotonic()
        return True


def add_from_path(case_id, path, name=None):
    path = os.path.abspath(to_local_path(path))
    if not os.path.exists(path):
        raise FileNotFoundError(f"nie ma takiej ścieżki: {path}")
    name = (name or "").strip() or phone_name(path)
    if os.path.isfile(path) and os.path.basename(path).endswith(".db"):
        return store.add_phone(case_id, name, path, db_path=path, status="gotowe")
    if os.path.isfile(path) and is_archive(path):
        return store.add_phone(case_id, name, path, status="dodany")
    if not os.path.isdir(path):
        raise ValueError("podaj folder ekstrakcji, archiwum (.zip/.tar) albo bazę data.db")
    return store.add_phone(case_id, name, path, extraction_root=find_extraction_root(path), status="dodany")


def start(phone_id):
    phone = store.get_phone(phone_id)
    if not phone:
        raise ValueError("nie ma takiego telefonu")
    if phone["status"] not in STARTABLE and phone["status"] != "gotowe":
        raise ValueError(f"telefon jest w stanie „{phone['status']}” – nie można go teraz uruchomić")
    source = phone["source_path"] or ""
    if not phone["extraction_root"] and os.path.isfile(source) and is_archive(source):
        uploaded = os.path.realpath(source).startswith(os.path.realpath(EXTRACTIONS_DIR) + os.sep)
        target = (os.path.join(os.path.dirname(source), "rozpakowane") if uploaded
                  else unique_dir(os.path.join(EXTRACTIONS_DIR, safe_name(phone["name"]))))
        store.update_phone(phone_id, status="w kolejce", error=None, stage="czeka w kolejce", progress=0)
        _queue.put(("unpack", phone_id, source, target))
        return
    if not phone["extraction_root"]:
        raise ValueError("ten telefon nie ma folderu ekstrakcji do przetworzenia (dodano gotową bazę)")
    store.update_phone(phone_id, status="w kolejce", error=None, stage="czeka w kolejce", progress=0)
    _queue.put(("pipeline", phone_id))


restart = start


def safe_name(name):
    return re.sub(r"[^\w\-.()]", "_", name) or "telefon"


def unique_dir(path):
    candidate, number = path, 2
    while os.path.exists(candidate):
        candidate, number = f"{path}_{number}", number + 1
    return candidate


def _run_pipeline(phone_id):
    phone = store.get_phone(phone_id)
    if not phone:
        return
    os.makedirs(LOG_DIR, exist_ok=True)
    log_path = os.path.join(LOG_DIR, f"telefon_{phone_id}.log")
    store.update_phone(phone_id, status="przetwarzanie", stage="start", log_path=log_path, error=None, progress=1)
    result, progress = None, Progress(phone_id)
    with open(log_path, "w", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, "-u", PIPELINE, phone["extraction_root"]], cwd=PROJECT_DIR,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                   env={**os.environ, **OFFLINE_ENVIRONMENT, "PYTHONUNBUFFERED": "1"})
        for line in process.stdout:
            log.write(line)
            log.flush()
            progress.feed(line)
            if match := RESULT_LINE.search(line):
                result = match.group(1).strip()
        code = process.wait()
    if result and not os.path.isabs(result):
        result = os.path.join(PROJECT_DIR, result)
    if code == 0 and result and os.path.exists(result):
        store.update_phone(phone_id, status="gotowe", stage="zakończono", progress=100, db_path=result, finished_at=store.now())
    else:
        store.update_phone(phone_id, status="błąd", error=f"pipeline zakończył się kodem {code} – szczegóły w logu",
                           finished_at=store.now())


def _worker():
    while True:
        job = _queue.get()
        try:
            if job[0] == "unpack":
                _, phone_id, archive, target = job
                store.update_phone(phone_id, status="przetwarzanie", stage="Rozpakowywanie archiwum", progress=1)
                safe_extract(archive, target)
                store.update_phone(phone_id, extraction_root=find_extraction_root(target))
                _run_pipeline(phone_id)
            elif job[0] == "pipeline":
                _run_pipeline(job[1])
        except Exception as error:
            store.update_phone(job[1], status="błąd", error=str(error), finished_at=store.now())
        finally:
            _queue.task_done()


def start_worker():
    store.mark_interrupted()
    threading.Thread(target=_worker, daemon=True, name="pipeline-queue").start()


def enqueue_uploaded(case_id, upload_dir, name):
    entries = os.listdir(upload_dir)
    if len(entries) == 1 and os.path.isfile(os.path.join(upload_dir, entries[0])) and is_archive(entries[0]):
        archive = os.path.join(upload_dir, entries[0])
        return store.add_phone(case_id, name or phone_name(archive), archive, status="dodany")
    return store.add_phone(case_id, name or os.path.basename(upload_dir), upload_dir,
                           extraction_root=find_extraction_root(upload_dir), status="dodany")
