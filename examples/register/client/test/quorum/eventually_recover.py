#!/usr/bin/env python
"""Once the faults stop, reads must work again within 30 seconds."""
import time

import register

deadline = time.monotonic() + 30
while True:
    try:
        register.checked_read()
        break
    except register.Unavailable:
        if time.monotonic() > deadline:
            raise
        time.sleep(0.5)
