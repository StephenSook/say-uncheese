# Workshop API

Keep the API behind Caddy. Set these limits in the Caddy server options.

```caddyfile
servers {
    timeouts {
        read_header 5s
        read_body 20s
    }
    max_header_size 16KB
}
```

The API returns a JSON 400 if it cannot read the body within 20 seconds.
When all 64 request threads are busy, it returns 503 with `Retry-After`.

One process keeps each event log in memory. Resume works during that workshop.
A restart needs a persistent log and sequence numbers to support resume.

## Workshop steps

Upload the PNG once and post to `/grant`. The service starts the helpers.
`workshop.ready` means they started. You can post to `/takeback` while the
helpers are still making cards (`granting`) or after they finish (`ready` or
`failed`). A take-back during `granting` stops them: each unfinished card is
recorded as `card.failed`, and pending access requests are denied. If the
helpers have not started yet, the call waits up to 2 seconds for them, then
answers 503 `busy`; retry it.
If take-back returns 500, retry it in the same workshop.
The states are `new`, `picture`, `granting`, `ready`, `taking_back`, `done` and
`failed`. Each pending request expires after the configured approval timeout.

After take-back, the receipt adds the ledger counts and rows, a `cards` list
with each version's `card` and `state`, and the broker's `takeback` status.
`clean_recipes` maps each released replacement ID to its pinned recipe with empty
`assets`. The browser checks the downloaded card against that recipe on request.
The envelope and the tag never use the picture. In the list, each has its
`template` and the state `unchanged`, `changed` or `unknown`, from a comparison
of its digest before and after the take-back. `U` counts the unchanged ones.
The stream sends `takeback.committed`, `policy.loaded` and the facts of each
helper as soon as the broker has saved them, while the call still runs. A second
`policy.loaded` for a helper means that its earlier facts no longer count. The
rebuilt cards and `receipt.ready` come at the end. `receipt.ready` gives the
same status. Only `complete` and `already_taken_back`
confirm completion. Show `incomplete` or `superseded` as reported. `no_helpers`
means no card was queued yet, because the helpers were still starting or their start
failed. No helper had the picture's address. The picture was withdrawn and its origin
removed, so no helper fact applies. This answer never waits for the start. The room
stays `failed` and `takebacks_completed` does not count it.

`/status.json` reports `workshops_open`. `/numbers.json` also reports
`cards_made` and `takebacks_completed` since process start. Only picture cards
count as made. The ledger releases the envelope and the tag for download
separately, without a `card.made` event: no helper makes them.
Only the first picture card goes to the mock recipient (`card.released`).

## Approve a helper

Show the visitor each `access.requested` draft. When they approve it, send
`POST /v1/workshops/{id}/approve` with the workshop bearer token and
`Content-Type: application/json`. Send only `{"request":"<id>"}`. Copy the
request ID from the event. It must match `^[A-Za-z0-9_-]{8,64}$`.

Success returns 200 and `{"approved":true}`. Repeating an approval in the same
workshop returns the same result. An unknown or timed-out request
returns 404 with `error` set to `request`. A wrong workshop state returns 409.
A token for a different workshop returns 403. The page can preflight with OPTIONS.

## Workshop events

Read one JSON object per line from `GET /v1/workshops/{id}/events`. Use
`?after=<seq>` to resume after the last event you received. Each object has
`seq`, `name`, `time` (UTC) and `data`. The table lists all fields in `data`.

| Event | Data |
| --- | --- |
| `workshop.ready` | `{helpers: [helper IDs]}` |
| `access.requested` | `{request: ID, helper: ID, method: string, host: string, path: string, binary: string}` |
| `grant.loaded` | `{request: ID, helper: ID}` |
| `card.queued` | `{card: ID, helper: ID, template: string, picture: bool}` |
| `card.fetching` | `{card: ID, helper: ID}` |
| `card.made` | `{card: ID, helper: ID}` |
| `card.failed` | `{card: ID, helper: ID}` |
| `card.released` | `{card: ID, recipient: "mock-recipient"}` |
| `takeback.committed` | `{revision: integer}` |
| `policy.loaded` | `{helper: ID}` |
| `download.cut` | `{helper: ID}` |
| `download.none_open` | `{helper: ID}` |
| `download.not_cut` | `{helper: ID}` |
| `fetch.not_denied` | `{helper: ID}` |
| `fetch.could_not_check` | `{helper: ID}` |
| `regrant.allowed` | `{helper: ID}` |
| `regrant.could_not_check` | `{helper: ID}` |
| `fetch.denied` | `{helper: ID}` |
| `regrant.refused` | `{helper: ID}` |
| `card.rebuilt` | `{card: ID, replaces: ID}` |
| `card.not_rebuilt` | `{card: ID, replaces: ID, reason: string}` |
| `card.none_unsent` | `{helper: ID}` |
| `receipt.ready` | `{status: string}` |

Card IDs are `c` followed by the ledger version number. Helpers are
`helper-1`, `helper-2` and `helper-3`. The request names one draft.
`grant.loaded` records the visitor's decision. A later `card.fetching`
reports a fetch the helper completed. `card.failed` means the helper did not
make that card. Keep its place for take-back. A rebuilt card gets a new ID. `card.rebuilt`
and `card.not_rebuilt` both name the original card in `replaces`.
Events exclude picture bytes, picture hashes, tokens and sender names.

### Take-back attempts

Each finished take-back attempt ends with one `receipt.ready`. A retry is a new
attempt, and it publishes only its own facts. The helper facts (`policy.loaded`,
`download.*`, `fetch.*`, `regrant.*` and `card.none_unsent`) describe the latest
attempt. A client clears every helper's facts at the first helper fact after a
`receipt.ready`, both live and when it replays the log from the start. Card
states carry across attempts. The newest receipt's rows decide each card's
replacement ID.

Retry take-back only while the receipt `state` is `ready` or `failed`. A `done`
workshop returns 409. Read its receipt instead.
