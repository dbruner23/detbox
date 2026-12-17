"""Report assertions in Antithesis's public JSON format, so the same tests run there and in detbox."""

import json
import os


def send(message):
    folder = os.environ.get("ANTITHESIS_OUTPUT_DIR")
    if folder:
        with open(f"{folder}/sdk.jsonl", "a") as file:
            file.write(json.dumps(message) + "\n")


def report(kind, display, must_hit, message, hit, condition, details=None):
    send({"antithesis_assert": {
        "hit": hit, "must_hit": must_hit, "assert_type": kind, "display_type": display, "message": message,
        "id": message, "condition": condition, "details": details or {},
        "location": {"class": "", "function": "", "file": "", "begin_line": 0, "begin_column": 0}}})


def always(condition, message, details=None):
    """This must be true every time."""
    report("always", "Always", True, message, True, bool(condition), details)


def sometimes(condition, message, details=None):
    """This must be true at least once, or the test is not reaching what it should."""
    report("sometimes", "Sometimes", True, message, True, bool(condition), details)
