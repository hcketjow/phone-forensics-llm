"""Przetwarzanie telefonów w tle: kolejka uruchamia pipeline.py dla kolejnych ekstrakcji (po jednej
naraz – wszystkie kroki korzystają z tego samego GPU), zapisuje log i ścieżkę wynikowej bazy."""
import os
import queue
import re
import subprocess
import sys
import tarfile
import threading
import zipfile

from adapters import PROJECT_DIR
from gui import store

EXTRACTIONS_DIR = os.path.join(PROJECT_DIR, "data", "extractions")
LOG_DIR = os.path.join(store.APP_DIR, "logs")
PIPELINE = os.path.join(PROJECT_DIR, "src", "pipeline.py")
RESULT_LINE = re.compile(r"Wynik SQLite:\s*(.+data\.db)\s*$")
STAGE_LINE = re.compile(r"\[(\d)/5\]\s*(.+)")
ARCHIVES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")

_queue = queue.Queue()


def to_local_path(path):
    """Ścieżka wklejona z Eksploratora Windows ("C:\\Users\\...") -> ścieżka w WSL (/mnt/c/Users/...)."""
    path = path.strip().strip('"').strip("'")
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", path)
    if match:
        return f"/mnt/{match.group(1).lower()}/" + match.group(2).replace("\\", "/")
    return os.path.expanduser(path)


def looks_like_android_root(path):
    data = os.path.join(path, "data")
    return os.path.isdir(data) and any(os.path.isdir(os.path.join(data, d)) for d in ("data", "user", "media"))


def find_extraction_root(path):
    """Folder ze zrzutem systemu plików telefonu: "Dump" z ekstrakcji FFS albo folder, który sam
    wygląda jak katalog główny Androida. Szuka do 3 poziomów w głąb."""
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
    """Ekstrakcje leżące już w data/ i data/extractions/ – można je dodać bez kopiowania."""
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
    """Rozpakowanie archiwum bez wychodzenia poza katalog docelowy (ścieżki "../", linki)."""
    os.makedirs(target, exist_ok=True)
    if archive.lower().endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            base = os.path.realpath(target)
            for member in z.infolist():
                destination = os.path.realpath(os.path.join(target, member.filename))
                if destination != base and not destination.startswith(base + os.sep):
                    raise ValueError(f"niebezpieczna ścieżka w archiwum: {member.filename}")
            z.extractall(target)
    else:
        with tarfile.open(archive) as t:
            t.extractall(target, filter="data")


def is_archive(name):
    return name.lower().endswith(ARCHIVES)


def phone_name(path):
    name = os.path.basename(os.path.normpath(path))
    if name.lower().endswith(".db"):   # baza wyników: nazwą jest folder runu, np. EXTRACTION_FFS_A16__2026-...
        return os.path.basename(os.path.dirname(os.path.abspath(path))) or name
    for suffix in ARCHIVES:
        if name.lower().endswith(suffix):
            return name[: -len(suffix)]
    return name


def add_from_path(case_id, path, name=None):
    """Dodaje telefon z folderu ekstrakcji, archiwum albo gotowej bazy data.db."""
    path = os.path.abspath(to_local_path(path))
    if not os.path.exists(path):
        raise FileNotFoundError(f"nie ma takiej ścieżki: {path}")
    name = (name or "").strip() or phone_name(path)
    if os.path.isfile(path) and os.path.basename(path).endswith(".db"):
        return store.add_phone(case_id, name, path, db_path=path, status="gotowe")
    if os.path.isfile(path) and is_archive(path):
        target = unique_dir(os.path.join(EXTRACTIONS_DIR, safe_name(name)))
        phone_id = store.add_phone(case_id, name, path, status="w kolejce")
        _queue.put(("unpack", phone_id, path, target))
        return phone_id
    if not os.path.isdir(path):
        raise ValueError("podaj folder ekstrakcji, archiwum (.zip/.tar) albo bazę data.db")
    phone_id = store.add_phone(case_id, name, path, extraction_root=find_extraction_root(path))
    _queue.put(("pipeline", phone_id))
    return phone_id


def restart(phone_id):
    phone = store.get_phone(phone_id)
    if not phone or not phone["extraction_root"]:
        raise ValueError("ten telefon nie ma folderu ekstrakcji do ponownego przetworzenia")
    store.update_phone(phone_id, status="w kolejce", error=None, stage="")
    _queue.put(("pipeline", phone_id))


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
    store.update_phone(phone_id, status="przetwarzanie", stage="start", log_path=log_path, error=None)
    result, stage = None, ""
    with open(log_path, "w", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, "-u", PIPELINE, phone["extraction_root"]], cwd=PROJECT_DIR,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                   env={**os.environ, "PYTHONUNBUFFERED": "1"})
        for line in process.stdout:
            log.write(line)
            log.flush()
            if match := STAGE_LINE.search(line):
                stage = f"{match.group(1)}/5 {match.group(2).strip()}"
                store.update_phone(phone_id, stage=stage)
            if match := RESULT_LINE.search(line):
                result = match.group(1).strip()
        code = process.wait()
    if result and not os.path.isabs(result):
        result = os.path.join(PROJECT_DIR, result)
    if code == 0 and result and os.path.exists(result):
        store.update_phone(phone_id, status="gotowe", stage="5/5 zakończono", db_path=result, finished_at=store.now())
    else:
        store.update_phone(phone_id, status="błąd", error=f"pipeline zakończył się kodem {code} – szczegóły w logu",
                           finished_at=store.now())


def _worker():
    while True:
        job = _queue.get()
        try:
            if job[0] == "unpack":
                _, phone_id, archive, target = job
                store.update_phone(phone_id, status="przetwarzanie", stage="rozpakowywanie archiwum")
                safe_extract(archive, target)
                store.update_phone(phone_id, extraction_root=find_extraction_root(target))
                _run_pipeline(phone_id)
            elif job[0] == "pipeline":
                _run_pipeline(job[1])
        except Exception as error:  # błąd jednego telefonu nie zatrzymuje kolejki
            store.update_phone(job[1], status="błąd", error=str(error), finished_at=store.now())
        finally:
            _queue.task_done()


def start_worker():
    store.mark_interrupted()
    threading.Thread(target=_worker, daemon=True, name="pipeline-queue").start()


def enqueue_uploaded(case_id, upload_dir, name):
    """Po przesłaniu folderu lub archiwum z przeglądarki: archiwum -> rozpakuj, folder -> pipeline."""
    entries = os.listdir(upload_dir)
    if len(entries) == 1 and os.path.isfile(os.path.join(upload_dir, entries[0])) and is_archive(entries[0]):
        archive = os.path.join(upload_dir, entries[0])
        phone_id = store.add_phone(case_id, name or phone_name(archive), archive, status="w kolejce")
        _queue.put(("unpack", phone_id, archive, os.path.join(upload_dir, "rozpakowane")))
        return phone_id
    phone_id = store.add_phone(case_id, name or os.path.basename(upload_dir), upload_dir,
                               extraction_root=find_extraction_root(upload_dir))
    _queue.put(("pipeline", phone_id))
    return phone_id
