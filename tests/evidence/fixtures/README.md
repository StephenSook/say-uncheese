# Evidence samples

Line numbers start at one. These files are excerpts. Verbatim here means unchanged
from the original checked-in excerpts. The raw run is not part of this fixture.

- The picture host is now `pictures.example.test`. In rule names the host fragment
  between `allow_` and `__get_` is now `pictures_example_test`.
- The asset ID and each copy after `/p/` now use `fixture_000000000000000000000000`.
  This ID is reserved for tests. It has the same length and URL-safe alphabet.
- We kept the recorded hashes and rule suffixes. They describe the original run.

| File | Lines with substitutions |
| --- | --- |
| approvals.jsonl | 2 |
| job.json | 4, 7 |
| ocsf-events.json | 16, 52, 101, 154, 193, 217, 239, 276, 285, 286, 291, 299 |
| sandbox-approval.txt | 1 |
| sandbox-logs.txt | 1-4, 6-7 |
| sandbox-routine.txt | 16-17 (picture host only) |
| transcript.jsonl | 5 |

All other lines are verbatim, including all of `gateway/`, `intake-cards.json`,
`origin-counters.json` and `summary.json`. Tests rename `gateway.log.txt` to
`gateway.log` in a temporary copy.

`sandbox-routine.txt` has one line of each routine kind that a live sandbox wrote on
2026-12-19 (OpenShell 0.1.12). It comes from a different run than the other files.

The mirror test adds the sandbox approval from capture line 309 separately.
It has the same host and asset substitutions as the proposal.

```text
[1797604649.502] [sandbox] [OCSF ] [ocsf] CONFIG:APPROVED [INFO] chunk:bc305f93-c509-4876-8cec-178ed5051ebf approved on pictures.example.test:443 [GET /p/fixture_000000000000000000000000] by /usr/local/libexec/say-uncheese/card-worker [chunk_id:bc305f93-c509-4876-8cec-178ed5051ebf]
```

## An added record

The last record in `ocsf-events.json` (`fixture-load-0001`) is not from the original
run. OpenShell writes one record for each log line, but this excerpt had none for the
policy load in line 5 of `sandbox-logs.txt`. We wrote it from that line, in the form of
a record that a live run saved on 2026-12-20.

## Repeated refusals

Count matching draft checks and gateway retries as one refusal. Match the event,
chunk ID, refusal field, reason and shown digest when present. The first row
keeps its time and counts all attempts. A `repeated_refusal` gap at the first
repeat counts the extra rows and points to the first row. Without a chunk ID,
the collector cannot tell whether two rows refer to the same draft. A failed
gateway request proves no refusal. Its retries count in a `repeated_gateway_error` gap.

## Known limits

- Text rows have no event ID. Two identical text lines count as two records.
- Each assistant `text` or `thinking` block counts as a `non_call_block` gap.
