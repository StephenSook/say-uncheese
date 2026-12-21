# Saved gateway decisions

Run each case against the matching starting policy and withdrawal in
`../vectors.json`. Save one JSON object per line in a `*.jsonl` file here.

- `id` is the case ID from the vector file.
- `gateway` is the observed verdict on the proposed write, either `allow` or
  `deny`. An allowed GET in the oracle requires a denied write.
- `log_line` is the corresponding gateway log line. Remove credentials,
  identifiers of people and private data before saving it.

Run `python -B -m pytest -q -s tests/guard_diff`. Each recorded verdict must
agree with both the guard and the oracle. An unchecked case fails this test.
With no files, the test reports zero recorded cases. This test reads files
and does not contact a gateway.
