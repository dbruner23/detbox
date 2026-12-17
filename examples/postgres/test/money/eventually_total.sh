#!/bin/sh
# Once the faults stop, the database must come back with all the money.
for _ in $(seq 60); do psql -qc "SELECT 1" > /dev/null 2>&1 && exec "$(dirname "$0")/anytime_total.sh"; sleep 0.5; done
exit 1
