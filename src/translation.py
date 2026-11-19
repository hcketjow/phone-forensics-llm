import ollama
from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

from adapters import BIELIK_MODEL, JEZYK_DOCELOWY, JEZYK_ZRODLOWY, NLLB_MODEL, WIADOMOSCI


class TlumaczNLLB:


    def __init__(self, model_name: str = NLLB_MODEL):
        print(f"Loading a model of CPU: {model_name}")
        self.tokenizer = AutoTokenizer.from_pretrained(model_name)
        self.model = AutoModelForSeq2SeqLM.from_pretrained(model_name)


    def tlumacz(self, text: str, source_language: str = JEZYK_ZRODLOWY,
                target_language: str = JEZYK_DOCELOWY) -> str:
        self.tokenizer.src_lang = source_language
        tokenized_text = self.tokenizer(text, return_tensors="pt")
        generated_tokens = self.model.generate(
            **tokenized_text,
            forced_bos_token_id=self.tokenizer.convert_tokens_to_ids(target_language),
            max_length=512,
        )
        return self.tokenizer.batch_decode(generated_tokens, skip_special_tokens=True)[0]


def tlumacz_bielik(text: str, model_name: str = BIELIK_MODEL) -> str:
    prompt = (
        "Przetłumacz poniższy tekst z języka angielskiego na polski. "
        "Zachowaj rejestr i ton oryginału (jeśli jest potoczny, tłumaczenie też ma być potoczne). "
        "Podaj wyłącznie tłumaczenie, bez komentarzy i wyjaśnień.\n\n"
        f"Tekst: {text}"
    )
    response = ollama.chat(
        model=model_name,
        messages=[{"role": "user", "content": prompt}],
        options={"temperature": 0.1, "num_ctx": 8192},
    )
    return response["message"]["content"].strip()


def main():
    nllb_translator = TlumaczNLLB()

    try:
        ollama.show(BIELIK_MODEL)
        bielik_available = True
    except Exception as error:
        print(f"\nBielik niedostępny ({error}). Pokażę tylko wynik NLLB.")
        print("Aby włączyć porównanie: uruchom Ollamę i pobierz model:")
        print(f"    ollama pull {BIELIK_MODEL}\n")
        bielik_available = False

    print("\n" + "=" * 70)
    for message_index, message_text in enumerate(WIADOMOSCI, start=1):
        print(f"\n[A-{message_index:03d}] Oryginał (EN): {message_text}")
        print(f" NLLB (PL): {nllb_translator.tlumacz(message_text)}")
        if bielik_available:
            print(f" Bielik (PL): {tlumacz_bielik(message_text)}")
    print("\n" + "=" * 70)


if __name__ == "__main__":
    main()
