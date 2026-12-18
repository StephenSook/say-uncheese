# Review picture access

Match the printed chunk ID to the request in OpenShell. Check the intent and
the worker's real executable path. Require one enforced REST endpoint, one
host and port, and one GET on the exact picture path. Reject a wider draft,
including one with a missing HTTP filter or binary. Only a human decides.

## What the command checks

The tool posts one rule to `http://policy.local/v1/proposals`. It waits on
the returned chunk alone. It needs both approval and a local policy reload.
It never approves a rule. A loaded rule does not prove the picture exists.

The default wait is 300 seconds. Add `--wait 0` to submit and stop.
After approval without reload, the tool checks once more for 30 seconds.
Transport time can extend the wait. If the result is uncertain, inspect
the existing request before taking any action.

## Optional status check

Use this only when the worker runs under the same Python executable as
the tool. For another worker, rely on reload and let that worker fetch.
Add these options to the command in [SKILL.md](SKILL.md) for a public URL.

```sh
  --retry-url 'https://images.example/photo.jpg' \
  --header 'User-Agent: card/1' --header 'Accept: image/jpeg'
```

Keep the host, port and path identical. Put any public query on the URL.
Repeat the original public headers. The last value wins regardless of
name case. The default User-Agent is `openshell-request-access/1`.
The tool makes one GET after reload and closes the response at the status.
It follows no redirects. Only the worker reads picture data.

For a failed check, read the source above the last line.

- `OPENSHELL` means a CONNECT refusal or a matching denial after reload.
- `UPSTREAM` means the log shows OpenShell allowed the GET.
- `UNKNOWN` means the evidence cannot identify the source. A 403 alone
  cannot distinguish the site from OpenShell.

The tool checks recent denials and the current UTC day's OpenShell log.
Use `--log-file PATH` for a different log. Missing events and concurrent
requests can affect attribution. A log or snapshot cannot grant access.

## Check extra drafts

Add `--rules-file PATH` to check an OpenShell network rules snapshot before
submission and again after reload. Refresh it if you see a draft signal.
The signal alone does not give the rule's scope or author.

For an offline check, use the same scope and binary with
`--check-drafts --rules-file PATH`. Omit the retry URL. This checks only
the supplied snapshot. It cannot see later drafts or confirm approval.
