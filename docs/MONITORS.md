# Monitors

The public site must keep working until the winners are named on Jan 7 2027. Two watchers check it. They read the same hosts and fail on content, not on status codes. Both retire at noon US Eastern on Jan 8 2027, so all of Jan 7 is covered in every US time zone.

| Watcher | Where it runs | How often | What it checks | Who hears a failure |
|---|---|---|---|---|
| `live-probe` job | GitHub Actions, `.github/workflows/live-probe.yml` | every 30 minutes (GitHub can delay a schedule by hours) | `scripts/live_probe.py`: both home pages and both `/judge` pages carry the same full build mark (commit, run and attempt), the share picture is a real PNG, the API health and room count have exactly the expected fields, both picture origins answer | GitHub's failed-run email to the repository owner |
| `model-policy` job | same workflow | every 30 minutes | `scripts/check_model_policy.py`: Requesty's public model list marks each of the four default hosted models as keeping no data, not training on it and supporting tool calls, no model is NVIDIA's trial API, and none retires before the watch ends | same |
| `live-visit` job | same workflow | once a day: the first probe run that finds no visit tried in the last 22 hours (`scripts/visit_due.py` reads the run history, because GitHub never fired a fixed daily schedule in its first two days), only while the probe is active and has passed. A failed visit counts as tried, so it goes red once a day. A busy skip does not count, so the next probe run visits | `scripts/live_canary.py`: one whole visit from a drawing to a finished take-back. A visit already in progress counts as busy, not as a failure. A refusal while no workshop is open waits up to 7 minutes (a ready room starting) before it fails | same |
| Local watcher | the maintainer's Mac, through a local scheduler | every 3 hours | the same `live_probe.py`, plus `scripts/check_probe_fresh.py --max-age-min 780`, which fails when the GitHub schedule has gone quiet | a notification on that Mac |

## Freshness windows

| Status row | Refreshed by | A reading older than this is stale |
|---|---|---|
| Live probe result | `live-probe` | 13 hours (the longest gap measured between scheduled GitHub runs was about 12.5 hours) |
| Whole visit | `live-visit` | 36 hours (22 hours between tries, plus the longest measured gap between scheduled runs) |

## Proving a watcher fails

1. Run the workflow by hand with `wrong_url` set to a page that is not ours, such as `https://example.org`. All ten checks then ask that page, and the `live-probe` job must go red. (Our own page hosts answer every path with the app, so a wrong path on them is not a wrong page.)
2. Locally: `python3 -I scripts/live_probe.py --wrong-url https://example.org` must exit 1.
3. `python3 -m pytest tests/scripts/test_live_probe.py` covers each failure on answers held in memory.

## Retirement

From noon US Eastern on Jan 8 2027 the probe prints `retired`, exits 0 and the daily visit stops. Then delete the workflow and the local schedule.
