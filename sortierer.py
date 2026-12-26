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
NUMBERS = {"einem": 1, "einer": 1, "eines": 1, "zwei": 2, "drei": 3, "vier": 4, "sechs": 6}

DATE = r"(\d{2}\.\d{2}\.\d{4})"
DAY_MONTH = r"(\d{2})\.(\d{2})\.(?!\s?(?:19|20)\d{2}|\d)"  # "bis zum 15.02." without a year
WEEKDAY = r"(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag)"
# The word(s) right before a date that turn it into a deadline.
BEFORE_DEADLINE = re.compile(
    r"(?:\bbis(?:\s+spätestens)?(?:\s+einschließlich)?(?:\s+zum)?|\bspätestens(?:\s+(?:am|zum))?|"
    r"\bfällig\s+(?:am|zum)|\bFrist\b[^.]{0,30}?)\s*"
    rf"(?:{WEEKDAY},?\s*)?(?:den\s+|zum\s+)?(?:{DATE}|{DAY_MONTH})", re.I)
# A date right before "bis" makes a period ("01.01. bis 31.12."), not a deadline ...
PERIOD_START = re.compile(
    rf"(?:\d{{1,2}}\.\s?\d{{1,2}}\.(?:\d{{4}})?|\b(?:vom|von)\s+\d{{1,2}}\.|"
    rf"\b\d{{1,2}}\.\s*(?:{'|'.join(MONTHS)}))\s*$", re.I)
# ... unless it only dates a document: "Ihre Rechnung vom 05.01. bis zum 20.01. begleichen".
DOCUMENT_DATE = re.compile(
    r"(?:(?<!ab)rechnung|schreiben|bescheid|mahnung|antrag|angebot)(?:e?s)?\s+vom\s+[\d.]+\s*$", re.I)
VALIDITY = re.compile(r"\b(?:gültig|gilt|läuft)\b[^.]{0,30}?\s*$", re.I)
RELATIVE = re.compile(
    r"\b(?:innerhalb|binnen)\s+(?:von\s+)?(\d{1,3}|einem|einer|eines|zwei|drei|vier|sechs)\s+"
    r"(?:Kalender|Werk|Arbeits)?(Tag|Woche|Monat)", re.I)
SALUTATION = re.compile(r"^(sehr geehrte|hallo\b|guten tag|liebe[rs]?\b)", re.I)
REFERENCE_LINE = re.compile(
    r"^(aktenzeichen|az\.?|kundennummer|kunden-nr|rechnungsnummer|vertragsnummer|"
    r"mitgliedsnummer|ihr zeichen|unser zeichen|datum|seite)\b", re.I)


def normalize_dates(text):
    """Rewrite every German date to DD.MM.YYYY so one pattern finds them all."""
    text = unicodedata.normalize("NFC", text)
    month = "|".join(MONTHS)
    text = re.sub(rf"\b(\d{{1,2}})\.\s*({month})\s+(\d{{4}})\b",
                  lambda m: f"{int(m[1]):02d}.{MONTHS.index(m[2].lower()) + 1:02d}.{m[3]}",
                  text, flags=re.I)
    text = re.sub(rf"\b(\d{{1,2}})\.\s*({month})\b",  # "15. Februar" without a year
                  lambda m: f"{int(m[1]):02d}.{MONTHS.index(m[2].lower()) + 1:02d}.", text, flags=re.I)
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
    for pattern in (rf"^Datum:?\s*{DATE}", rf"^[^\d,]{{2,40}},\s*(?:den\s+)?{DATE}$", rf"^{DATE}$"):
        for line in lines:
            match = re.search(pattern, line, re.I)
            if match and parse_date(match[1]):
                return parse_date(match[1])
    for line in lines[:15]:
        for match in re.finditer(DATE, line):
            before = line[:match.start()]
            if not re.search(r"(geboren|geb\.|vom|seit|ab|bis)\s*(am\s*)?$", before, re.I):
                if parse_date(match[1]):
                    return parse_date(match[1])
    return None


def sender_of(text):
    for line in lines_of(text)[:8]:
        name = re.split(r"\s*[·•|,]\s*|\s+-\s+", line)[0]
        if len(re.findall(r"[^\W\d_]", name)) >= 3 and not REFERENCE_LINE.match(name):
            return name[:60]
    return "Unbekannt"


def subject_of(text):
    lines = lines_of(text)
    for line in lines:
        match = re.match(r"(?:Betreff|Betrifft):\s*(.+)", line, re.I)
        if match:
            return match[1][:80]
    for index, line in enumerate(lines):
        if SALUTATION.match(line):
            for candidate in reversed(lines[:index]):
                if not REFERENCE_LINE.match(candidate) and not re.search(DATE, normalize_dates(candidate)):
                    return candidate[:80]
            break
    return "Schreiben"


def sentences_of(text):
    flat = " ".join(lines_of(normalize_dates(text)))
    return re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ])", flat)


def deadlines_of(text, written):
    """Absolute dates are taken as they are; "within 14 days" counts from the letter date."""
    found = {}
    for sentence in sentences_of(text):
        for match in BEFORE_DEADLINE.finditer(sentence):
            before = sentence[:match.start()]
            if VALIDITY.search(before) or (PERIOD_START.search(before) and not DOCUMENT_DATE.search(before)):
                continue
            day = parse_date(match[1]) if match[1] else \
                next_date(match[2], match[3], written) if written else None
            if day:
                found.setdefault(day, {"date": day.isoformat(), "sentence": sentence,
                                       "estimated": not match[1]})
        for match in RELATIVE.finditer(sentence):
            if not written:
                continue
            count = NUMBERS.get(match[1].lower()) or int(match[1])
            unit = match[2].lower()
            day = add_months(written, count) if unit == "monat" else \
                written + timedelta(days=count * (7 if unit == "woche" else 1))
            found.setdefault(day, {"date": day.isoformat(), "sentence": sentence, "estimated": True})
    return [found[day] for day in sorted(found)]


def category_of(text, subject, rules):
    def score(words):
        return sum(len(re.findall(rf"\b{re.escape(w)}", text, re.I)) +
                   3 * len(re.findall(rf"\b{re.escape(w)}", subject, re.I)) for w in words)
    scores = {name: score(words) for name, words in rules.items()}
    best = max(scores, key=scores.get, default=None)
    return best if best and scores[best] else "Sonstiges"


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
    return {
        "date": written.isoformat() if written else "",
        "sender": sender,
        "subject": subject,
        "category": category_of(text, subject, rules),
        "deadlines": deadlines_of(text, written),
    }


def file_name(day, sender, subject, suffix):
    return clean_name(f"{day or 'ohne Datum'} {sender} – {subject}") + suffix.lower()


def inbox_files(inbox):
    return sorted(p for p in inbox.iterdir()
                  if p.is_file() and not p.is_symlink() and p.suffix.lower() in SUFFIXES)


def load_rules(path=HERE / "rules.json"):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ics_text(value):
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", " ")


def add_to_calendar(calendar_file, day, title):
    """Append one all-day event to an .ics file that any calendar app can import."""
    head = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//post-sortierer//DE\r\n"
    old = calendar_file.read_bytes().decode("utf-8") if calendar_file.exists() else head + "END:VCALENDAR\r\n"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    start = date.fromisoformat(day)
    event = (f"BEGIN:VEVENT\r\nUID:{uuid.uuid4()}@post-sortierer\r\nDTSTAMP:{stamp}\r\n"
             f"DTSTART;VALUE=DATE:{start:%Y%m%d}\r\nSUMMARY:{ics_text('Frist: ' + title)}\r\nEND:VEVENT\r\n")
    calendar_file.write_bytes(old.replace("END:VCALENDAR\r\n", event + "END:VCALENDAR\r\n").encode("utf-8"))


def file_letter(source, archive, category, name, deadlines=()):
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
        add_to_calendar(archive / "fristen.ics", day, target.stem)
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
        name = file_name(found["date"], found["sender"], found["subject"], path.suffix)
        print(f"{path.name}\n  -> {found['category']}/{name}")
        for deadline in found["deadlines"]:
            note = " (estimated, please check)" if deadline["estimated"] else ""
            print(f"     deadline {deadline['date']}{note}")
        if args.apply:
            file_letter(path, args.archive, found["category"], name,
                        [d["date"] for d in found["deadlines"]])


if __name__ == "__main__":
    main()
