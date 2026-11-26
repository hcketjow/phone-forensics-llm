import re
from datetime import date, timedelta

_FORMS = {
    1: "styczeń stycznia sty january jan", 2: "luty lutego lut february feb", 3: "marzec marca mar march",
    4: "kwiecień kwietnia kwi kwiet april apr", 5: "maj maja may", 6: "czerwiec czerwca cze czerw june jun",
    7: "lipiec lipca lip july jul", 8: "sierpień sierpnia sie sierp august aug",
    9: "wrzesień września wrz wrzes september sep sept", 10: "październik października paź paz paźdz october oct",
    11: "listopad listopada lis listop november nov", 12: "grudzień grudnia gru grudz december dec",
}
MONTHS = {form: number for number, forms in _FORMS.items() for form in forms.split()}
MONTH_WORD = r"([a-ząćęłńóśźż]{3,12})\.?"
DAY_PATTERN = r"(\d{1,2})"
RANGE_SEPARATOR = r"\s*(?:-|–|—|do)\s*"


def month_number(word):
    word = word.casefold().rstrip(".")
    return MONTHS.get(word) or MONTHS.get(word.translate(str.maketrans("ąćęłńóśźż", "acelnoszz")))


def safe_date(year, month, day):
    try:
        return date(year, month, day)
    except (ValueError, TypeError):
        return None


def detect(question, default_year, margin_days=1):
    text = question.casefold()
    found = []

    def take(pattern, handler):
        nonlocal text

        def replace(match):
            dates = [candidate for candidate in handler(match) if candidate]
            found.extend(dates)
            return " " if dates else match.group(0)
        text = re.sub(pattern, replace, text)

    take(r"(\d{4})-(\d{1,2})-(\d{1,2})", lambda match: [safe_date(int(match[1]), int(match[2]), int(match[3]))])
    take(rf"(?:od\s+)?{DAY_PATTERN}{RANGE_SEPARATOR}{DAY_PATTERN}\s+{MONTH_WORD}", lambda match: (
        [safe_date(default_year, month_number(match[3]), int(match[1])), safe_date(default_year, month_number(match[3]), int(match[2]))]
        if month_number(match[3]) else []))
    take(r"(\d{1,2})(?:\.(\d{1,2}))?\s*(?:-|–|—|do)\s*(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?", lambda match: [
        safe_date(int(match[5]) if match[5] else default_year, int(match[2] or match[4]), int(match[1])),
        safe_date(int(match[5]) if match[5] else default_year, int(match[4]), int(match[3]))])
    take(r"(?<![\d.:])(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?(?![\d:])",
         lambda match: [safe_date(int(match[3]) if match[3] else default_year, int(match[2]), int(match[1]))])
    take(rf"(?<!\d){DAY_PATTERN}\s+{MONTH_WORD}", lambda match: (
        [safe_date(default_year, month_number(match[2]), int(match[1]))] if month_number(match[2]) else []))
    found = [found_date for found_date in found if found_date]
    if not found:
        return None
    start, end = min(found) - timedelta(days=margin_days), max(found) + timedelta(days=margin_days)
    return start.isoformat(), end.isoformat()


def in_period(time_utc, period):
    if not period:
        return True
    if not time_utc:
        return False
    day = str(time_utc)[:10]
    start, end = period
    return (not start or day >= start) and (not end or day <= end)


def describe(period):
    start, end = period
    return start if start == end else f"{start or 'początek'} – {end or 'koniec'}"
