"""GUI do analizy telefonów: sprawy, przeciąganie ekstrakcji, przegląd rozmów i rozmowa z Bielikiem.

Uruchomienie:  python src/gui/server.py        ->  http://127.0.0.1:8765
Serwer słucha tylko na 127.0.0.1 (dane nie wychodzą poza komputer) i korzysta wyłącznie z biblioteki
standardowej Pythona oraz lokalnej Ollamy.
"""
import argparse
import json
import mimetypes
import os
import re
import shutil
import sys
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402

from adapters import BIELIK_MODEL, PROJECT_DIR  # noqa: E402
from gui import analysis, jobs, screening, store  # noqa: E402
from ollama_env import estimate_tokens, request_ctx  # noqa: E402

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CHAT_PROMPT = os.path.join(PROJECT_DIR, "prompts", "case_chat.md")
OLLAMA = "http://127.0.0.1:11434"
# Rozmowa potrzebuje dłuższego kontekstu niż agenci (fakty o sprawie + historia), więc 8192 tokeny
# i automatyczny podział GPU/CPU – przy tym kontekście model nie mieści się cały w 8 GB VRAM.
CHAT_OPTIONS = {"temperature": 0.2, "num_ctx": 8192, "num_predict": 1200, "repeat_penalty": 1.1}
CHAT_HISTORY_TURNS = 6
CHAT_HISTORY_TOKENS = 1500     # najnowsze wiadomości rozmowy, które zmieszczą się w tym budżecie
UPLOADS = {}
# Odpowiedzi Bielika w toku, per sprawa: {"question", "text", "started"}. Dzięki temu po przejściu do
# innej zakładki albo odświeżeniu strony GUI pokazuje, że model wciąż odpowiada, i dotychczasowy tekst.
PENDING = {}
PENDING_LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def inside(path, roots):
    real = os.path.realpath(path)
    return any(real == os.path.realpath(r) or real.startswith(os.path.realpath(r) + os.sep) for r in roots if r)


def phone_or_404(phone_id):
    phone = store.get_phone(int(phone_id))
    if not phone:
        raise ApiError(404, "nie ma takiego telefonu")
    return phone


def ready_db(phone):
    if not phone.get("db_path") or not os.path.exists(phone["db_path"]):
        raise ApiError(409, f"dane telefonu nie są jeszcze gotowe (status: {phone['status']})")
    return phone["db_path"]


def case_or_404(case_id):
    case = store.get_case(int(case_id))
    if not case:
        raise ApiError(404, "nie ma takiej sprawy")
    return case


class Handler(BaseHTTPRequestHandler):
    server_version = "PhoneForensics/1.0"

    def log_message(self, fmt, *args):  # cichszy log: tylko błędy
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)

    # ---------- pomocnicze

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
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if path.endswith(".opus"):
            ctype = "audio/ogg"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def route(self, method):
        parsed = urlparse(self.path)
        path, query = parsed.path, {k: v[0] for k, v in parse_qs(parsed.query).items()}
        for pattern, handler_method, func in ROUTES:
            if handler_method != method:
                continue
            match = re.fullmatch(pattern, path)
            if match:
                return func(self, query, *match.groups())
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
        except Exception as error:  # noqa: BLE001 – błąd zwracamy do przeglądarki zamiast zrywać połączenie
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

    # ---------- statyczne

    def static(self, path):
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        file_path = os.path.join(STATIC_DIR, name)
        if not inside(file_path, [STATIC_DIR]):
            raise ApiError(404, "nie ma takiego pliku")
        self.send_file(file_path)

    # ---------- sprawy

    def cases_list(self, q):
        self.send_json(store.list_cases())

    def cases_create(self, q):
        data = self.read_json()
        self.send_json(store.get_case(store.create_case(data.get("name", ""), data.get("description", ""))), 201)

    def case_get(self, q, case_id):
        self.send_json(case_or_404(case_id))

    def case_update(self, q, case_id):
        case_or_404(case_id)
        data = self.read_json()
        store.update_case(int(case_id), data.get("name"), data.get("description"))
        self.send_json(store.get_case(int(case_id)))

    def case_delete(self, q, case_id):
        case_or_404(case_id)
        store.delete_case(int(case_id))
        self.send_json({"ok": True})

    def case_links(self, q, case_id):
        self.send_json(analysis.links(case_or_404(case_id)["phones"]))

    # ---------- dodawanie telefonów

    def detected(self, q):
        self.send_json(jobs.detected_extractions())

    def phone_add_path(self, q, case_id):
        case_or_404(case_id)
        data = self.read_json()
        if not data.get("path"):
            raise ApiError(400, "podaj ścieżkę")
        phone_id = jobs.add_from_path(int(case_id), data["path"], data.get("name"))
        self.send_json(store.get_phone(phone_id), 201)

    def upload_start(self, q):
        data = self.read_json()
        name = jobs.safe_name(data.get("name") or "telefon")
        target = jobs.unique_dir(os.path.join(jobs.EXTRACTIONS_DIR, name))
        os.makedirs(target)
        upload_id = uuid.uuid4().hex
        UPLOADS[upload_id] = target
        self.send_json({"id": upload_id, "dir": target})

    def upload_file(self, q, upload_id):
        target = UPLOADS.get(upload_id)
        if not target:
            raise ApiError(404, "nieznane przesyłanie")
        relative = q.get("path", "").replace("\\", "/").lstrip("/")
        destination = os.path.join(target, relative)
        if not relative or not inside(destination, [target]):
            raise ApiError(400, "niepoprawna ścieżka pliku")
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        remaining = int(self.headers.get("Content-Length") or 0)
        with open(destination, "wb") as f:
            while remaining > 0:
                chunk = self.rfile.read(min(4 * 1024 * 1024, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        if remaining:
            raise ApiError(400, "przerwane przesyłanie pliku")
        self.send_json({"ok": True})

    def upload_finish(self, q, upload_id):
        target = UPLOADS.pop(upload_id, None)
        if not target:
            raise ApiError(404, "nieznane przesyłanie")
        data = self.read_json()
        case_or_404(data.get("case_id", 0))
        phone_id = jobs.enqueue_uploaded(int(data["case_id"]), target, data.get("name"))
        self.send_json(store.get_phone(phone_id), 201)

    # ---------- telefon

    def phone_update(self, q, phone_id):
        phone_or_404(phone_id)
        data = self.read_json()
        store.update_phone(int(phone_id), **{k: v for k, v in data.items() if k in ("name", "relation", "note")})
        self.send_json(store.get_phone(int(phone_id)))

    def phone_delete(self, q, phone_id):
        phone_or_404(phone_id)
        store.delete_phone(int(phone_id))
        self.send_json({"ok": True})

    def phone_restart(self, q, phone_id):
        phone_or_404(phone_id)
        jobs.restart(int(phone_id))
        self.send_json(store.get_phone(int(phone_id)))

    def phone_log(self, q, phone_id):
        phone = phone_or_404(phone_id)
        text = ""
        if phone.get("log_path") and os.path.exists(phone["log_path"]):
            with open(phone["log_path"], encoding="utf-8", errors="replace") as f:
                text = f.read()[-60000:]
        self.send_json({"status": phone["status"], "stage": phone["stage"], "error": phone["error"], "log": text})

    def phone_overview(self, q, phone_id):
        self.send_json(analysis.overview(ready_db(phone_or_404(phone_id))))

    def phone_conversations(self, q, phone_id):
        self.send_json(analysis.conversations(ready_db(phone_or_404(phone_id))))

    def phone_messages(self, q, phone_id):
        self.send_json(analysis.messages(ready_db(phone_or_404(phone_id)), q.get("source", ""), q.get("contact", "")))

    def phone_calls(self, q, phone_id):
        self.send_json(analysis.calls(ready_db(phone_or_404(phone_id))))

    def phone_persons(self, q, phone_id):
        self.send_json(analysis.persons(ready_db(phone_or_404(phone_id))))

    def phone_locations(self, q, phone_id):
        self.send_json(analysis.locations(ready_db(phone_or_404(phone_id))))

    def phone_recordings(self, q, phone_id):
        self.send_json(analysis.recordings(ready_db(phone_or_404(phone_id))))

    def phone_file(self, q, phone_id):
        """Załącznik z ekstrakcji lub wyników – tylko spod katalogów tego telefonu."""
        phone = phone_or_404(phone_id)
        roots = [phone.get("source_path"), phone.get("extraction_root"),
                 os.path.dirname(phone["db_path"]) if phone.get("db_path") else None]
        path = q.get("path", "")
        if not path or not inside(path, roots):
            raise ApiError(403, "plik spoza danych tego telefonu")
        self.send_file(path)

    # ---------- rozmowa z Bielikiem

    def chat_get(self, q, case_id):
        case_or_404(case_id)
        with PENDING_LOCK:
            pending = dict(PENDING[int(case_id)]) if int(case_id) in PENDING else None
        self.send_json({"history": store.chat_history(int(case_id)), "pending": pending})

    def chat_clear(self, q, case_id):
        case_or_404(case_id)
        if int(case_id) in PENDING:
            raise ApiError(409, "Bielik jeszcze odpowiada – poczekaj na koniec odpowiedzi")
        store.clear_chat(int(case_id))
        self.send_json({"ok": True})

    def chat_post(self, q, case_id):
        case = case_or_404(case_id)
        question = (self.read_json().get("message") or "").strip()
        if not question:
            raise ApiError(400, "pusta wiadomość")
        with PENDING_LOCK:
            if case["id"] in PENDING:
                raise ApiError(409, "Bielik jeszcze odpowiada na poprzednie pytanie")
            PENDING[case["id"]] = {"question": question, "text": "", "status": "", "started": store.now()}
        try:
            self.stream_answer(case, question)
        finally:
            with PENDING_LOCK:
                PENDING.pop(case["id"], None)

    def stream_answer(self, case, question):
        """Odpowiedź jako strumień linii JSON: {"status": "..."} – postęp przygotowania (nie trafia do historii),
        {"text": "..."} – kolejne kawałki odpowiedzi. Gdy przeglądarka się rozłączy, odpowiedź powstaje do końca."""
        history = []
        for m in reversed(store.chat_history(case["id"])[-CHAT_HISTORY_TURNS * 2:]):
            if sum(estimate_tokens(h["content"]) for h in history) + estimate_tokens(m["content"]) > CHAT_HISTORY_TOKENS:
                break
            history.insert(0, m)
        store.add_chat(case["id"], "user", question)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.client_connected = True
        answer = []

        def emit(**event):
            with PENDING_LOCK:
                if "status" in event:
                    PENDING[case["id"]]["status"] = event["status"]
                if "text" in event:
                    PENDING[case["id"]]["text"] = "".join(answer)
            if self.client_connected:
                try:
                    self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    self.client_connected = False

        try:
            with open(CHAT_PROMPT, encoding="utf-8") as f:
                rules = f.read().strip()
            llm = screening.client(BIELIK_MODEL, OLLAMA, CHAT_OPTIONS["num_ctx"])
            search_question = question
            if history:
                emit(status="Doprecyzowuję pytanie na podstawie rozmowy…")
                search_question = screening.standalone_question(llm, history, question)
            items = analysis.text_items(case["phones"])
            emit(status=f"Przeszukuję {len(items)} wiadomości i nagrań…")
            result = screening.screen(
                llm, search_question, items,
                progress=lambda done, total: emit(status=f"Przeszukuję {len(items)} wiadomości i nagrań… "
                                                         f"partia {done}/{total}"))
            screened = result["relevant"] if result else None
            emit(status=f"Znaleziono {len(screened)} istotnych tekstów – Bielik pisze odpowiedź…"
                 if screened is not None else "Bielik pisze odpowiedź…")
            # Okno: zasady + fakty + historia + pytanie + miejsce na odpowiedź muszą się zmieścić w num_ctx,
            # inaczej Ollama po cichu obetnie początek promptu (zasady i fakty).
            budget = (CHAT_OPTIONS["num_ctx"] - CHAT_OPTIONS["num_predict"] - 200 - estimate_tokens(rules)
                      - sum(estimate_tokens(m["content"]) for m in history) - 2 * estimate_tokens(question))
            context = analysis.chat_context(case, case["phones"], search_question, screened=screened,
                                            screened_total=len(items), budget_tokens=max(1500, budget))
            if result and result["failed_batches"]:
                context += (f"\nUWAGA: {result['failed_batches']} z {result['batches']} partii tekstów nie udało się "
                            "przejrzeć – wynik przeszukania może być niepełny.")
            if search_question != question:
                context += f"\nPytanie śledczego w pełnej formie: {search_question}"
            messages = [{"role": "system", "content": f"{rules}\n\nFAKTY O SPRAWIE:\n{context}"}]
            messages += [{"role": m["role"], "content": m["content"]} for m in history]
            messages.append({"role": "user", "content": question})
            options = {**CHAT_OPTIONS, "num_ctx": request_ctx(CHAT_OPTIONS["num_ctx"])}
            with requests.post(f"{OLLAMA}/api/chat", json={"model": BIELIK_MODEL, "messages": messages,
                                                           "stream": True, "options": options},
                               stream=True, timeout=600) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if not line:
                        continue
                    piece = json.loads(line).get("message", {}).get("content", "")
                    if piece:
                        answer.append(piece)
                        emit(text=piece)
        except (requests.RequestException, ValueError, OSError) as error:
            message = f"\n[błąd: {error}]"
            answer.append(message)
            emit(text=message)
        finally:
            if answer:
                store.add_chat(case["id"], "assistant", "".join(answer))
        self.close_connection = True

    def chat_context_preview(self, q, case_id):
        """Podgląd faktów, które Bielik dostaje do pytania (przejrzystość dla śledczego)."""
        case = case_or_404(case_id)
        self.send_json({"context": analysis.chat_context(case, case["phones"], q.get("q", ""))})


ID = r"(\d+)"
ROUTES = [
    (r"/api/cases", "GET", Handler.cases_list),
    (r"/api/cases", "POST", Handler.cases_create),
    (rf"/api/cases/{ID}", "GET", Handler.case_get),
    (rf"/api/cases/{ID}", "PATCH", Handler.case_update),
    (rf"/api/cases/{ID}", "DELETE", Handler.case_delete),
    (rf"/api/cases/{ID}/links", "GET", Handler.case_links),
    (rf"/api/cases/{ID}/phones", "POST", Handler.phone_add_path),
    (rf"/api/cases/{ID}/chat", "GET", Handler.chat_get),
    (rf"/api/cases/{ID}/chat", "POST", Handler.chat_post),
    (rf"/api/cases/{ID}/chat", "DELETE", Handler.chat_clear),
    (rf"/api/cases/{ID}/context", "GET", Handler.chat_context_preview),
    (r"/api/detected", "GET", Handler.detected),
    (r"/api/uploads", "POST", Handler.upload_start),
    (r"/api/uploads/([0-9a-f]{32})", "PUT", Handler.upload_file),
    (r"/api/uploads/([0-9a-f]{32})/finish", "POST", Handler.upload_finish),
    (rf"/api/phones/{ID}", "PATCH", Handler.phone_update),
    (rf"/api/phones/{ID}", "DELETE", Handler.phone_delete),
    (rf"/api/phones/{ID}/restart", "POST", Handler.phone_restart),
    (rf"/api/phones/{ID}/log", "GET", Handler.phone_log),
    (rf"/api/phones/{ID}/overview", "GET", Handler.phone_overview),
    (rf"/api/phones/{ID}/conversations", "GET", Handler.phone_conversations),
    (rf"/api/phones/{ID}/messages", "GET", Handler.phone_messages),
    (rf"/api/phones/{ID}/calls", "GET", Handler.phone_calls),
    (rf"/api/phones/{ID}/persons", "GET", Handler.phone_persons),
    (rf"/api/phones/{ID}/locations", "GET", Handler.phone_locations),
    (rf"/api/phones/{ID}/recordings", "GET", Handler.phone_recordings),
    (rf"/api/phones/{ID}/file", "GET", Handler.phone_file),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="nie otwieraj przeglądarki")
    args = parser.parse_args()
    jobs.start_worker()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    url = f"http://127.0.0.1:{args.port}"
    print(f"GUI działa: {url}  (Ctrl+C kończy)")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 – w WSL przeglądarka może nie być dostępna
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nZamykanie GUI")


if __name__ == "__main__":
    main()
