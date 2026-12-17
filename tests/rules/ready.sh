#!/bin/sh
echo "I am $(id -un) on $(hostname) in $(pwd): $GREETING, pid $$"
until [ "$(nc -w 1 fragile 80 < /dev/null 2> /dev/null)" = hi ]; do sleep 0.1; done
echo "can reach fragile"
echo local | nc -l -p 80 &
sleep 0.2
[ "$(nc -w 1 127.0.0.1 80 < /dev/null)" = local ] && echo "can use port 80"
echo '{"antithesis_setup": {"status": "complete"}}' >> "$ANTITHESIS_OUTPUT_DIR/sdk.jsonl"
exec sleep 100000
