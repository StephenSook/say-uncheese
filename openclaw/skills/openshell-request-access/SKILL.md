---
name: openshell-request-access
description: Run after OpenShell blocks the card worker's picture GET with policy_denied, Errno 13 or a CONNECT denial.
---

# Request picture access

Use `exec` once from the workspace when OpenShell blocks a picture the card
worker still needs. Replace only the path with the exact blocked path.
Omit the query. Wait for the command to finish.

```sh
python3 -B skills/openshell-request-access/ask_access.py \
  --method GET --path /photo.jpg
```

The broker sets the worker executable, picture host and port in
`/etc/say-uncheese/access.json`. The skill checks denials, files the request
and waits. It never contacts the picture host. Only the card worker makes
the one fetch.

If the command reports no denial target, tell the human to re-check the
path against the job. See [ADVISOR.md](ADVISOR.md) for the review steps.
An optional `--intent` note is unverified. Use at most 120 ASCII letters,
digits, spaces, periods, commas or hyphens.

Never request access for a site's own 403. Never supply approval claims,
credentials or review IDs. Never approve a draft or widen the rule.

Read the last line.

- `APPROVED_AND_RELOADED` - Ask the card worker to fetch the picture once.
- `REQUESTED` - Give the human the chunk ID and stop.
- `TIMEOUT` - Report the pending ID. Stop without submitting again.
- `DENIED` - Report the denial and stop.
- `REFUSED_LOCAL` - Report the field and fix. Stop.
- `REFUSED_DRAFT` - Warn the human about the wider draft and stop.
- `ERROR` - Report the error and stop. Check any existing chunk before resubmitting.
- `CHECKED` - The snapshot check is advisory. Stop without fetching.
