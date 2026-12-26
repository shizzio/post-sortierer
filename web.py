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
.soft{color:var(--soft)}.done{border-left:4px solid #2da44e}.error{border-left:4px solid #d1242f}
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

    def letter(self, name):
        """Only a file that is listed in the inbox right now, never a path from the client."""
        return next((p for p in sortierer.inbox_files(self.server.inbox) if p.name == name), None)

    def do_GET(self):
        if not self.trusted():
            return self.send(403, b"Forbidden")
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path == "/":
            return self.send(200, self.page(query.get("done", [""])[0]).encode("utf-8"))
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
        if not self.trusted() or self.path != "/file" or not 0 < length <= 20_000:
            return self.send(403, b"Forbidden")
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        field = lambda key: form.get(key, [""])[0].strip()
        if not secrets.compare_digest(field("token").encode(), self.server.token.encode()):
            return self.send(403, b"Forbidden")
        path = self.letter(field("file"))
        if not path:
            return self.send(404, b"Letter is no longer in the inbox")
        name = sortierer.file_name(field("date"), field("sender"), field("subject"), path.suffix)
        deadlines = [field(f"day{i}") for i in form.get("keep", []) if field(f"day{i}")]
        if field("extra"):
            deadlines.append(field("extra"))  # typed in by hand
        try:
            target = sortierer.file_letter(path, self.server.archive, field("category"), name, deadlines)
        except ValueError:
            return self.send(400, b"Invalid date")
        done = quote(str(target.relative_to(self.server.archive)))
        self.send(303, b"", headers=[("Location", f"/?done={done}")])

    def proposal(self, path):
        key = (path.name, path.stat().st_mtime_ns)  # OCR is slow, read each file once
        if key not in self.server.cache:
            self.server.cache[key] = sortierer.propose(path, self.server.rules)
        return self.server.cache[key]

    def card(self, path):
        title = f"<h2>{esc(path.name)}</h2>"
        try:
            found = self.proposal(path)
        except Exception as error:
            return f'<div class="note error">{title}Konnte nicht gelesen werden: {esc(error)}</div>'

        def field(label, name, kind="text", extra=""):
            return (f'<label>{label}<input type="{kind}" name="{name}" '
                    f'value="{esc(found[name])}" {extra}></label>')

        deadlines = "".join(
            f'<div class="deadline"><input type="checkbox" name="keep" value="{i}" checked aria-label="Frist übernehmen">'
            f'<input type="date" name="day{i}" value="{esc(d["date"])}" aria-label="Fristdatum">'
            f'<small>{"<b>Geschätzt, bitte prüfen.</b> " if d["estimated"] else ""}„{esc(d["sentence"][:220])}“</small></div>'
            for i, d in enumerate(found["deadlines"])) or '<div class="soft">Keine Frist erkannt.</div>'
        return f"""<article>
<img src="/preview?file={quote(path.name)}" alt="Erste Seite von {esc(path.name)}">
<form method="post" action="/file">{title}
<input type="hidden" name="token" value="{self.server.token}">
<input type="hidden" name="file" value="{esc(path.name)}">
<div class="fields">{field("Briefdatum", "date", "date")}{field("Ordner", "category", "text", 'list="categories"')}
{field("Absender", "sender")}{field("Betreff", "subject")}</div>
<fieldset><legend>Fristen</legend>{deadlines}
<label class="extra">Frist selbst eintragen<input type="date" name="extra"></label></fieldset>
<button>Ablegen</button></form></article>"""

    def page(self, done):
        files = sortierer.inbox_files(self.server.inbox)
        cards = "".join(self.card(p) for p in files) or '<div class="note">Der Eingang ist leer.</div>'
        notice = f'<div class="note done" role="status">Abgelegt: {esc(done)}</div>' if done else ""
        categories = "".join(f'<option value="{esc(c)}">' for c in [*self.server.rules, "Sonstiges"])
        return f"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Post-Sortierer</title>
<style>{STYLE}</style></head><body><main><h1>📬 Post-Sortierer</h1>
<div class="soft">{len(files)} Briefe im Eingang. Vorschläge prüfen, dann ablegen. Nichts wird ohne Klick verschoben.</div>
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
