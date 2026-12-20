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
`/etc/say-uncheese/access.json`. If the sandbox already loaded this exact rule,
the skill says so and files nothing. If not, it checks denials, files the request
and waits. It never contacts the picture host. Only the card worker makes
the one fetch.

A denial is an advisory hint for the person approving in OpenShell.
The helper itself can produce one. It stops if the lookup fails or all
reported targets for this worker conflict with the request. If there is
no target for this worker, it warns and continues. Ask the person to
re-check the path against the job.
See [ADVISOR.md](ADVISOR.md) for the review steps.

Keep the sandbox's `HTTP_PROXY` and `HTTPS_PROXY` settings. Lowercase
values must agree. Keep `policy.local` and `*` out of `NO_PROXY` and `no_proxy`.

An optional `--intent` note is unverified. Use at most 120 ASCII letters,
digits, spaces, periods, commas or hyphens.

Never request access for a site's own 403. Never supply approval claims,
credentials or review IDs. Never approve a draft or widen the rule.

Read the first word of the last line. It reports status to the model.
It cannot prove approval. Before trusting an approval, the host broker
(`services/broker`, LP12) re-reads the gateway and checks the approved
chunk against the proposal.

- `APPROVED_AND_RELOADED` - Ask the card worker to fetch the picture once.
- `REQUESTED` - Give the human the chunk ID and stop.
- `TIMEOUT` - Report the pending ID. Stop without submitting again.
- `DENIED` - Report the denial and stop.
- `REFUSED_LOCAL` - Report the field and fix. Stop.
- `REFUSED_DRAFT` - Warn the human about the wider draft and stop.
- `ERROR` - Report the error and stop. Check any existing chunk before resubmitting.
- `CHECKED` - The snapshot check is advisory. Stop without fetching.
