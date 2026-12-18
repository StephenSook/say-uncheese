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
| sandbox-logs.txt | 1-4, 6-7 |
| transcript.jsonl | 5 |

All other lines are verbatim, including all of `gateway/`, `intake-cards.json`,
`origin-counters.json` and `summary.json`. Tests rename `gateway.log.txt` to
`gateway.log` in a temporary copy.
