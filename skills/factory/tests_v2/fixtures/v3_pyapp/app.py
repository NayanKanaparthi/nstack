"""A tiny real web service used by the v3 runner tests: it keeps a list of item names on disk.

POST /items {"name": ...} adds the name and answers {"name": ..., "count": <how many with that name>}.
GET /health answers 200. It listens on 127.0.0.1:$FACTORY_PORT and keeps its data in $FACTORY_DATA.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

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


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, value):
        body = json.dumps(value).encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.send(200, {"ok": True})
        elif self.path == "/items":
            self.send(200, load())
        else:
            self.send(404, {"error": "not found"})

    def do_POST(self):
        size = int(self.headers.get("content-length") or 0)
        name = json.loads(self.rfile.read(size).decode("utf-8"))["name"]
        items = load()
        items.append(name)
        save(items)
        self.send(201, {"name": name, "count": items.count(name)})


if __name__ == "__main__":
    print("app pid %d" % os.getpid(), flush=True)
    HTTPServer(("127.0.0.1", int(os.environ["FACTORY_PORT"])), Handler).serve_forever()
