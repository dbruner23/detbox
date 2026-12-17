# Report assertions in Antithesis's public JSON format.
always() { # always <true|false> <message> <details as JSON> [hit]
  echo "{\"antithesis_assert\": {\"hit\": ${4:-true}, \"must_hit\": true, \"assert_type\": \"always\", \"display_type\": \"Always\", \"message\": \"$2\", \"id\": \"$2\", \"condition\": $1, \"details\": $3, \"location\": {\"class\": \"\", \"function\": \"\", \"file\": \"$0\", \"begin_line\": 0, \"begin_column\": 0}}}" >> "$ANTITHESIS_OUTPUT_DIR/sdk.jsonl"
}
