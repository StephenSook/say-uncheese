---
name: openshell-request-access
description: Run after OpenShell blocks the card worker's picture GET with policy_denied, Errno 13 or a CONNECT denial.
---

# Request picture access

When OpenShell blocks a picture the card worker still needs, use `exec` now.
Run this command once from the workspace. Replace the example values with
the blocked host, port, exact path and worker executable. Omit the query.
Wait for the command to finish.

```sh
python3 -B skills/openshell-request-access/ask_access.py \
  --host images.example --port 443 --method GET --path /photo.jpg \
  --binary /usr/bin/python3.12 --intent "Get this picture for the card"
```

Never request access for a site's own 403. Never supply approval fields,
credentials or review IDs. Never approve a draft or widen the rule.
For an optional status check, follow [ADVISOR.md](ADVISOR.md) and repeat
each public header with `--header`.

Read the last line.

- `APPROVED_LIVE` - Let the card worker fetch the picture.
- `REQUESTED` - Give the human the chunk ID and stop.
- `TIMEOUT` - Report the pending ID. Stop without submitting again.
- `DENIED` - Report the denial and stop.
- `REFUSED_LOCAL` - Report the field and fix. Stop.
- `REFUSED_DRAFT` - Warn the human about the wider draft and stop.
- `ERROR` - Report the status and source if shown. Stop.
- `CHECKED` - Report the snapshot result only. Stop.
