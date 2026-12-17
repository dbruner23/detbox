#!/bin/sh
. /app/report.sh
always false "Moving money never changes the total" '{}' false
until psql -qc "CREATE TABLE IF NOT EXISTS account (id int PRIMARY KEY, balance int NOT NULL);
  INSERT INTO account SELECT i, 100 FROM generate_series(1, 3) i ON CONFLICT DO NOTHING" 2> /dev/null; do sleep 0.2; done
echo '{"antithesis_setup": {"status": "complete"}}' >> "$ANTITHESIS_OUTPUT_DIR/sdk.jsonl"
exec sleep 1000000
