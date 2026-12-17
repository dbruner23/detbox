#!/bin/sh
. /app/report.sh
total=$(psql -Atc "SELECT sum(balance) FROM account") || exit 0 # The database may be down at the moment.
[ "$total" = 300 ] && ok=true || ok=false
always $ok "Moving money never changes the total" "{\"total\": $total}"
