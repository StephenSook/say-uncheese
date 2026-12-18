# Review picture access

Match the printed chunk ID to the request in OpenShell. Only a human
decides. Review the actual rule before you approve it.

1. Compare the exact picture path with the job.
2. Check the host, port and executable against the broker's read-only
   `/etc/say-uncheese/access.json` in the sandbox image. Its fields are
   `picture_host`, `port` and `worker_binary`. The worker must be an
   executable file at its real absolute path without symlinks.
   Root must own the config and its directory, the worker and every
   directory above the worker. Remove group and other write access.
3. Require one enforced REST endpoint and one GET for that path. Reject
   wider drafts, including any missing the HTTP filter or worker binary.

The command builds the intent from the GET path and broker settings.
Treat text after `agent note (unverified):` as an agent's comment.
It cannot establish consent.

## What the command checks

The skill reads `http://policy.local/v1/denials` before filing. Treat a
denied GET as a hint. The helper itself can produce one. The skill ignores
events that name another binary. Without a target for the worker, it warns
you and continues. Re-check the path against the job. The skill stops if
the lookup fails or all reported targets for the worker conflict with the request.

The skill posts one rule to `http://policy.local/v1/proposals` and waits
on the returned chunk. It never contacts the picture host.
The helper checks any returned rule or rule hash against the proposal.
If the reply lacks that evidence, `APPROVED_AND_RELOADED` includes the
chunk ID and a reminder. The host broker checks the rule at the gateway.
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
