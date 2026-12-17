import os
import queue
import re
import subprocess
import sys
import tarfile
import threading
import time
import zipfile

from config import PROJECT_DIR, project_path
from enums import JobKind, PhoneStatus
from gui.store import APP_DIR, case_store
from offline_mode import OFFLINE_ENVIRONMENT
from timeutil import now

EXTRACTIONS_DIR = os.path.join(PROJECT_DIR, "data", "extractions")
LOG_DIR = os.path.join(APP_DIR, "logs")
PIPELINE = os.path.join(PROJECT_DIR, "src", "pipeline.py")
RESULT_LINE = re.compile(r"Wynik SQLite:\s*(.+data\.db)\s*$")
STAGE_LINE = re.compile(r"^\[(\d)/4\]\s*(.+)")
PROGRESS_LINE = re.compile(r"\[postęp\] (.+?) (\d+)/(\d+)")
STAGES = {1: (3, 35, "Ekstrakcja danych"), 2: (35, 65, "Zdjęcia i OCR"), 3: (65, 80, "Nagrania (Whisper)"), 4: (80, 97, "Tłumaczenie (Bielik)")}
STARTABLE = (PhoneStatus.ADDED, PhoneStatus.ERROR, PhoneStatus.INTERRUPTED)
ARCHIVES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")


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
            if name in ("results", "app", "extractions", "aleapp") or not os.path.isdir(path):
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

    def span(self, start, end, done, total):
        return start + (end - start) * min(1.0, done / max(1, total))

    def feed(self, line):
        if match := STAGE_LINE.search(line):
            self.stage = int(match.group(1))
            start, _, name = STAGES.get(self.stage, (self.percent, 0, match.group(2).strip()))
            return self.set(start, name)
        if line.startswith("ALEAPP"):
            return self.set(20, "Ekstrakcja: ALEAPP")
        if line.startswith("Wspólne tabele"):
            return self.set(97, "Budowanie wspólnych tabel")
        if match := PROGRESS_LINE.search(line):
            start, end, name = STAGES.get(self.stage, (self.percent, self.percent, ""))
            what, done, total = match.group(1), int(match.group(2)), int(match.group(3))
            if self.stage == 2 and what == "OCR":
                return self.set(self.span(58, end, done, total), f"OCR – tekst na obrazach {done}/{total}")
            if self.stage == 2:
                end = 58
            return self.set(self.span(start, end, done, total), f"{name}: {what} {done}/{total}")
        return None

    def set(self, percent, label, force=False):
        percent = max(self.percent, round(percent, 1))
        new_label, advanced = label != self.label, percent - self.percent >= 0.5
        self.percent, self.label = percent, label
        if force or new_label or (advanced and time.monotonic() - self.saved_at > 1.0):
            case_store.update_phone(self.phone_id, progress=self.percent, stage=self.label)
            self.saved_at = time.monotonic()
        return True


def safe_name(name):
    return re.sub(r"[^\w\-.()]", "_", name) or "telefon"


def unique_dir(path):
    candidate, number = path, 2
    while os.path.exists(candidate):
        candidate, number = f"{path}_{number}", number + 1
    return candidate


class PipelineQueue:
    def __init__(self):
        self.jobs = queue.Queue()

    def add_from_path(self, case_id, path, name=None):
        path = os.path.abspath(to_local_path(path))
        if not os.path.exists(path):
            raise FileNotFoundError(f"nie ma takiej ścieżki: {path}")
        name = (name or "").strip() or phone_name(path)
        if os.path.isfile(path) and os.path.basename(path).endswith(".db"):
            return case_store.add_phone(case_id, name, path, db_path=path, status=PhoneStatus.READY)
        if os.path.isfile(path) and is_archive(path):
            return case_store.add_phone(case_id, name, path, status=PhoneStatus.ADDED)
        if not os.path.isdir(path):
            raise ValueError("podaj folder ekstrakcji, archiwum (.zip/.tar) albo bazę data.db")
        return case_store.add_phone(case_id, name, path, extraction_root=find_extraction_root(path), status=PhoneStatus.ADDED)

    def add_uploaded(self, case_id, upload_dir, name):
        entries = os.listdir(upload_dir)
        if len(entries) == 1 and os.path.isfile(os.path.join(upload_dir, entries[0])) and is_archive(entries[0]):
            archive = os.path.join(upload_dir, entries[0])
            return case_store.add_phone(case_id, name or phone_name(archive), archive, status=PhoneStatus.ADDED)
        return case_store.add_phone(case_id, name or os.path.basename(upload_dir), upload_dir,
                                    extraction_root=find_extraction_root(upload_dir), status=PhoneStatus.ADDED)

    def start(self, phone_id):
        phone = case_store.get_phone(phone_id)
        if not phone:
            raise ValueError("nie ma takiego telefonu")
        if phone["status"] not in STARTABLE and phone["status"] != PhoneStatus.READY:
            raise ValueError(f"telefon jest w stanie „{phone['status']}” – nie można go teraz uruchomić")
        source = phone["source_path"] or ""
        if not phone["extraction_root"] and os.path.isfile(source) and is_archive(source):
            uploaded = os.path.realpath(source).startswith(os.path.realpath(EXTRACTIONS_DIR) + os.sep)
            target = (os.path.join(os.path.dirname(source), "rozpakowane") if uploaded
                      else unique_dir(os.path.join(EXTRACTIONS_DIR, safe_name(phone["name"]))))
            self.enqueue(phone_id, JobKind.UNPACK, source, target)
            return
        if not phone["extraction_root"]:
            raise ValueError("ten telefon nie ma folderu ekstrakcji do przetworzenia (dodano gotową bazę)")
        self.enqueue(phone_id, JobKind.PIPELINE)

    def enqueue(self, phone_id, kind, *arguments):
        case_store.update_phone(phone_id, status=PhoneStatus.QUEUED, error=None, stage="czeka w kolejce", progress=0)
        self.jobs.put((kind, phone_id, *arguments))

    def run_pipeline(self, phone_id):
        phone = case_store.get_phone(phone_id)
        if not phone:
            return
        os.makedirs(LOG_DIR, exist_ok=True)
        log_path = os.path.join(LOG_DIR, f"telefon_{phone_id}.log")
        case_store.update_phone(phone_id, status=PhoneStatus.PROCESSING, stage="start", log_path=log_path, error=None, progress=1)
        result, progress = None, Progress(phone_id)
        with open(log_path, "w", encoding="utf-8") as log:
            process = subprocess.Popen([sys.executable, "-u", PIPELINE, phone["extraction_root"]], cwd=PROJECT_DIR,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                       env={**os.environ, **OFFLINE_ENVIRONMENT, "PYTHONUNBUFFERED": "1"})
            for line in process.stdout or ():
                log.write(line)
                log.flush()
                progress.feed(line)
                if match := RESULT_LINE.search(line):
                    result = match.group(1).strip()
            exit_code = process.wait()
        if result:
            result = project_path(result)
        if exit_code == 0 and result and os.path.exists(result):
            case_store.update_phone(phone_id, status=PhoneStatus.READY, stage="zakończono", progress=100, db_path=result, finished_at=now())
        else:
            case_store.update_phone(phone_id, status=PhoneStatus.ERROR, error=f"pipeline zakończył się kodem {exit_code} – szczegóły w logu",
                                    finished_at=now())

    def work(self):
        while True:
            job = self.jobs.get()
            try:
                if job[0] == JobKind.UNPACK:
                    _, phone_id, archive, target = job
                    case_store.update_phone(phone_id, status=PhoneStatus.PROCESSING, stage="Rozpakowywanie archiwum", progress=1)
                    safe_extract(archive, target)
                    case_store.update_phone(phone_id, extraction_root=find_extraction_root(target))
                    self.run_pipeline(phone_id)
                elif job[0] == JobKind.PIPELINE:
                    self.run_pipeline(job[1])
            except Exception as error:
                case_store.update_phone(job[1], status=PhoneStatus.ERROR, error=str(error), finished_at=now())
            finally:
                self.jobs.task_done()

    def start_worker(self):
        case_store.mark_interrupted()
        threading.Thread(target=self.work, daemon=True, name="pipeline-queue").start()


pipeline_queue = PipelineQueue()
