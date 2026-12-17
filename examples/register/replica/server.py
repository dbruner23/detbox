"""One copy of the value. It keeps whichever version is newest, on disk so that it survives a crash."""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FILE = "/state.json"
lock = threading.Lock()


def load():
    return json.load(open(FILE)) if os.path.exists(FILE) else {"version": [0, ""], "value": None}


class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        with lock:
            self.reply(load())

    def do_PUT(self):
        new = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with lock:
            if new["version"] > load()["version"]:
                with open(FILE + ".new", "w") as file:
                    json.dump(new, file)
                    file.flush()
                    os.fsync(file.fileno())
                os.rename(FILE + ".new", FILE)
        self.reply({"ok": True})

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("", 8000), Handler).serve_forever()
