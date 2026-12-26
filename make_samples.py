#!/usr/bin/env python3
"""Write invented sample letters into data/inbox. Every name and number is made up."""
import sys
from pathlib import Path

import fitz

RECIPIENT = "Erika Mustermann\nMusterweg 1\n00000 Beispielhausen"

LETTERS = {
    "scan_0001.pdf": ("Stadtwerke Beispielhausen · Energieplatz 2 · 00000 Beispielhausen", "11.01.2027",
                      "Jahresrechnung Stromlieferung 2026",
                      "für Ihren Stromverbrauch vom 01.01.2026 bis 31.12.2026 ergibt sich eine\n"
                      "Nachzahlung von 84,20 Euro. Bitte zahlen Sie den Betrag bis zum 15.02.2027."),
    "scan_0002.pdf": ("Fantasia Versicherung AG · Policenring 5 · 00000 Beispielhausen", "4. Januar 2027",
                      "Beitragsrechnung Hausratversicherung",
                      "Ihr Jahresbeitrag beträgt 96,00 Euro. Bitte überweisen Sie ihn innerhalb\n"
                      "von 14 Tagen auf das unten genannte Konto."),
    "scan_0003.pdf": ("Bürgeramt Musterstadt · Rathausgasse 3 · 00000 Musterstadt", "18.01.2027",
                      "Bescheid über Ihren Anwohnerparkausweis",
                      "Ihr Antrag vom 02.12.2026 ist bewilligt. Gegen diesen Bescheid können Sie\n"
                      "innerhalb eines Monats Widerspruch einlegen."),
    "scan_0004.pdf": ("Hausverwaltung Sonnenhof · Lindenallee 8 · 00000 Beispielhausen", "07.01.2027",
                      "Nebenkostenabrechnung 2026",
                      "anbei erhalten Sie die Abrechnung der Nebenkosten. Bitte begleichen Sie die\n"
                      "Nachzahlung spätestens bis zum 31. Januar 2027."),
    "scan_0005.pdf": ("Fitnessclub Hantelhausen · Sportweg 9 · 00000 Beispielhausen", "20.01.2027",
                      "Mahnung zur Mitgliedsrechnung",
                      "leider ist Ihr Beitrag noch offen. Bitte zahlen Sie 29,90 Euro\n"
                      "bis zum 03.02.2027."),
}
ENGLISH_RECIPIENT = "Jane Sample\n1 Sample Street\nSamplewood"

ENGLISH_LETTERS = {
    "scan_0006.pdf": ("Samplewood Energy Ltd · 4 Example Road · Samplewood", "12 January 2027",
                      "Electricity invoice for 2026",
                      "your electricity use from 1 January 2026 to 31 December 2026 leaves an amount\n"
                      "due of 48.10 pounds. Please pay by 16 February 2027."),
    "scan_0007.pdf": ("Placeholder Insurance Inc. · 10 Demo Street · Faketown", "January 8, 2027",
                      "Policy renewal premium",
                      "your annual insurance premium is 120.00 dollars. Please pay it within\n"
                      "fourteen (14) days of the date of this letter."),
}
SCANNED = {"scan_0005.pdf"}  # saved as a slightly crooked picture, so OCR has to read it


def letter(sender, written, subject, body, english=False):
    if english:
        recipient, dateline = ENGLISH_RECIPIENT, f"Samplewood, {written}"
        text = f"Dear Ms Sample,\n\n{body}\n\nKind regards"
    else:
        recipient, dateline = RECIPIENT, f"Beispielhausen, den {written}"
        text = f"Sehr geehrte Frau Mustermann,\n\n{body}\n\nMit freundlichen Grüßen"
    document = fitz.open()
    page = document.new_page()  # A4
    blocks = [(70, sender, 9), (130, recipient, 11), (230, dateline, 11), (280, subject, 14), (330, text, 11)]
    for top, block, size in blocks:
        for number, line in enumerate(block.split("\n")):
            page.insert_text((70, top + number * size * 1.5), line, fontsize=size)
    return document


def scanned(document):
    picture = document[0].get_pixmap(matrix=fitz.Matrix(2.5, 2.5).prerotate(1.2), colorspace=fitz.csGRAY)
    result = fitz.open()
    page = result.new_page()
    page.insert_image(page.rect, pixmap=picture)
    return result


def make(inbox):
    inbox.mkdir(parents=True, exist_ok=True)
    for name, parts in LETTERS.items():
        document = letter(*parts)
        (scanned(document) if name in SCANNED else document).save(inbox / name, deflate=True)
    for name, parts in ENGLISH_LETTERS.items():
        letter(*parts, english=True).save(inbox / name, deflate=True)
    return len(LETTERS) + len(ENGLISH_LETTERS)


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / "data" / "inbox"
    print(f"{make(folder)} sample letters written to {folder}")
