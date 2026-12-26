import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

import make_samples
import sortierer
import web


def deadlines(text, written=date(2027, 3, 1)):
    return [(d["date"], d["estimated"]) for d in sortierer.deadlines_of(text, written)]


class Dates(unittest.TestCase):
    def test_letter_date_skips_birth_date_and_earlier_letters(self):
        text = "Muster GmbH\nIhr Schreiben vom 02.02.2027\ngeb. 05.05.1980\nOrtsdorf, 9. März 2027"
        self.assertEqual(sortierer.letter_date(text), date(2027, 3, 9))
        self.assertIsNone(sortierer.letter_date("geboren am 05.05.1980, seit 01.01.2020"))

    def test_absolute_deadlines(self):
        for text in ("Bitte antworten Sie bis zum 20.04.2027.",
                     "Die Unterlagen müssen spätestens am 20. April 2027 vorliegen.",
                     "Der Betrag ist fällig am 20.4.27.",
                     "Frist zur Abgabe: 20.04.2027"):
            self.assertEqual(deadlines(text), [("2027-04-20", False)], text)

    def test_relative_deadlines_count_from_the_letter_date(self):
        self.assertEqual(deadlines("Zahlen Sie binnen zwei Wochen."), [("2027-03-15", True)])
        self.assertEqual(deadlines("Innerhalb von 10 Tagen nach Zugang."), [("2027-03-11", True)])
        self.assertEqual(deadlines("Widerspruch innerhalb eines Monats.", date(2027, 1, 31)),
                         [("2027-02-28", True)])
        self.assertEqual(deadlines("Bitte innerhalb von 14 Tagen.", None), [])

    def test_periods_and_other_dates_are_not_deadlines(self):
        for text in ("Bewilligungszeitraum vom 01.06.2027 bis 31.05.2028.",
                     "Abrechnung von 01.01.2027 bis zum 31.12.2027.",
                     "Der Ausweis ist gültig bis 31.12.2029.",
                     "Sie sind geboren am 05.05.1980.",
                     "Ihr Schreiben vom 02.02.2027 liegt vor.",
                     "Bitte zahlen Sie bis zum 31.02.2027."):
            self.assertEqual(deadlines(text), [], text)

    def test_a_document_date_does_not_hide_the_deadline_after_it(self):
        self.assertEqual(deadlines("Bitte begleichen Sie unsere Rechnung vom 05.01.2027 bis zum 20.01.2027."),
                         [("2027-01-20", False)])

    def test_periods_without_vom_or_year_are_not_deadlines(self):
        for text in ("Abrechnungszeitraum: 01.01.2026 bis 31.12.2026",
                     "Abrechnung vom 1. Januar bis 31. Dezember 2026.",
                     "Zeitraum vom 1.1. bis 31.12.2026.",
                     "Sie waren vom 1. bis zum 31.12.2026 versichert."):
            self.assertEqual(deadlines(text), [], text)

    def test_more_common_wordings(self):
        for text in ("Bitte zahlen Sie bis einschließlich 15.04.2027.",
                     "Wir erwarten Ihre Antwort bis Freitag, den 15.04.2027."):
            self.assertEqual(deadlines(text), [("2027-04-15", False)], text)
        for text in ("Bitte zahlen Sie innerhalb von 14 Kalendertagen.",
                     "Bitte antworten Sie binnen 14 Werktagen."):
            self.assertEqual(deadlines(text), [("2027-03-15", True)], text)

    def test_dates_without_a_year_mean_the_next_one(self):
        self.assertEqual(deadlines("Bitte zahlen Sie bis zum 15.04. auf unser Konto."), [("2027-04-15", True)])
        self.assertEqual(deadlines("Bitte antworten Sie bis zum 15. Februar."), [("2028-02-15", True)])
        self.assertEqual(deadlines("Bitte zahlen Sie bis zum 15.04. 29,90 Euro."), [("2027-04-15", True)])


class Filing(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.inbox, self.archive = self.folder / "inbox", self.folder / "archive"
        self.inbox.mkdir()

    def letter(self, content):
        path = self.inbox / "scan.pdf"
        path.write_bytes(content)
        return path

    def test_never_overwrites_and_logs_each_move(self):
        first = sortierer.file_letter(self.letter(b"one"), self.archive, "Post", "Brief.pdf", ["2027-04-20"])
        second = sortierer.file_letter(self.letter(b"two"), self.archive, "Post", "Brief.pdf")
        self.assertEqual((first.name, second.name), ("Brief.pdf", "Brief (2).pdf"))
        self.assertEqual((first.read_bytes(), second.read_bytes()), (b"one", b"two"))
        self.assertEqual(len((self.archive / "log.csv").read_text().splitlines()), 2)
        calendar = (self.archive / "fristen.ics").read_text()
        self.assertIn("DTSTART;VALUE=DATE:20270420", calendar)
        self.assertEqual(calendar.count("END:VCALENDAR"), 1)

    def test_names_cannot_leave_the_archive(self):
        target = sortierer.file_letter(self.letter(b"x"), self.archive, "../..", "../../evil.pdf")
        self.assertIn(self.archive, target.parents)

    def test_bad_deadline_moves_nothing(self):
        path = self.letter(b"x")
        with self.assertRaises(ValueError):
            sortierer.file_letter(path, self.archive, "Post", "Brief.pdf", ["soon"])
        self.assertTrue(path.exists())


class Web(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        self.inbox, self.archive = folder / "inbox", folder / "archive"
        self.server = web.make_server(self.inbox, self.archive, port=0)
        (self.inbox / "scan.pdf").write_bytes(b"not really a pdf")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def status(self, path="/", form=None, headers={}):
        data = urllib.parse.urlencode(form).encode() if form else None
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url + path, data, headers)) as reply:
                return reply.status
        except urllib.error.HTTPError as error:
            return error.code

    def test_only_the_local_page_may_file(self):
        form = {"token": self.server.token, "file": "scan.pdf", "category": "Post",
                "date": "2027-01-01", "sender": "A", "subject": "B"}
        self.assertEqual(self.status(headers={"Host": "evil.example"}), 403)
        self.assertEqual(self.status("/file", {**form, "token": "guess"}), 403)
        self.assertEqual(self.status("/file", form, {"Origin": "http://evil.example"}), 403)
        self.assertEqual(self.status("/file", {**form, "file": "../archive/log.csv"}), 404)
        self.assertTrue((self.inbox / "scan.pdf").exists())
        self.assertEqual(self.status("/file", {**form, "extra": "2027-05-05"}), 200)  # after the redirect
        self.assertIn("DTSTART;VALUE=DATE:20270505", (self.archive / "fristen.ics").read_text())
        self.assertTrue((self.archive / "Post" / "2027-01-01 A – B.pdf").exists())


@unittest.skipUnless(shutil.which("tesseract"), "tesseract not installed")
class SampleLetters(unittest.TestCase):
    def test_all_samples_end_to_end_including_the_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            inbox = Path(folder)
            make_samples.make(inbox)
            rules = sortierer.load_rules()
            found = [sortierer.propose(path, rules) for path in sortierer.inbox_files(inbox)]
        self.assertEqual([f["category"] for f in found],
                         ["Wohnen", "Versicherung", "Behörden", "Wohnen", "Rechnungen"])
        self.assertEqual([f["date"] for f in found],
                         ["2027-01-11", "2027-01-04", "2027-01-18", "2027-01-07", "2027-01-20"])
        self.assertEqual([[d["date"] for d in f["deadlines"]] for f in found],
                         [["2027-02-15"], ["2027-01-18"], ["2027-02-18"], ["2027-01-31"], ["2027-02-03"]])
        self.assertEqual(found[4]["sender"], "Fitnessclub Hantelhausen")
        self.assertEqual(found[4]["subject"], "Mahnung zur Mitgliedsrechnung")


if __name__ == "__main__":
    unittest.main()
