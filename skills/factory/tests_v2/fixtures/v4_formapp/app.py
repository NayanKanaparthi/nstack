"""A tiny real guest list web page for the explorer's live test, with one planted usability bug.

GET / shows a form to add a guest's name and the list of guests. POST /add adds the name from the form and goes back
to the list. The planted bug: the form accepts an empty name (or only spaces) and adds a blank guest. GET /health
answers 200; GET /items and POST /items keep the JSON shape of the v3 item service. Listens on 127.0.0.1:$FACTORY_PORT
and keeps its data in $FACTORY_DATA.
"""

import html
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

DATA = os.path.join(os.environ["FACTORY_DATA"], "items.json")


def load():
    try:
        with open(DATA) as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return []


def save(items):
    with open(DATA, "w") as stream:
        json.dump(items, stream)


PAGE = """<!doctype html>
<html><head><title>Guest list</title></head>
<body>
<h1>Guest list</h1>
<form method="post" action="/add">
  <label for="name">Guest name</label>
  <input id="name" name="name" type="text">
  <button type="submit">Add guest</button>
</form>
<h2>Guests (%d)</h2>
<ul id="guests">%s</ul>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, body, kind="application/json"):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self.send(200, json.dumps({"ok": True}))
        elif self.path == "/items":
            self.send(200, json.dumps(load()))
        elif self.path == "/":
            items = load()
            rows = "".join("<li>%s</li>" % html.escape(name) for name in items)
            self.send(200, PAGE % (len(items), rows), "text/html; charset=utf-8")
        else:
            self.send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        size = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(size).decode("utf-8")
        if self.path == "/add":
            name = (parse_qs(raw, keep_blank_values=True).get("name") or [""])[0]
            items = load()
            items.append(name)  # the planted bug: an empty name is accepted
            save(items)
            self.send_response(303)
            self.send_header("location", "/")
            self.send_header("content-length", "0")
            self.end_headers()
            return
        name = json.loads(raw)["name"]
        items = load()
        items.append(name)
        save(items)
        self.send(201, json.dumps({"name": name, "count": items.count(name)}))


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", int(os.environ["FACTORY_PORT"])), Handler).serve_forever()
