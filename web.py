#!/usr/bin/env python3
"""Local web page to check the proposals and file the letters. Listens on 127.0.0.1 only."""
import argparse
import html
import os
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import fitz

import sortierer

STYLE = """
:root{color-scheme:light dark;--bg:#f4f5f7;--card:#fff;--line:#d9dce1;--text:#1c1e21;--soft:#5f6670;--accent:#2f5bd3}
@media (prefers-color-scheme:dark){:root{--bg:#111318;--card:#1a1d24;--line:#2c313b;--text:#e8eaed;--soft:#a0a7b3;--accent:#7c9cff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,sans-serif}
main{max-width:980px;margin:0 auto;padding:24px 16px}h1{margin:0 0 4px;font-size:26px}
a{color:var(--accent)}.soft{color:var(--soft)}.done{border-left:4px solid #2da44e}.error{border-left:4px solid #d1242f}
article,.note{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-top:16px}
article{display:grid;grid-template-columns:200px 1fr;gap:20px}
article img{width:100%;border:1px solid var(--line);border-radius:6px;background:#fff}
h2{margin:0 0 8px;font-size:14px;word-break:break-all}
.fields{display:grid;grid-template-columns:1fr 1fr;gap:10px}
label{display:block;font-size:12px;color:var(--soft)}
input[type=text],input[type=date]{width:100%;padding:7px 9px;border:1px solid var(--line);border-radius:7px;background:transparent;color:inherit;font:inherit}
fieldset{border:0;padding:0;margin:14px 0 0}legend{font-weight:600;padding:0}
.deadline{display:grid;grid-template-columns:auto 160px 1fr;gap:10px;align-items:start;margin-top:8px}
.deadline small{color:var(--soft)}.extra{margin-top:10px;max-width:200px}
button{margin-top:14px;padding:9px 20px;border:0;border-radius:7px;background:var(--accent);color:#fff;font:inherit;font-weight:600;cursor:pointer}
@media (max-width:640px){article,.fields{grid-template-columns:1fr}article img{max-width:220px}.deadline{grid-template-columns:auto 1fr}.deadline small{grid-column:2}}
"""


TEXT = {
    "de": dict(intro="{n} Briefe im Eingang. Vorschläge prüfen, dann ablegen. Nichts wird ohne Klick verschoben.",
               empty="Der Eingang ist leer.", filed="Abgelegt", unreadable="Konnte nicht gelesen werden",
               keep="Frist übernehmen", day="Fristdatum", estimated="Geschätzt, bitte prüfen.",
               none="Keine Frist erkannt.", own="Frist selbst eintragen", page="Erste Seite von",
               date="Briefdatum", folder="Ordner", sender="Absender", subject="Betreff",
               deadlines="Fristen", button="Ablegen", switch="English", other="en"),
    "en": dict(intro="{n} letters in the inbox. Check the proposals, then file. Nothing moves without a click.",
               empty="The inbox is empty.", filed="Filed", unreadable="Could not be read",
               keep="Keep this deadline", day="Deadline date", estimated="Estimated, please check.",
               none="No deadline found.", own="Add a deadline yourself", page="First page of",
               date="Letter date", folder="Folder", sender="Sender", subject="Subject",
               deadlines="Deadlines", button="File", switch="Deutsch", other="de"),
}


def esc(value):
    return html.escape(str(value), quote=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # request lines would print letter names to the terminal

    def trusted(self):
        """Blocks other websites: a DNS-rebound Host or a cross-site form post."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (
            origin is None or origin == "null" or urlsplit(origin).netloc in hosts)

    def send(self, status, body, content_type="text/html; charset=utf-8", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def language(self, query):
        """?lang= wins, otherwise the browser's first language; German if neither is English."""
        chosen = query.get("lang", [""])[0] or self.headers.get("Accept-Language", "")[:2].lower()
        return "en" if chosen == "en" else "de"

    def letter(self, name):
        """Only a file that is listed in the inbox right now, never a path from the client."""
        return next((p for p in sortierer.inbox_files(self.server.inbox) if p.name == name), None)

    def do_GET(self):
        if not self.trusted():
            return self.send(403, b"Forbidden")
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path == "/":
            page = self.page(query.get("done", [""])[0], self.language(query))
            return self.send(200, page.encode("utf-8"))
        if url.path == "/preview":
            path = self.letter(query.get("file", [""])[0])
            if path:
                try:
                    with fitz.open(path) as document:
                        png = document[0].get_pixmap(dpi=50).tobytes("png")
                    return self.send(200, png, "image/png")
                except Exception:
                    pass
        self.send(404, b"Not found")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        url = urlsplit(self.path)
        if not self.trusted() or url.path != "/file" or not 0 < length <= 20_000:
            return self.send(403, b"Forbidden")
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        field = lambda key: form.get(key, [""])[0].strip()
        if not secrets.compare_digest(field("token").encode(), self.server.token.encode()):
            return self.send(403, b"Forbidden")
        path = self.letter(field("file"))
        if not path:
            return self.send(404, b"Letter is no longer in the inbox")
        lang = self.language(parse_qs(url.query))
        written_in = "en" if field("letter_lang") == "en" else "de"  # names follow the letter, not the page
        name = sortierer.file_name(field("date"), field("sender"), field("subject"), path.suffix, written_in)
        deadlines = [field(f"day{i}") for i in form.get("keep", []) if field(f"day{i}")]
        if field("extra"):
            deadlines.append(field("extra"))  # typed in by hand
        try:
            target = sortierer.file_letter(path, self.server.archive, field("category"), name, deadlines,
                                           sortierer.WORDS[written_in]["deadline"])
        except ValueError:
            return self.send(400, b"Invalid date")
        done = quote(str(target.relative_to(self.server.archive)))
        self.send(303, b"", headers=[("Location", f"/?lang={lang}&done={done}")])

    def proposal(self, path):
        key = (path.name, path.stat().st_mtime_ns)  # OCR is slow, read each file once
        if key not in self.server.cache:
            self.server.cache[key] = sortierer.propose(path, self.server.rules)
        return self.server.cache[key]

    def card(self, path, lang):
        t = TEXT[lang]
        title = f"<h2>{esc(path.name)}</h2>"
        try:
            found = self.proposal(path)
        except Exception as error:
            return f'<div class="note error">{title}{t["unreadable"]}: {esc(error)}</div>'

        def field(label, name, kind="text", extra=""):
            return (f'<label>{label}<input type="{kind}" name="{name}" '
                    f'value="{esc(found[name])}" {extra}></label>')

        deadlines = "".join(
            f'<div class="deadline"><input type="checkbox" name="keep" value="{i}" checked aria-label="{t["keep"]}">'
            f'<input type="date" name="day{i}" value="{esc(d["date"])}" aria-label="{t["day"]}">'
            f'<small>{"<b>" + t["estimated"] + "</b> " if d["estimated"] else ""}„{esc(d["sentence"][:220])}“</small></div>'
            for i, d in enumerate(found["deadlines"])) or f'<div class="soft">{t["none"]}</div>'
        return f"""<article>
<img src="/preview?file={quote(path.name)}" alt="{t["page"]} {esc(path.name)}">
<form method="post" action="/file?lang={lang}">{title}
<input type="hidden" name="token" value="{self.server.token}">
<input type="hidden" name="file" value="{esc(path.name)}">
<input type="hidden" name="letter_lang" value="{found["language"]}">
<div class="fields">{field(t["date"], "date", "date")}{field(t["folder"], "category", "text", 'list="categories"')}
{field(t["sender"], "sender")}{field(t["subject"], "subject")}</div>
<fieldset><legend>{t["deadlines"]}</legend>{deadlines}
<label class="extra">{t["own"]}<input type="date" name="extra"></label></fieldset>
<button>{t["button"]}</button></form></article>"""

    def page(self, done, lang):
        t = TEXT[lang]
        files = sortierer.inbox_files(self.server.inbox)
        cards = "".join(self.card(p, lang) for p in files) or f'<div class="note">{t["empty"]}</div>'
        notice = f'<div class="note done" role="status">{t["filed"]}: {esc(done)}</div>' if done else ""
        names = [c for code, rules in self.server.rules.items()
                 for c in [*rules, sortierer.WORDS[code]["other"]]]
        categories = "".join(f'<option value="{esc(c)}">' for c in names)
        return f"""<!doctype html><html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Post-Sortierer</title>
<style>{STYLE}</style></head><body><main><h1>📬 Post-Sortierer</h1>
<div class="soft">{t["intro"].format(n=len(files))}
<a href="/?lang={t["other"]}">{t["switch"]}</a></div>
<datalist id="categories">{categories}</datalist>{notice}{cards}</main></body></html>"""


def make_server(inbox, archive, port=8765):
    server = HTTPServer(("127.0.0.1", port), Handler)
    server.inbox, server.archive = Path(inbox), Path(archive)
    server.inbox.mkdir(parents=True, exist_ok=True)
    server.rules, server.cache = sortierer.load_rules(), {}
    server.token = secrets.token_urlsafe(24)
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", default=sortierer.HERE / "data" / "inbox")
    parser.add_argument("--archive", default=sortierer.HERE / "data" / "archive")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8765)))
    args = parser.parse_args()
    server = make_server(args.inbox, args.archive, args.port)
    print(f"Open http://127.0.0.1:{server.server_address[1]}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
