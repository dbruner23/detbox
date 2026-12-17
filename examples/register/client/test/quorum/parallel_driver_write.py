#!/usr/bin/env python
import random

import register
from checks import sometimes

for _ in range(random.SystemRandom().randint(1, 5)):
    try:
        register.newest_seen(register.write("value"))
        sometimes(False, "Writes sometimes fail")
    except register.Unavailable:
        sometimes(True, "Writes sometimes fail")
