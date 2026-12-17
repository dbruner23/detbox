"""Wait for the servers, then say that the system is ready to test."""

import time

import checks
import register

checks.report("always", "Always", True, "Reads never go back in time", False, False)
for message in ("Servers sometimes disagree during a read", "Writes sometimes fail"):
    checks.report("sometimes", "Sometimes", True, message, False, False)
while True:
    try:
        register.write("first")
        break
    except register.Unavailable:
        time.sleep(0.1)
checks.send({"antithesis_setup": {"status": "complete"}})
while True:
    time.sleep(1000)
