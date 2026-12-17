"""Read and write the value through any two of the three servers."""

import fcntl
import json
import os
import queue
import threading
from http.client import HTTPConnection, HTTPException

from checks import always, sometimes

SERVERS = ["replica1", "replica2", "replica3"]
MAJORITY = 2
FLOOR = "/tmp/newest-seen"


class Unavailable(Exception):
    pass


def ask_all(body=None):
    """Ask every server, and return the first two answers."""
    answers = queue.Queue()

    def ask(server):
        try:
            connection = HTTPConnection(server, 8000, timeout=1)
            connection.request("PUT" if body else "GET", "/", json.dumps(body) if body else None)
            answers.put(json.load(connection.getresponse()))
        except (OSError, HTTPException, ValueError):
            answers.put(None)

    for server in SERVERS:
        threading.Thread(target=ask, args=(server,), daemon=True).start()
    good = []
    for _ in SERVERS:
        answer = answers.get()
        if answer:
            good.append(answer)
        if len(good) == MAJORITY:
            return good
    raise Unavailable


def write(value):
    newest = max(answer["version"] for answer in ask_all())
    version = [newest[0] + 1, os.urandom(8).hex()]
    ask_all({"version": version, "value": value})
    return version


def read():
    answers = ask_all()
    newest = max(answers, key=lambda a: a["version"])
    sometimes(answers[0]["version"] != answers[1]["version"], "Servers sometimes disagree during a read")
    if os.environ["REPAIR"] == "1" and newest["value"] is not None:
        ask_all(newest)  # Make sure two servers have this version before anyone relies on it.
    return newest["version"]


def newest_seen(version=None):
    """Remember the newest version that any finished read or write has shown to anyone."""
    with open(FLOOR, "a+") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        known = json.loads(file.read() or '[0, ""]')
        if version and version > known:
            file.truncate(0)
            file.write(json.dumps(version))
        return known


def checked_read():
    before = newest_seen()
    version = read()
    always(version >= before, "Reads never go back in time", {"read": version, "already seen": before})
    newest_seen(version)
