"""Przygotowanie pytania do Bielika: przeformułowanie pytań uzupełniających ("jesteś pewien?") i
przeszukanie WSZYSTKICH wiadomości oraz transkrypcji nagrań w sprawie.

Wyszukiwanie po słowach nie znajdzie groźby w tekście "Odpierdol się od niego" na pytanie "były jakieś
groźby?", bo słowo "groźba" w nim nie pada. Dlatego model przegląda wszystkie teksty w partiach i dla
każdego z osobna mówi, czy jest istotny dla pytania (osobny werdykt na tekst: przy zwykłej liście
"istotnych" mniejszy model potrafił zwrócić pustą odpowiedź, nie oceniając niczego)."""
from agents import OllamaJSON, parallel_ask, token_batches
from gui.analysis import clip

SCREEN_BATCH = 20
SCREEN_TOKENS = 2600       # tokenów tekstów w partii – z instrukcją i odpowiedzią mieści się w oknie 8192
MAX_SCREEN = 3000          # powyżej tego przeszukanie trwałoby zbyt długo – zostaje wyszukiwanie po słowach
SCREEN_WORKERS = 1        # równoległość w Ollamie dzieli okno kontekstu – nie opłaca się
ITEM_CHARS = 300
SYSTEM = ("Jesteś asystentem analityka kryminalistycznego. Przeglądasz teksty z telefonów (wiadomości, "
          "transkrypcje nagrań) i oceniasz, czy są istotne dla pytania śledczego. Odpowiadasz wyłącznie JSON.")


def client(model, endpoint, num_ctx):
    # Te same ustawienia kontekstu co odpowiedź na czacie, żeby Ollama nie przeładowywała modelu
    # między przeszukaniem a odpowiedzią.
    return OllamaJSON(model, endpoint, num_ctx=num_ctx, num_gpu=None)


def standalone_question(llm, history, message):
    """Pytanie uzupełniające -> pytanie zrozumiałe bez rozmowy ("jesteś pewien?" -> "czy na pewno w
    wiadomościach nie ma gróźb?"). Bez historii zwraca pytanie bez zmian."""
    turns = [m for m in history if m["role"] in ("user", "assistant")][-4:]
    if not turns:
        return message
    dialog = "\n".join(f"{'Śledczy' if m['role'] == 'user' else 'Asystent'}: {clip(m['content'], 400)}" for m in turns)
    prompt = ("Oto końcówka rozmowy śledczego z asystentem o sprawie:\n" f"{dialog}\n\n"
              f"Nowa wiadomość śledczego: {message}\n\n"
              "Przeformułuj nową wiadomość w jedno samodzielne pytanie, zrozumiałe bez znajomości rozmowy "
              "(uzupełnij, czego dotyczy, np. 'jesteś pewien?' -> 'Czy na pewno w wiadomościach nie ma gróźb?'). "
              "Jeśli wiadomość jest już samodzielna, przepisz ją bez zmian. Nie odpowiadaj na pytanie.")
    try:
        answer = llm.ask(SYSTEM, prompt, {"type": "object", "required": ["question"],
                                          "properties": {"question": {"type": "string", "maxLength": 400}}})
        rewritten = (answer.get("question") or "").strip()
        return rewritten or message
    except RuntimeError:
        return message


def format_for_screening(item):
    text = item.get("text") or ""
    if item.get("translated_text") and item["translated_text"] != text:
        text = f"{text} [tłumaczenie: {item['translated_text']}]"
    return f"({item['phone']} | {item.get('time_utc') or 'bez czasu'} | {item['kind']}) {clip(text, ITEM_CHARS)}"


def screen(llm, question, items, progress=None):
    """Zwraca teksty wskazane jako istotne dla pytania. progress(zrobione, wszystkie) – do paska w GUI."""
    if not items or len(items) > MAX_SCREEN:
        return None
    batches = token_batches(items, format_for_screening, SCREEN_BATCH, SCREEN_TOKENS)
    verdict = {"type": "boolean"}
    calls = []
    for batch in batches:
        listing = "\n".join(f"t{i}. {format_for_screening(it)}" for i, it in enumerate(batch, 1))
        prompt = (f"Pytanie śledczego: {question}\n\n"
                  "Dla każdego tekstu ustaw true, jeśli jest istotny dla odpowiedzi na to pytanie – także wtedy, "
                  "gdy nie zawiera słów z pytania (np. przy pytaniu o groźby: teksty wulgarne, zastraszające, "
                  "agresywne, żądania pod presją; przy pytaniu o spotkania: umawianie się, miejsca, godziny). "
                  "W przeciwnym razie false.\n\n" + listing)
        schema = {"type": "object", "required": [f"t{i}" for i in range(1, len(batch) + 1)],
                  "properties": {f"t{i}": verdict for i in range(1, len(batch) + 1)}}
        calls.append((SYSTEM, prompt, schema))
    relevant, failed = [], 0
    for number, (batch, answer) in enumerate(zip(batches, parallel_ask(llm, calls, SCREEN_WORKERS)), 1):
        if isinstance(answer, RuntimeError):
            failed += 1
        else:
            relevant += [it for i, it in enumerate(batch, 1) if answer.get(f"t{i}") is True]
        if progress:
            progress(number, len(batches))
    relevant.sort(key=lambda it: it.get("time_utc") or "")
    return {"relevant": relevant, "failed_batches": failed, "batches": len(batches)}
