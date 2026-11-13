import ollama
from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

NLLB_MODEL = "facebook/nllb-200-distilled-600M"
BIELIK_MODEL = "SpeakLeash/bielik-11b-v3.0-instruct:Q4_K_M"
JEZYK_ZRODLOWY = "eng_Latn"
JEZYK_DOCELOWY = "pol_Latn"


class TlumaczNLLB:


    def __init__(self, nazwa_modelu: str = NLLB_MODEL):
        print(f"Loading a model of CPU: {nazwa_modelu}")
        self.tokenizer = AutoTokenizer.from_pretrained(nazwa_modelu)
        self.model = AutoModelForSeq2SeqLM.from_pretrained(nazwa_modelu)


    def tlumacz(self, tekst: str, src: str = JEZYK_ZRODLOWY, tgt: str = JEZYK_DOCELOWY) -> str:
        self.tokenizer.src_lang = src
        wejscie = self.tokenizer(tekst, return_tensors="pt")
        wyjscie = self.model.generate(
            **wejscie,
            forced_bos_token_id=self.tokenizer.convert_tokens_to_ids(tgt),
            max_length=512,
        )
        return self.tokenizer.batch_decode(wyjscie, skip_special_tokens=True)[0]


def tlumacz_bielik(tekst: str, model: str = BIELIK_MODEL) -> str:
    prompt = (
        "Przetłumacz poniższy tekst z języka angielskiego na polski. "
        "Zachowaj rejestr i ton oryginału (jeśli jest potoczny, tłumaczenie też ma być potoczne). "
        "Podaj wyłącznie tłumaczenie, bez komentarzy i wyjaśnień.\n\n"
        f"Tekst: {tekst}"
    )
    odpowiedz = ollama.chat(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        options={"temperature": 0.1, "num_ctx": 8192},
    )
    return odpowiedz["message"]["content"].strip()


WIADOMOSCI = [
    "I'm on my way, see u in 10",
    "He said he'd drop the package at the usual spot",
    "lol no way, she really said that",
    "Call me when you land, don't text",
]


def main():
    nllb = TlumaczNLLB()

    try:
        ollama.show(BIELIK_MODEL)
        bielik_dostepny = True
    except Exception as e:
        print(f"\nBielik niedostępny ({e}). Pokażę tylko wynik NLLB.")
        print("Aby włączyć porównanie: uruchom Ollamę i pobierz model:")
        print(f"    ollama pull {BIELIK_MODEL}\n")
        bielik_dostepny = False

    print("\n" + "=" * 70)
    for i, tekst in enumerate(WIADOMOSCI, start=1):
        print(f"\n[A-{i:03d}] Oryginał (EN): {tekst}")
        print(f" NLLB (PL): {nllb.tlumacz(tekst)}")
        if bielik_dostepny:
            print(f" Bielik (PL): {tlumacz_bielik(tekst)}")
    print("\n" + "=" * 70)


if __name__ == "__main__":
    main()
