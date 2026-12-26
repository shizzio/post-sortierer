# Post-Sortierer

Sorts scanned letters in **German and English**. Drop scans into a folder, check the proposals in your browser, click once: the letter gets a clear file name, lands in the right folder, and its deadlines go into a calendar file.

Everything runs on your own computer. No cloud, no account, no AI service.

![Review page with proposed date, sender, subject, folder and deadline](docs/screenshot.png)

## What it does

- **Reads** PDFs and images. Uses the PDF text layer if there is one, otherwise OCR with Tesseract (also for crooked scans).
- **Proposes** letter date, sender, subject and folder. File names look like `2027-01-11 Stadtwerke Beispielhausen – Jahresrechnung Stromlieferung 2026.pdf`.
- **Finds deadlines**, both fixed ("bis zum 15.02.2027", "due by 16 February 2027") and relative ("innerhalb von 14 Tagen", "within fourteen (14) days"), and shows the sentence each one came from.
- **Ignores look-alikes** such as birth dates, "Ihr Schreiben vom …", "your letter dated …", service periods and "valid until".
- **Speaks both languages:** the review page follows your browser language and has a switch. Folder names follow the language of the letter.
- **Files safely:** nothing moves without your click, nothing is overwritten or deleted, and every move is written to `log.csv`.
- **Exports** deadlines to `fristen.ics` for any calendar app.

## Try it

Needs Python 3.9+ and [Tesseract](https://github.com/tesseract-ocr/tesseract) with German language data (`brew install tesseract tesseract-lang` or `apt install tesseract-ocr tesseract-ocr-deu`).

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python make_samples.py   # seven invented letters (German and English) in data/inbox
python web.py            # http://127.0.0.1:8765
```

Command line instead of the browser:

```bash
python sortierer.py                                   # show proposals only
python sortierer.py --inbox ~/Scans --archive ~/Post --apply
```

`--apply` files every letter without asking, so run it without the flag first.

Folders are chosen by keywords in [`rules.json`](rules.json). Add your own.

## How it is built

| File | Job |
|---|---|
| `sortierer.py` | reading, date and deadline rules, filing, command line |
| `web.py` | review page, Python standard library `http.server` |
| `make_samples.py` | generates the sample letters, including one rotated scan |
| `test_sortierer.py` | date rules, filing safety, web protection, end-to-end with real OCR |

The web page listens on `127.0.0.1` only, checks `Host` and `Origin`, uses a form token, and never accepts file paths from the browser.

## Limits

- Rules, not understanding: unusual layouts give wrong senders or subjects. That is why you review them first.
- **Deadlines can be missed.** "None found" does not mean the letter has none; you can type one in by hand.
- **Deadlines are a reading aid, not legal advice.** Relative deadlines are counted from the letter date and do not consider delivery, weekends or holidays. Always check the letter.
- Only the first three pages are read.
- German and English only.
- A date like `04/05/2027` can be read two ways. The earlier day is taken and marked as estimated.

## License

[AGPL-3.0](LICENSE), because it builds on [PyMuPDF](https://github.com/pymupdf/PyMuPDF).
