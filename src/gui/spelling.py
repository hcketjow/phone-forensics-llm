import difflib
import re

from gui import analysis

STEMS = ("kontakt", "wiadomos", "polacz", "groz", "zdjec", "schow", "usun", "reakc", "napisa", "wysl", "dzwoni", "rozmaw", "szuka", "wyszuk", "telefon", "uczestni")
WORDS = ("kontaktach", "kontakty", "kontaktow", "wiadomosci", "polaczenia", "polaczen", "grozil", "grozila", "grozby", "zdjecia", "zdjeciach", "schowku", "usunal", "usunela",
         "reakcje", "napisal", "napisala", "wyslal", "wyslala", "dzwonil", "dzwonila", "rozmawial", "rozmawiala", "wyszukiwal", "wyszukiwala", "telefonow", "telefony", "telefonie", "uczestnicy", "uczestnikow")
TOKEN = re.compile(r"[\"„”“][^\"„”“]*[\"„”“]|[^\W\d_]+")
MIN_LENGTH, CUTOFF = 6, 0.88


def corrected(question):
    changes = []

    def fix(match):
        word = match.group(0)
        plain = analysis.strip_pl(word)
        if not word[0].isalpha() or len(word) < MIN_LENGTH or word[0].isupper() and match.start() > 0 or plain.startswith(STEMS):
            return word
        close = difflib.get_close_matches(plain, WORDS, 1, CUTOFF)
        if close:
            changes.append(f"„{word}” jako „{close[0]}”")
            return close[0]
        return word

    return TOKEN.sub(fix, question), changes
