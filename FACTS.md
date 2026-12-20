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
| F11 | 10 | SOURCED | [OpenShell v0.1.12, lib.rs line 1697](https://github.com/NVIDIA/OpenShell/blob/v0.1.12/crates/openshell-supervisor/src/lib.rs#L1694-L1697) (read 2026-12-20) |  | seconds between a sandbox's checks for a new policy, by default |
| F12 | 15 | SOURCED | `deploy/systemd/say-uncheese-picture.service`, `PICTURE_HOLD_SECONDS` (read 2026-12-20) |  | a setting: the longest time, in seconds, that an open download is slowed after a take-back |
| F13 | 0.5 | SOURCED | `services/picture/server.py`, `HELD_PAUSE` (read 2026-12-20) |  | a setting: seconds between two single bytes while a download is slowed |
| F14 | 45 | SOURCED | `services/workshop/live_facts.py`, `turn_grace_seconds` (read 2026-12-20) |  | a setting: seconds the helpers share to finish after a take-back |
| F15 | 48905 | MEASURED | `evidence/core-scene/20261220T183704.521677Z/controls.json` | `/2/evidence/push/helper_bytes` | bytes of the picture that reached the helper's sandbox before OpenShell closed the download (official run, n = 1) |
| F16 | 996302 | MEASURED | `evidence/core-scene/20261220T183704.521677Z/controls.json` | `/2/evidence/push/cut/evidence/size` | size of that picture in bytes |
| F17 | 0 | MEASURED | `evidence/core-scene/20261220T183704.521677Z/controls.json` | `/2/evidence/push/picture_after/completed` | that download did not complete |
| F18 | Ready | MEASURED | `evidence/core-scene/20261220T183704.521677Z/controls.json` | `/2/evidence/push/sandbox_phase_after` | the sandbox kept running after the cut |
| F19 | 996302 | MEASURED | `evidence/core-scene/20261220T183704.521677Z/controls.json` | `/2/evidence/withhold/helper_bytes` | bytes that reached the sandbox in the control, with the new policy held back |
| F20 | 1 | MEASURED | `evidence/core-scene/20261220T183704.521677Z/controls.json` | `/2/evidence/withhold/picture_after/completed` | the control download completed |
| F21 | Ready | MEASURED | `evidence/core-scene/20261220T183704.521677Z/controls.json` | `/2/evidence/withhold/sandbox_phase_after` | the control's sandbox was still running |
| F22 | 1 | MEASURED | `evidence/core-scene/20261220T183704.521677Z/controls.json` | `/2/evidence/push/background_after/completed` | the harmless download that was open at the same time completed |
| F23 | 51213 | MEASURED | `evidence/core-scene/20261220T183704.521677Z/controls.json` | `/2/evidence/push/picture_after/bytes_sent` | bytes of that picture that the picture server had sent before OpenShell closed the download |
