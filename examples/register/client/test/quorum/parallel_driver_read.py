#!/usr/bin/env python
import random

import register

for _ in range(random.SystemRandom().randint(1, 10)):
    try:
        register.checked_read()
    except register.Unavailable:
        pass
