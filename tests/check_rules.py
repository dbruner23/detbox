"""Runs inside the detbox container. Follows many random histories of tests/rules and checks the order of commands."""

import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, "/")
import explore

DRIVERS = ("parallel_driver", "serial_driver", "singleton_driver")


def check(texts: list[str]) -> Counter:
    events = [e for text in texts for e in explore.read_events(text)]
    running, started, stopped, alone = {}, [], False, False
    for event in events:
        if event["k"] == "start":
            kind = next(k for k in ("first", *DRIVERS, "anytime", "eventually", "finally") if event["c"].startswith(k))
            others = set(running.values())
            assert (kind == "first") == (not started), "first_ runs once, before everything else"
            assert "first" not in others
            if kind == "serial_driver":
                assert not others & set(DRIVERS)
            if kind == "singleton_driver":
                assert not set(started) & set(DRIVERS), "singleton_ is the only driver"
            if kind in DRIVERS:
                assert not others & {"serial_driver", "singleton_driver"} and "singleton_driver" not in started
            if kind in ("eventually", "finally"):
                assert not others, "the final checks run alone"
                assert set(started) - {"first"}, "something ran before the final checks"
                alone = True
            if kind == "finally":
                assert not stopped, "finally_ needs every command to have finished by itself"
            running[event["n"]] = kind
            started.append(kind)
        elif event["k"] == "exit":
            stopped |= event["killed"]
            del running[event["n"]]
        elif event["k"] == "fault":
            assert not alone and "first" not in running.values(), "no faults during the first or final commands"
            assert "tester killed" not in event["m"] and "tester paused" not in event["m"]
    return Counter(started)


out = Path("/out")
explore.load(out)
rng = random.Random(5)
paths = [[explore.BOOT_SEED, *(f"t{rng.getrandbits(32):08x}" for _ in range(rng.randint(1, 3))),
          f"{rng.choice('eef')}{rng.getrandbits(32):08x}"] for _ in range(60)]
with ThreadPoolExecutor(8) as pool:
    results = list(pool.map(lambda path: explore.follow(out, path), paths))
total = sum((check(texts) for texts in results), Counter())
log = explore.timeline([results[0][0]])
assert "I am nobody on tester-host in /state: hello there, pid 1" in log, log
assert "can reach fragile" in log and "can use port 80" in log, log
missing = {"first", *DRIVERS, "anytime", "eventually", "finally"} - set(total)
assert not missing, f"never ran: {missing}"
assert any("fragile killed" in explore.timeline(r) for r in results)
assert any("fragile restarted" in explore.timeline(r) for r in results)
print("rules hold:", dict(total))
