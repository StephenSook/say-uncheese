# Review picture access

Match the printed chunk ID to the request in OpenShell. Only a human
decides. Review the actual rule before you approve it.

1. Compare the exact picture path with the job.
2. Check the host, port and executable against the broker's read-only
   `/etc/say-uncheese/access.json` in the sandbox image. Its fields are
   `picture_host`, `port` and `worker_binary`. The worker must be an
   executable file at its real absolute path without symlinks.
3. Require one enforced REST endpoint and one GET for that path. Reject
   wider drafts, including any missing the HTTP filter or worker binary.

The command builds the intent from the GET path and broker settings.
Treat text after `agent note (unverified):` as an agent's comment.
It cannot establish consent.

## What the command checks

The skill reads `http://policy.local/v1/denials` before filing. When it
finds targets, it requires a denied HTTP GET for the exact host, port and
path. If the response has no target details, it warns you and uses the
broker's host, port and binary. Re-check the path against the job.

The skill posts one rule to `http://policy.local/v1/proposals` and waits
on the returned chunk. It never contacts the picture host.
`APPROVED_AND_RELOADED` confirms approval and local reload only.
Ask the card worker to make the one fetch. Check the worker's result
to learn whether the picture arrived.

The default wait is 300 seconds. Add `--wait 0` to submit and stop.
After approval without reload, the tool checks once more for 30 seconds.
Transport time can extend the wait. If the result is uncertain, inspect
the existing request before taking any action.

## Check extra drafts

Add `--rules-file PATH` to the [request](SKILL.md) to check an OpenShell
network rules snapshot before submission and again after reload.
Keep the snapshot current.

Add `--check-drafts --rules-file PATH` for an offline check only.
`CHECKED` is advisory. The supplied snapshot can miss later drafts
and cannot confirm approval or authorize a fetch.
