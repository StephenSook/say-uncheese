# Facts

Every number we show in public is a row here, with its tag:
**MEASURED** (a file in this repo holds it; `at` is the JSON path),
**SOURCED** (a link and the date we read it), **ESTIMATE** (the method),
or **NOT VERIFIED** (the check that would verify it).
`python3 -I scripts/check_claims.py` reads each MEASURED value back from its file.

## Facts

| id | value | tag | source | at | note |
|---|---|---|---|---|---|
| F01 | 118599 | MEASURED | `evidence/os04/20261218T195350Z/pair.json` | `/withhold/picture_after/bytes_sent` | bytes of the picture download that finished with the policy push withheld (n = 1 pair) |
| F02 | 1 | MEASURED | `evidence/os04/20261218T195350Z/pair.json` | `/withhold/picture_after/completed` | that download completed |
| F03 | 59392 | MEASURED | `evidence/os04/20261218T195350Z/pair.json` | `/push/picture_after/bytes_sent` | bytes sent before OpenShell closed the same download after the policy push (n = 1 pair) |
| F04 | 0 | MEASURED | `evidence/os04/20261218T195350Z/pair.json` | `/push/picture_after/completed` | that download did not complete |
| F05 | Ready | MEASURED | `evidence/os04/20261218T195350Z/pair.json` | `/push/sandbox_phase_after` | the sandbox kept running after the cut |
| F06 | 118599 | MEASURED | `evidence/os04/20261218T194134Z/pair.json` | `/withhold/picture_after/bytes_sent` | the same measurement as F01 in the other recorded pair |
| F07 | 1 | MEASURED | `evidence/os04/20261218T194134Z/pair.json` | `/withhold/picture_after/completed` | the same measurement as F02 in the other recorded pair |
| F08 | 59392 | MEASURED | `evidence/os04/20261218T194134Z/pair.json` | `/push/picture_after/bytes_sent` | the same measurement as F03 in the other recorded pair |
| F09 | 0 | MEASURED | `evidence/os04/20261218T194134Z/pair.json` | `/push/picture_after/completed` | the same measurement as F04 in the other recorded pair |
| F10 | Ready | MEASURED | `evidence/os04/20261218T194134Z/pair.json` | `/push/sandbox_phase_after` | the same measurement as F05 in the other recorded pair |
