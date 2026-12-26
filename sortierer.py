#!/usr/bin/env python3
"""Sort scanned letters: read them, propose a file name and folder, find deadlines."""
import argparse
import calendar
import csv
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import fitz  # PyMuPDF

HERE = Path(__file__).resolve().parent
SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg"}
MAX_PAGES = 3

MONTHS = ["januar", "februar", "märz", "april", "mai", "juni", "juli",
          "august", "september", "oktober", "november", "dezember"]
# Capitalised only, so "you may 3 times" is not the month of May.
EN_MONTH = (r"(January|February|March|April|May|June|July|August|September|October|November|December|"
            r"(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\b\.?)")
EN_SHORT = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
SLASH_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/((?:19|20)\d{2}|\d{2})\b")
NUMBERS = {"einem": 1, "einer": 1, "eines": 1, "zwei": 2, "drei": 3, "vier": 4, "sechs": 6,
           "a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
           "ten": 10, "fourteen": 14, "thirty": 30}
WORDS = {"de": {"other": "Sonstiges", "undated": "ohne Datum", "sender": "Unbekannt",
                "subject": "Schreiben", "deadline": "Frist"},
         "en": {"other": "Other", "undated": "undated", "sender": "Unknown",
                "subject": "Letter", "deadline": "Deadline"}}

DATE = r"(\d{2}\.\d{2}\.\d{4})"
DAY_MONTH = r"(\d{2})\.(\d{2})\.(?!\s?(?:19|20)\d{2}|\d)"  # "bis zum 15.02." without a year
WEEKDAY = (r"(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|"
           r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)")
# The word(s) right before a date that turn it into a deadline.
BEFORE_DEADLINE = re.compile(
    r"(?:\bbis(?:\s+spätestens)?(?:\s+einschließlich)?(?:\s+zum)?|\bspätestens(?:\s+(?:am|zum))?|"
    r"\bfällig\s+(?:am|zum)|\bFrist\b[^.]{0,30}?|"
    r"\b(?:by|before|until|no\s+later\s+than|not\s+later\s+than|on\s+or\s+before)"
    r"(?:\s+(?:\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)|close\s+of\s+business)\s+on)?(?:\s+the)?|"
    r"\bdue(?:\s+date)?(?:\s+(?:on|by))?:?(?:\s+the)?|\bdeadline\b[^.]{0,30}?)\s*"
    rf"(?:{WEEKDAY},?\s*)?(?:den\s+|zum\s+)?(?:{DATE}|{DAY_MONTH})", re.I)
# A date right before "bis"/"until" makes a period ("01.01. bis 31.12."), not a deadline ...
PERIOD_START = re.compile(
    rf"(?:\d{{1,2}}\.\s?\d{{1,2}}\.(?:\d{{4}})?|\b(?:vom|von)\s+\d{{1,2}}\.|"
    rf"\b\d{{1,2}}\.\s*(?:{'|'.join(MONTHS)}))\s*$", re.I)
# ... unless it only dates a document: "Ihre Rechnung vom 05.01. bis zum 20.01. begleichen".
DOCUMENT_DATE = re.compile(
    r"(?:(?<!ab)rechnung|schreiben|bescheid|mahnung|antrag|angebot)(?:e?s)?\s+vom\s+[\d.]+\s*$", re.I)
VALIDITY = re.compile(r"\b(?:gültig|gilt|läuft|valid|expires?|runs?|covered)\b[^.,]{0,30}?\s*$", re.I)
RELATIVE = re.compile(
    r"\b(?:innerhalb|binnen|within)\s+(?:von\s+|a\s+period\s+of\s+)?"
    r"(?:[a-z-]+\s+\((?=\d))?"  # "fourteen (14) days"
    rf"(\d{{1,3}}|(?:{'|'.join(NUMBERS)})\b)\)?\s+"
    r"(?:Kalender|Werk|Arbeits|calendar\s+|business\s+|working\s+)?(Tag|Woche|Monat|day|week|month)", re.I)
# "You have 30 days from the date of this letter to appeal."
DAYS_FROM = re.compile(
    rf"\byou\s+have\s+(\d{{1,3}}|(?:{'|'.join(NUMBERS)})\b)\s+(?:calendar\s+|business\s+|working\s+)?"
    r"(day|week|month)s?\s+(?=to\b|from\b)", re.I)
SALUTATION = re.compile(r"^(sehr geehrte|hallo\b|guten tag|liebe[rs]?\b|dear\b|to whom|hello\b|hi\b)", re.I)
REFERENCE_LINE = re.compile(
    r"^(aktenzeichen|az\.?|kundennummer|kunden-nr|rechnungsnummer|vertragsnummer|"
    r"mitgliedsnummer|ihr zeichen|unser zeichen|datum|seite|"
    r"(?:account|invoice|policy|customer)\s*(?:number|no\b|ref)|(?:your|our) ref|reference|date|page)\b", re.I)


def read_slash(match):
    """04/05/2027 -> (day, month, year, ambiguous). If both readings work, take the earlier one."""
    first, second = int(match[1]), int(match[2])
    year = match[3] if len(match[3]) == 4 else "20" + match[3]
    if first > 12:
        return first, second, year, False
    if second > 12 or first == second:
        return second, first, year, False
    month, day = sorted((first, second))
    return day, month, year, True


def ambiguous_dates(text):
    """The dates that could be read two ways, mapped to their other reading."""
    return {f"{d:02d}.{m:02d}.{y}": f"{m:02d}.{d:02d}.{y}"
            for d, m, y, unsure in map(read_slash, SLASH_DATE.finditer(text)) if unsure}


def normalize_english(text):
    def number(name):
        return EN_SHORT.index(name[:3].lower()) + 1

    ordinal = r"(\d{1,2})(?:st|nd|rd|th)?"
    for pattern, day, month, year in (
            (rf"\b{ordinal}\s+(?:of\s+)?{EN_MONTH},?\s+(\d{{4}})\b", 1, 2, 3),  # 5 January 2027
            (rf"\b{EN_MONTH}\s+{ordinal},?\s+(\d{{4}})\b", 2, 1, 3),  # January 5, 2027
            (rf"\b{ordinal}\s+(?:of\s+)?{EN_MONTH}(?!\w)", 1, 2, None),
            (rf"\b{EN_MONTH}\s+{ordinal}\b", 2, 1, None)):
        text = re.sub(pattern, lambda m: f"{int(m[day]):02d}.{number(m[month]):02d}." +
                      (m[year] if year else ""), text)
    text = re.sub(r"\b(20\d{2})-(\d{2})-(\d{2})\b", r"\3.\2.\1", text)  # 2027-01-05

    def slash(match):
        day, month, year, _ = read_slash(match)
        return f"{day:02d}.{month:02d}.{year}"
    return SLASH_DATE.sub(slash, text)


def normalize_dates(text):
    """Rewrite every German or English date to DD.MM.YYYY so one pattern finds them all."""
    text = unicodedata.normalize("NFC", text)
    month = "|".join(MONTHS)
    text = re.sub(rf"\b(\d{{1,2}})\.\s*({month})\s+(\d{{4}})\b",
                  lambda m: f"{int(m[1]):02d}.{MONTHS.index(m[2].lower()) + 1:02d}.{m[3]}",
                  text, flags=re.I)
    text = re.sub(rf"\b(\d{{1,2}})\.\s*({month})\b",  # "15. Februar" without a year
                  lambda m: f"{int(m[1]):02d}.{MONTHS.index(m[2].lower()) + 1:02d}.", text, flags=re.I)
    text = normalize_english(text)
    # A two-digit year must be glued to the month, or "bis 15.02. 30 Euro" would mean 2030.
    return re.sub(r"\b(\d{1,2})\.\s?(\d{1,2})\.(?:\s?((?:19|20)\d{2})|(\d{2}))(?![\d,])",
                  lambda m: f"{int(m[1]):02d}.{int(m[2]):02d}.{m[3] or '20' + m[4]}", text)


def parse_date(text):
    try:
        return datetime.strptime(text, "%d.%m.%Y").date()
    except ValueError:
        return None


def add_months(day, months):
    year, month = divmod(day.month - 1 + months, 12)
    year += day.year
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def next_date(day, month, after):
    """The first day.month. on or after the letter date."""
    for year in (after.year, after.year + 1):
        found = parse_date(f"{day}.{month}.{year}")
        if found and found >= after:
            return found
    return None


def lines_of(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def letter_date(text):
    """The date of the letter itself, not a birth date or the date of an earlier letter."""
    lines = lines_of(normalize_dates(text))
    # "Datum: X", "Ort, den X" or a line that is only a date
    for pattern in (rf"^(?:Datum|Date|Issue date|Invoice date|Letter date):?\s*{DATE}", rf"^[^\d,]{{2,40}},\s*(?:den\s+)?{DATE}$", rf"^{DATE}$"):
        for line in lines:
            match = re.search(pattern, line, re.I)
            if match and parse_date(match[1]):
                return parse_date(match[1])
    for line in lines[:15]:
        for match in re.finditer(DATE, line):
            before = line[:match.start()]
            if not re.search(r"\b(geboren|geb\.|vom|seit|ab|bis|born|birth:?|dated|of|from|since|by|until)\s*((am|on)\s*)?$", before, re.I):
                if parse_date(match[1]):
                    return parse_date(match[1])
    return None


def language_of(text):
    german = len(re.findall(r"\b(?:der|die|das|und|Sie|ist|nicht|Ihre?[nmr]?|mit|für)\b", text))
    english = len(re.findall(r"\b(?:the|and|you|your|for|with|please|of)\b", text, re.I))
    return "en" if english > german else "de"


def sender_of(text):
    for line in lines_of(text)[:8]:
        name = re.split(r"\s*[·•|,]\s*|\s+-\s+", line)[0]
        if len(re.findall(r"[^\W\d_]", name)) >= 3 and not REFERENCE_LINE.match(name):
            return name[:60]
    return WORDS[language_of(text)]["sender"]


def subject_of(text):
    lines = lines_of(text)
    for line in lines:
        match = re.match(r"(?:Betreff|Betrifft|Subject|Re):\s*(.+)", line, re.I)
        if match:
            return match[1][:80]
    for index, line in enumerate(lines):
        if SALUTATION.match(line):
            for candidate in reversed(lines[:index]):
                if not REFERENCE_LINE.match(candidate) and not re.search(DATE, normalize_dates(candidate)):
                    return candidate[:80]
            break
    return WORDS[language_of(text)]["subject"]


def sentences_of(text):
    """Sentences as the letter has them; "31. Januar" must not end one."""
    flat = " ".join(lines_of(unicodedata.normalize("NFC", text)))
    sentences = []
    for part in re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ])", flat):
        if sentences and re.search(r"\b\d{1,2}\.$", sentences[-1]) and part.split()[0].strip(".,").lower() in MONTHS:
            sentences[-1] += " " + part
        else:
            sentences.append(part)
    return sentences


def deadlines_of(text, written):
    """Absolute dates are taken as they are; "within 14 days" counts from the letter date."""
    found, unsure = {}, ambiguous_dates(text)
    for quote in sentences_of(text):
        sentence = normalize_dates(quote)  # for matching only; the page shows the original
        for match in BEFORE_DEADLINE.finditer(sentence):
            before = sentence[:match.start()]
            # Only "bis"/"until" can end a period or a validity; "pay by" never does.
            if match[0].lower().startswith(("bis", "until")) and (
                    VALIDITY.search(before) or PERIOD_START.search(before) and not DOCUMENT_DATE.search(before)):
                continue
            day = parse_date(match[1]) if match[1] else \
                next_date(match[2], match[3], written) if written else None
            if day and written and day < written and match[1] in unsure:
                day = parse_date(unsure[match[1]]) or day  # a deadline is not older than its letter
            if day:
                found.setdefault(day, {"date": day.isoformat(), "sentence": quote,
                                       "estimated": not match[1] or match[1] in unsure})
        for match in [*RELATIVE.finditer(sentence), *DAYS_FROM.finditer(sentence)]:
            if not written:
                continue
            count = NUMBERS.get(match[1].lower()) or int(match[1])
            unit = match[2].lower()
            day = add_months(written, count) if unit in ("monat", "month") else \
                written + timedelta(days=count * (7 if unit in ("woche", "week") else 1))
            found.setdefault(day, {"date": day.isoformat(), "sentence": quote, "estimated": True})
    return [found[day] for day in sorted(found)]


def category_of(text, subject, rules, other="Sonstiges"):
    def score(words):
        return sum(len(re.findall(rf"\b{re.escape(w)}", text, re.I)) +
                   3 * len(re.findall(rf"\b{re.escape(w)}", subject, re.I)) for w in words)
    scores = {name: score(words) for name, words in rules.items()}
    best = max(scores, key=scores.get, default=None)
    return best if best and scores[best] else other


def clean_name(name):
    """Make one safe file or folder name: no path parts, no characters Obsidian or Windows reject."""
    name = unicodedata.normalize("NFC", name)
    name = re.sub(r'[/\\:|#^\[\]<>*?"\x00-\x1f]', " ", name)
    return re.sub(r"\s+", " ", name).strip(" .")[:110].rstrip(" .")


def ocr(image_path):
    if not shutil.which("tesseract"):
        raise RuntimeError("tesseract is not installed (needed for scans)")
    result = subprocess.run(["tesseract", str(image_path), "-", "-l", "deu+eng", "--psm", "1"],
                            capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"tesseract failed: {result.stderr.strip()[:300]}")
    return result.stdout


def read_text(path):
    if path.suffix.lower() != ".pdf":
        return ocr(path)
    pages = []
    with fitz.open(path) as document:
        for page in list(document)[:MAX_PAGES]:
            text = page.get_text()
            if len(text.strip()) < 20:  # a scan without a text layer
                with tempfile.TemporaryDirectory() as folder:
                    image = Path(folder) / "page.png"
                    page.get_pixmap(dpi=200).save(image)
                    text = ocr(image)
            pages.append(text)
    return "\n".join(pages)


def propose(path, rules):
    text = read_text(path)
    written = letter_date(text)
    sender, subject = sender_of(text), subject_of(text)
    language = language_of(text)
    return {
        "language": language,
        "date": written.isoformat() if written else "",
        "sender": sender,
        "subject": subject,
        "category": category_of(text, subject, rules[language], WORDS[language]["other"]),
        "deadlines": deadlines_of(text, written),
    }


def file_name(day, sender, subject, suffix, language="de"):
    return clean_name(f"{day or WORDS[language]['undated']} {sender} – {subject}") + suffix.lower()


def inbox_files(inbox):
    return sorted(p for p in inbox.iterdir()
                  if p.is_file() and not p.is_symlink() and p.suffix.lower() in SUFFIXES)


def load_rules(path=HERE / "rules.json"):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ics_text(value):
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", " ")


def add_to_calendar(calendar_file, day, title, label="Frist"):
    """Append one all-day event to an .ics file that any calendar app can import."""
    head = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//post-sortierer//DE\r\n"
    old = calendar_file.read_bytes().decode("utf-8") if calendar_file.exists() else head + "END:VCALENDAR\r\n"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    start = date.fromisoformat(day)
    event = (f"BEGIN:VEVENT\r\nUID:{uuid.uuid4()}@post-sortierer\r\nDTSTAMP:{stamp}\r\n"
             f"DTSTART;VALUE=DATE:{start:%Y%m%d}\r\nSUMMARY:{ics_text(label + ': ' + title)}\r\nEND:VEVENT\r\n")
    calendar_file.write_bytes(old.replace("END:VCALENDAR\r\n", event + "END:VCALENDAR\r\n").encode("utf-8"))


def file_letter(source, archive, category, name, deadlines=(), label="Frist"):
    """Move a letter into the archive. Never overwrites; every move is logged."""
    folder = archive / (clean_name(category) or "Sonstiges")
    folder.mkdir(parents=True, exist_ok=True)
    stem, suffix = Path(name).stem, source.suffix.lower()
    stem = clean_name(stem) or clean_name(source.stem) or "Brief"
    target, number = folder / (stem + suffix), 2
    while target.exists():
        target, number = folder / f"{stem} ({number}){suffix}", number + 1
    for day in deadlines:
        date.fromisoformat(day)  # reject a bad date before anything moves
    shutil.move(str(source), str(target))
    with open(archive / "log.csv", "a", newline="", encoding="utf-8") as log:
        csv.writer(log, delimiter=";").writerow(
            [datetime.now().isoformat(timespec="seconds"), source.name, target.relative_to(archive)])
    for day in deadlines:
        add_to_calendar(archive / "fristen.ics", day, target.stem, label)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, default=HERE / "data" / "inbox")
    parser.add_argument("--archive", type=Path, default=HERE / "data" / "archive")
    parser.add_argument("--apply", action="store_true", help="file the letters (default: only show)")
    args = parser.parse_args()
    if not args.inbox.is_dir():
        sys.exit(f"Inbox not found: {args.inbox} (try: python make_samples.py)")
    rules = load_rules()
    for path in inbox_files(args.inbox):
        try:
            found = propose(path, rules)
        except Exception as error:  # one broken file must not stop the others
            print(f"{path.name}: could not be read ({error})", file=sys.stderr)
            continue
        name = file_name(found["date"], found["sender"], found["subject"], path.suffix, found["language"])
        print(f"{path.name}\n  -> {found['category']}/{name}")
        for deadline in found["deadlines"]:
            note = " (estimated, please check)" if deadline["estimated"] else ""
            print(f"     deadline {deadline['date']}{note}")
        if args.apply:
            file_letter(path, args.archive, found["category"], name,
                        [d["date"] for d in found["deadlines"]], WORDS[found["language"]]["deadline"])


if __name__ == "__main__":
    main()
