import argparse
import json
import mimetypes
import os
import re
import shutil
import threading
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from adapters import BIELIK_MODEL, OLLAMA_NUM_GPU, PROJECT_DIR
from gui import clusters, embeddings, jobs, owners, records, tabs, tools, topics
from gui.store import case_store, now
from ollama_env import estimate_tokens, request_ctx

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CHAT_PROMPT = os.path.join(PROJECT_DIR, "prompts", "case_chat.md")
OLLAMA = "http://127.0.0.1:11434"
CHAT_OPTIONS = {"temperature": 0, "num_ctx": 8192, "num_predict": 1200, "repeat_penalty": 1.1, "num_gpu": OLLAMA_NUM_GPU}
CHAT_HISTORY_TURNS = 6
CHAT_HISTORY_TOKENS = 1500
UPLOADS = {}
PENDING = {}
PENDING_LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def inside(path, roots):
    real = os.path.realpath(path)
    return any(real == os.path.realpath(root) or real.startswith(os.path.realpath(root) + os.sep) for root in roots if root)


def phone_or_404(phone_id):
    phone = case_store.get_phone(int(phone_id))
    if not phone:
        raise ApiError(404, "nie ma takiego telefonu")
    return phone


def ready_db(phone):
    if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
        raise ApiError(409, f"dane telefonu nie są jeszcze gotowe (status: {phone['status']})")
    if not records.ready(phone["db_path"]):
        raise ApiError(409, "baza nie ma jeszcze wspólnych tabel – uruchom: python src/unified.py \"" + phone["db_path"] + "\"")
    return phone["db_path"]


def case_or_404(case_id):
    case = case_store.get_case(int(case_id))
    if not case:
        raise ApiError(404, "nie ma takiej sprawy")
    return case


class Handler(BaseHTTPRequestHandler):
    server_version = "PhoneForensics/1.0"

    def log_message(self, message_format, *args):
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(message_format, *args)

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError as error:
            raise ApiError(400, f"niepoprawny JSON: {error}")

    def send_file(self, path):
        if not os.path.isfile(path):
            raise ApiError(404, "nie ma takiego pliku")
        size = os.path.getsize(path)
        content_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if path.endswith(".opus"):
            content_type = "audio/ogg"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(path, "rb") as file_handle:
            shutil.copyfileobj(file_handle, self.wfile)

    def route(self, method):
        parsed = urlparse(self.path)
        path, query = parsed.path, {key: values[0] for key, values in parse_qs(parsed.query).items()}
        for pattern, handler_method, handler in ROUTES:
            if handler_method != method:
                continue
            match = re.fullmatch(pattern, path)
            if match:
                return handler(self, query, *match.groups())
        if method == "GET":
            return self.static(path)
        raise ApiError(404, "nie ma takiego adresu")

    def handle_method(self, method):
        try:
            self.route(method)
        except ApiError as error:
            self.send_json({"error": str(error)}, error.status)
        except (FileNotFoundError, ValueError) as error:
            self.send_json({"error": str(error)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:
            self.send_json({"error": f"{type(error).__name__}: {error}"}, 500)

    def do_GET(self):
        self.handle_method("GET")

    def do_POST(self):
        self.handle_method("POST")

    def do_PUT(self):
        self.handle_method("PUT")

    def do_PATCH(self):
        self.handle_method("PATCH")

    def do_DELETE(self):
        self.handle_method("DELETE")

    def static(self, path):
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        file_path = os.path.join(STATIC_DIR, name)
        if not inside(file_path, [STATIC_DIR]):
            raise ApiError(404, "nie ma takiego pliku")
        self.send_file(file_path)

    def cases_list(self, query):
        self.send_json(case_store.list_cases())

    def cases_create(self, query):
        data = self.read_json()
        self.send_json(case_store.get_case(case_store.create_case(data.get("name", ""), data.get("description", ""))), 201)

    def case_get(self, query, case_id):
        self.send_json(case_or_404(case_id))

    def case_update(self, query, case_id):
        case_or_404(case_id)
        data = self.read_json()
        case_store.update_case(int(case_id), data.get("name"), data.get("description"))
        self.send_json(case_store.get_case(int(case_id)))

    def case_delete(self, query, case_id):
        case_or_404(case_id)
        case_store.delete_case(int(case_id))
        self.send_json({"ok": True})

    def case_links(self, query, case_id):
        self.send_json(tabs.links(case_or_404(case_id)["phones"]))

    def detected(self, query):
        self.send_json(jobs.detected_extractions())

    def phone_add_path(self, query, case_id):
        case_or_404(case_id)
        data = self.read_json()
        if not data.get("path"):
            raise ApiError(400, "podaj ścieżkę")
        phone_id = jobs.pipeline_queue.add_from_path(int(case_id), data["path"], data.get("name"))
        self.send_json(case_store.get_phone(phone_id), 201)

    def upload_start(self, query):
        data = self.read_json()
        name = jobs.safe_name(data.get("name") or "telefon")
        target = jobs.unique_dir(os.path.join(jobs.EXTRACTIONS_DIR, name))
        os.makedirs(target)
        upload_id = uuid.uuid4().hex
        UPLOADS[upload_id] = target
        self.send_json({"id": upload_id, "dir": target})

    def upload_file(self, query, upload_id):
        target = UPLOADS.get(upload_id)
        if not target:
            raise ApiError(404, "nieznane przesyłanie")
        relative = query.get("path", "").replace("\\", "/").lstrip("/")
        destination = os.path.join(target, relative)
        if not relative or not inside(destination, [target]):
            raise ApiError(400, "niepoprawna ścieżka pliku")
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        remaining = int(self.headers.get("Content-Length") or 0)
        with open(destination, "wb") as file_handle:
            while remaining > 0:
                chunk = self.rfile.read(min(4 * 1024 * 1024, remaining))
                if not chunk:
                    break
                file_handle.write(chunk)
                remaining -= len(chunk)
        if remaining:
            raise ApiError(400, "przerwane przesyłanie pliku")
        self.send_json({"ok": True})

    def upload_finish(self, query, upload_id):
        target = UPLOADS.pop(upload_id, None)
        if not target:
            raise ApiError(404, "nieznane przesyłanie")
        data = self.read_json()
        case_or_404(data.get("case_id", 0))
        phone_id = jobs.pipeline_queue.add_uploaded(int(data["case_id"]), target, data.get("name"))
        self.send_json(case_store.get_phone(phone_id), 201)

    def phone_update(self, query, phone_id):
        phone_or_404(phone_id)
        data = self.read_json()
        case_store.update_phone(int(phone_id), **{key: value for key, value in data.items() if key in ("name", "relation", "note")})
        self.send_json(case_store.get_phone(int(phone_id)))

    def phone_delete(self, query, phone_id):
        phone_or_404(phone_id)
        case_store.delete_phone(int(phone_id))
        self.send_json({"ok": True})

    def phone_start(self, query, phone_id):
        phone_or_404(phone_id)
        try:
            jobs.pipeline_queue.start(int(phone_id))
        except ValueError as error:
            raise ApiError(409, str(error))
        self.send_json({"ok": True})

    def phone_restart(self, query, phone_id):
        phone_or_404(phone_id)
        jobs.pipeline_queue.start(int(phone_id))
        self.send_json(case_store.get_phone(int(phone_id)))

    def phone_log(self, query, phone_id):
        phone = phone_or_404(phone_id)
        text = ""
        if phone.get("log_path") and os.path.exists(phone["log_path"]):
            with open(phone["log_path"], encoding="utf-8", errors="replace") as log_file:
                text = log_file.read()[-60000:]
        self.send_json({"status": phone["status"], "stage": phone["stage"], "error": phone["error"], "log": text})

    def phone_overview(self, query, phone_id):
        self.send_json(tabs.overview(ready_db(phone_or_404(phone_id))))

    def phone_conversations(self, query, phone_id):
        self.send_json(tabs.conversations(ready_db(phone_or_404(phone_id))))

    def phone_messages(self, query, phone_id):
        self.send_json(tabs.messages(ready_db(phone_or_404(phone_id)), query.get("source", ""), query.get("contact", "")))

    def phone_calls(self, query, phone_id):
        self.send_json(tabs.calls(ready_db(phone_or_404(phone_id))))

    def phone_persons(self, query, phone_id):
        self.send_json(tabs.persons(ready_db(phone_or_404(phone_id))))

    def phone_locations(self, query, phone_id):
        self.send_json(tabs.locations(ready_db(phone_or_404(phone_id))))

    def phone_recordings(self, query, phone_id):
        self.send_json(tabs.recordings(ready_db(phone_or_404(phone_id))))

    def phone_images(self, query, phone_id):
        self.send_json(tabs.images(ready_db(phone_or_404(phone_id))))

    def phone_traces(self, query, phone_id):
        phone = phone_or_404(phone_id)
        db_path = ready_db(phone)
        self.send_json(tabs.traces(db_path, owners.owners([phone])[0]["name"] or "właściciel telefonu"))

    def phone_clusters(self, query, phone_id):
        self.send_json(clusters.location_clusters(ready_db(phone_or_404(phone_id))))

    def phone_topics(self, query, phone_id):
        phone = phone_or_404(phone_id)
        ready_db(phone)
        if not embeddings.available(OLLAMA):
            raise ApiError(409, "brak modelu embeddingów – uruchom: ollama pull bge-m3")
        self.send_json(topics.start(phone, OLLAMA))

    def phone_topics_refresh(self, query, phone_id):
        phone = phone_or_404(phone_id)
        ready_db(phone)
        self.send_json(topics.start(phone, OLLAMA, force=True))

    def case_network(self, query, case_id):
        self.send_json(clusters.contact_network(case_or_404(case_id)["phones"]))

    def case_range(self, query, case_id):
        self.send_json(tabs.case_range(case_or_404(case_id)["phones"]))

    def case_shared_clusters(self, query, case_id):
        self.send_json(clusters.shared_clusters(case_or_404(case_id)["phones"]))

    def phone_file(self, query, phone_id):
        phone = phone_or_404(phone_id)
        roots = [phone.get("source_path"), phone.get("extraction_root"),
                 os.path.dirname(phone["db_path"]) if phone.get("db_path") else None]
        path = query.get("path", "")
        listed = bool(path) and phone.get("db_path") and records.ready(phone["db_path"]) and tabs.listed_file(phone["db_path"], path)
        if not path or not (inside(path, roots) or listed):
            raise ApiError(403, "plik spoza danych tego telefonu")
        self.send_file(path if os.path.isabs(path) else os.path.join(PROJECT_DIR, path))

    def chat_get(self, query, case_id):
        case_or_404(case_id)
        with PENDING_LOCK:
            pending = dict(PENDING[int(case_id)]) if int(case_id) in PENDING else None
        self.send_json({"history": case_store.chat_history(int(case_id)), "pending": pending})

    def chat_clear(self, query, case_id):
        case_or_404(case_id)
        if int(case_id) in PENDING:
            raise ApiError(409, "Bielik jeszcze odpowiada – poczekaj na koniec odpowiedzi")
        case_store.clear_chat(int(case_id))
        self.send_json({"ok": True})

    def chat_post(self, query, case_id):
        case = case_or_404(case_id)
        data = self.read_json()
        question = (data.get("message") or "").strip()
        if not question:
            raise ApiError(400, "pusta wiadomość")
        manual = (data.get("date_from") or None, data.get("date_to") or None)
        options = {"period": manual if any(manual) else None, "auto_period": data.get("auto_period", True)}
        with PENDING_LOCK:
            if case["id"] in PENDING:
                raise ApiError(409, "Bielik jeszcze odpowiada na poprzednie pytanie")
            PENDING[case["id"]] = {"question": question, "text": "", "status": "", "started": now()}
        try:
            self.stream_answer(case, question, options)
        finally:
            with PENDING_LOCK:
                PENDING.pop(case["id"], None)

    def stream_answer(self, case, question, options):
        history = []
        for stored_message in reversed(case_store.chat_history(case["id"])[-CHAT_HISTORY_TURNS * 2:]):
            if sum(estimate_tokens(kept["content"]) for kept in history) + estimate_tokens(stored_message["content"]) > CHAT_HISTORY_TOKENS:
                break
            history.insert(0, stored_message)
        case_store.add_chat(case["id"], "user", question)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.client_connected = True

        def emit(**event):
            with PENDING_LOCK:
                PENDING[case["id"]].update(event)
            if self.client_connected:
                try:
                    self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    self.client_connected = False

        try:
            with open(CHAT_PROMPT, encoding="utf-8") as prompt_file:
                rules = prompt_file.read().strip()
            text = tools.answer(case, question, history, rules, OLLAMA, BIELIK_MODEL,
                                {**CHAT_OPTIONS, "num_ctx": request_ctx(CHAT_OPTIONS["num_ctx"])}, emit, **options)
            case_store.add_chat(case["id"], "assistant", text)
        except Exception as error:
            traceback.print_exc()
            text = f"[błąd: {type(error).__name__}: {error}]"
        emit(text=text)
        self.close_connection = True


ID_PATTERN = r"(\d+)"
ROUTES = [
    (r"/api/cases", "GET", Handler.cases_list),
    (r"/api/cases", "POST", Handler.cases_create),
    (rf"/api/cases/{ID_PATTERN}", "GET", Handler.case_get),
    (rf"/api/cases/{ID_PATTERN}", "PATCH", Handler.case_update),
    (rf"/api/cases/{ID_PATTERN}", "DELETE", Handler.case_delete),
    (rf"/api/cases/{ID_PATTERN}/links", "GET", Handler.case_links),
    (rf"/api/cases/{ID_PATTERN}/phones", "POST", Handler.phone_add_path),
    (rf"/api/cases/{ID_PATTERN}/chat", "GET", Handler.chat_get),
    (rf"/api/cases/{ID_PATTERN}/chat", "POST", Handler.chat_post),
    (rf"/api/cases/{ID_PATTERN}/chat", "DELETE", Handler.chat_clear),
    (r"/api/detected", "GET", Handler.detected),
    (rf"/api/phones/{ID_PATTERN}/start", "POST", Handler.phone_start),
    (r"/api/uploads", "POST", Handler.upload_start),
    (r"/api/uploads/([0-9a-f]{32})", "PUT", Handler.upload_file),
    (r"/api/uploads/([0-9a-f]{32})/finish", "POST", Handler.upload_finish),
    (rf"/api/phones/{ID_PATTERN}", "PATCH", Handler.phone_update),
    (rf"/api/phones/{ID_PATTERN}", "DELETE", Handler.phone_delete),
    (rf"/api/phones/{ID_PATTERN}/restart", "POST", Handler.phone_restart),
    (rf"/api/phones/{ID_PATTERN}/log", "GET", Handler.phone_log),
    (rf"/api/phones/{ID_PATTERN}/overview", "GET", Handler.phone_overview),
    (rf"/api/phones/{ID_PATTERN}/conversations", "GET", Handler.phone_conversations),
    (rf"/api/phones/{ID_PATTERN}/messages", "GET", Handler.phone_messages),
    (rf"/api/phones/{ID_PATTERN}/calls", "GET", Handler.phone_calls),
    (rf"/api/phones/{ID_PATTERN}/persons", "GET", Handler.phone_persons),
    (rf"/api/phones/{ID_PATTERN}/locations", "GET", Handler.phone_locations),
    (rf"/api/phones/{ID_PATTERN}/recordings", "GET", Handler.phone_recordings),
    (rf"/api/phones/{ID_PATTERN}/images", "GET", Handler.phone_images),
    (rf"/api/phones/{ID_PATTERN}/file", "GET", Handler.phone_file),
    (rf"/api/phones/{ID_PATTERN}/clusters", "GET", Handler.phone_clusters),
    (rf"/api/phones/{ID_PATTERN}/traces", "GET", Handler.phone_traces),
    (rf"/api/phones/{ID_PATTERN}/topics", "GET", Handler.phone_topics),
    (rf"/api/phones/{ID_PATTERN}/topics/refresh", "POST", Handler.phone_topics_refresh),
    (rf"/api/cases/{ID_PATTERN}/network", "GET", Handler.case_network),
    (rf"/api/cases/{ID_PATTERN}/shared-clusters", "GET", Handler.case_shared_clusters),
    (rf"/api/cases/{ID_PATTERN}/range", "GET", Handler.case_range),
]


def main():
    parser = argparse.ArgumentParser(description="Uruchamia lokalne GUI do przeglądania spraw i telefonów")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="nie otwieraj przeglądarki")
    args = parser.parse_args()
    jobs.pipeline_queue.start_worker()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    url = f"http://127.0.0.1:{args.port}"
    print(f"GUI działa: {url}  (Ctrl+C kończy)")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nZamykanie GUI")


if __name__ == "__main__":
    main()
