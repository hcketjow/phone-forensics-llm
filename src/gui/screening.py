from agents import OllamaJSON, parallel_ask, token_batches
from gui.analysis import clip

SCREEN_BATCH = 20
SCREEN_TOKENS = 2600
MAX_SCREEN = 3000
SCREEN_WORKERS = 1
ITEM_CHARS = 300
SYSTEM = ("Jesteś asystentem analityka kryminalistycznego. Przeglądasz teksty z telefonów (wiadomości, "
          "transkrypcje nagrań) i oceniasz, czy są istotne dla pytania śledczego. Odpowiadasz wyłącznie JSON.")


def client(model, endpoint, num_ctx):
    return OllamaJSON(model, endpoint, num_ctx=num_ctx, num_gpu=None)


def standalone_question(llm, history, message):
    turns = [message for message in history if message["role"] in ("user", "assistant")][-4:]
    if not turns:
        return message
    dialog = "\n".join(f"{'Śledczy' if message['role'] == 'user' else 'Asystent'}: {clip(message['content'], 400)}" for message in turns)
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
    if not items or len(items) > MAX_SCREEN:
        return None
    batches = token_batches(items, format_for_screening, SCREEN_BATCH, SCREEN_TOKENS)
    verdict = {"type": "boolean"}
    calls = []
    for batch in batches:
        listing = "\n".join(f"t{index}. {format_for_screening(item)}" for index, item in enumerate(batch, 1))
        prompt = (f"Pytanie śledczego: {question}\n\n"
                  "Dla każdego tekstu ustaw true, jeśli jest istotny dla odpowiedzi na to pytanie – także wtedy, "
                  "gdy nie zawiera słów z pytania (np. przy pytaniu o groźby: teksty wulgarne, zastraszające, "
                  "agresywne, żądania pod presją; przy pytaniu o spotkania: umawianie się, miejsca, godziny). "
                  "W przeciwnym razie false.\n\n" + listing)
        schema = {"type": "object", "required": [f"t{index}" for index in range(1, len(batch) + 1)],
                  "properties": {f"t{index}": verdict for index in range(1, len(batch) + 1)}}
        calls.append((SYSTEM, prompt, schema))
    relevant, failed = [], 0
    for number, (batch, answer) in enumerate(zip(batches, parallel_ask(llm, calls, SCREEN_WORKERS)), 1):
        if isinstance(answer, RuntimeError):
            failed += 1
        else:
            relevant += [item for index, item in enumerate(batch, 1) if answer.get(f"t{index}") is True]
        if progress:
            progress(number, len(batches))
    relevant.sort(key=lambda item: item.get("time_utc") or "")
    return {"relevant": relevant, "failed_batches": failed, "batches": len(batches)}
