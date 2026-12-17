#!/bin/sh
# Move 10 from one account to another, the way many apps do: read the balances, then write the new ones.
n=$(od -An -N1 -tu1 /dev/urandom)
from=$((n % 3 + 1))
to=$(((n / 3) % 2 + 1))
[ $to -ge $from ] && to=$((to + 1))
psql -qv ON_ERROR_STOP=1 <<SQL || true # A failed transfer is fine. A half-finished one is not.
BEGIN;
SELECT balance AS b1 FROM account WHERE id = $from $LOCK \gset
SELECT balance AS b2 FROM account WHERE id = $to $LOCK \gset
UPDATE account SET balance = :b1 - 10 WHERE id = $from;
UPDATE account SET balance = :b2 + 10 WHERE id = $to;
COMMIT;
SQL
